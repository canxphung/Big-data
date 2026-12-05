"""Ghi giá trị mới nhất vào Redis theo packages/contracts/redis_keys.json (Q5 serving).

Không phụ thuộc pyspark: nhận các dict đã gom ở driver. Mỗi key cập nhật nguyên tử bằng Lua theo
quy tắc của contract: chỉ ghi khi event_time mới hơn, hoặc bằng nhau mà seq lớn hơn. Nhờ vậy chạy lại
batch, replay hay bản tin trễ không làm giá trị lùi thời gian. Key không có TTL; client tự tính độ
mới theo `stale_after_s` của catalog.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Mapping, Optional

GREENHOUSE_SCOPE = "greenhouse"

# Field của hash latest, đúng danh sách trong redis_keys.json.
LATEST_HASH_FIELDS = ("event_time", "value", "unit", "status", "quality", "source", "message_id", "seq",
                      "boot_id", "served_at")

# KEYS[1] = hash latest. ARGV[1] = event_time (chuẩn hóa, cố định độ rộng nên so sánh chuỗi là so sánh
# thời gian), ARGV[2] = seq, ARGV[3..] = cặp field/value. Trả 1 nếu ghi, 0 nếu bản tin cũ hơn.
UPDATE_IF_NEWER = """
local current = redis.call('HGET', KEYS[1], 'event_time')
if current then
  if ARGV[1] < current then return 0 end
  if ARGV[1] == current then
    local current_seq = tonumber(redis.call('HGET', KEYS[1], 'seq'))
    if current_seq and tonumber(ARGV[2]) <= current_seq then return 0 end
  end
end
redis.call('HSET', KEYS[1], unpack(ARGV, 3))
return 1
"""


def iso_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def latest_key(greenhouse_id: str, zone_id: Optional[str], sensor_type: str, scope: str) -> str:
    if scope == GREENHOUSE_SCOPE:
        return f"gh:{greenhouse_id}:{sensor_type}:latest"
    if not zone_id:
        raise ValueError(f"{sensor_type} scope zone cần zone_id")
    return f"gh:{greenhouse_id}:z:{zone_id}:latest:{sensor_type}"


def active_zones_key(greenhouse_id: str) -> str:
    return f"gh:{greenhouse_id}:active_zones"


def hash_fields(reading: Mapping[str, object], served_at: str) -> Dict[str, str]:
    """Giá trị hash đều là chuỗi; `value` là float dạng chuỗi như contract."""
    return {
        "event_time": str(reading["event_time"]),
        "value": repr(float(reading["value"])),
        "unit": str(reading["unit"]),
        "status": str(reading["status"] or "unknown"),
        "quality": str(reading["quality"]),
        "source": str(reading["source"]),
        "message_id": str(reading["message_id"]),
        "seq": str(int(reading["seq"])),
        "boot_id": str(reading["boot_id"]),
        "served_at": served_at,
    }


@dataclass(frozen=True)
class WriteResult:
    updated: int
    stale: int


class RedisLatestWriter:
    """`client` là redis.Redis (hoặc tương thích); một round-trip pipeline cho cả batch."""

    def __init__(self, client):
        self.client = client
        self._script = client.register_script(UPDATE_IF_NEWER)

    def write(self, readings: Iterable[Mapping[str, object]], served_at: Optional[datetime] = None) -> WriteResult:
        stamp = iso_utc(served_at or datetime.now(timezone.utc))
        rows: List[Mapping[str, object]] = list(readings)
        if not rows:
            return WriteResult(0, 0)
        pipe = self.client.pipeline(transaction=False)
        for row in rows:
            fields = hash_fields(row, stamp)
            args: List[str] = [fields["event_time"], fields["seq"]]
            for name in LATEST_HASH_FIELDS:
                args += [name, fields[name]]
            key = latest_key(str(row["greenhouse_id"]), row.get("zone_id"), str(row["sensor_type"]),
                             str(row["scope"]))
            self._script(keys=[key], args=args, client=pipe)
        zones = {(str(r["greenhouse_id"]), str(r["zone_id"])) for r in rows if r["scope"] != GREENHOUSE_SCOPE}
        for greenhouse_id, zone_id in sorted(zones):
            pipe.sadd(active_zones_key(greenhouse_id), zone_id)
        results = pipe.execute()[:len(rows)]
        updated = sum(1 for r in results if int(r) == 1)
        return WriteResult(updated=updated, stale=len(rows) - updated)
