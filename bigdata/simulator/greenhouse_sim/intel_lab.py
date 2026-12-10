"""Replay bộ dữ liệu Intel Berkeley Research Lab qua MQTT, như thiết bị thật.

    python -m greenhouse_sim.intel_lab --file data.txt.gz            # publish MQTT theo biến môi trường
    python -m greenhouse_sim.intel_lab --file data.txt.gz --dry-run  # in ra stdout

Dữ liệu: 54 mote Mica2Dot trong phòng lab Intel Berkeley, 28/2–5/4/2004 (timestamp trong file tới 3/4), 2,3 triệu dòng
`date time epoch moteid temperature humidity light voltage` (°C, % RH đã bù nhiệt, lux, V). Nguồn và điều kiện dùng:
https://db.csail.mit.edu/labdata/labdata.html (ghi nhận nguồn khi công bố). Tải bằng `make intel-lab-data`.

Chính sách (A02-06):
- Mỗi mote được chọn là một zone (`--motes`, `--greenhouse-start`): mặc định 12 mote nhiều bản ghi nhất thành gh11–gh13 ×
  z1–z4, để chạy song song với simulator gh01–gh03 mà không trộn dữ liệu. Chỉ có temperature, humidity, light; các cảm
  biến khác của zone không có dữ liệu. voltage không có trong catalog nên không gửi. Zone replay không nhận lệnh bơm.
- Thứ tự phát theo timestamp toàn cục. File gốc xếp theo (mote, epoch), nhưng epoch của mote bị đếm lại từ đầu (khoảng
  29/3), nên thứ tự epoch trộn hai đợt cách nhau 30 ngày. `seq` vì vậy do replay tự đếm, không lấy từ epoch.
- Giá trị gửi nguyên văn, không làm sạch: khoảng 17 % nhiệt độ > 80 °C và 13 % độ ẩm < 0 (mote yếu pin) phải được
  pipeline đánh `out_of_range`. Chỉ bỏ dòng không đọc được, mote ngoài 1–54 và giá trị không hữu hạn (JSON không chứa
  được NaN).
- Timestamp: `event_time` = giờ thật lúc phát, theo ánh xạ tuyến tính
  `event_time = wall_start + (t_gốc - t_đầu) / speed`, nên đổi ngược được từ log mốc (`mốc replay ...`). Replay chậm
  hơn `--max-lag` giây (máy ngủ, broker nghẽn) thì dời mốc tới hiện tại và log lại, không xả dồn bản tin trễ.
- `message_id` = uuid5(boot_id, mote, t_gốc, epoch, sensor): ổn định khi gửi lại; hai dòng gốc trùng hệt nhau cho cùng
  id để pipeline loại trùng. `source = replay`, `dataset_id = intel-lab-2004`.
"""
import argparse
import gzip
import json
import logging
import math
import os
import signal
import sys
import threading
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .catalog import Catalog, load_catalog
from .simulation import Node, Outgoing, iso_utc

logger = logging.getLogger("greenhouse_sim.intel_lab")

SCHEMA_VERSION = 1
SOURCE = "replay"
DATASET_ID = "intel-lab-2004"
# (sensor_type, chỉ số cột) trong dòng gốc; cột 7 là voltage, không có trong catalog.
COLUMNS = (("temperature", 4), ("humidity", 5), ("light", 6))
MOTE_RANGE = range(1, 55)
# 12 mote có nhiều bản ghi nhất trong data.txt (đếm trên toàn file, sha256 ở scripts/fetch_intel_lab.py).
DEFAULT_MOTES = (31, 29, 23, 26, 22, 21, 48, 36, 24, 47, 7, 45)
DEFAULT_SPEED = 6.0       # mote gửi ~31 s/lần, catalog đặt 5 s: ×6 để nhịp gần với catalog
DEFAULT_GREENHOUSE_START = 11
DEFAULT_MAX_LAG_S = 30.0
STATS_INTERVAL_S = 60
_ID_NAMESPACE = uuid.UUID("6f7c1d2e-4b1a-5c3d-9e8f-0a1b2c3d4e5f")
_EPOCH = datetime(1970, 1, 1)


# --- Đọc dữ liệu gốc ------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class Reading:
    """Một dòng gốc đã đọc. Trường phẳng (không tuple lồng) cho nhẹ RAM: 12 mote ≈ 0,7 triệu dòng giữ trong bộ nhớ."""
    t: float                       # giây kể từ 1970-01-01 theo giờ ghi trong file (giờ lab, không múi)
    mote: int
    epoch: int
    temperature: Optional[float]   # None: dòng không có cột này hoặc giá trị không hữu hạn
    humidity: Optional[float]
    light: Optional[float]

    @property
    def values(self) -> Tuple[Tuple[str, float], ...]:
        return tuple((name, value) for name, value in ((s, getattr(self, s)) for s, _ in COLUMNS)
                     if value is not None)


@dataclass
class LoadStats:
    lines: int = 0
    kept: int = 0
    skipped: Counter = field(default_factory=Counter)        # lý do bỏ cả dòng
    dropped_values: Counter = field(default_factory=Counter)  # giá trị không hữu hạn, theo sensor_type
    values: Counter = field(default_factory=Counter)          # số giá trị sẽ gửi, theo sensor_type
    out_of_range: Counter = field(default_factory=Counter)    # trong số trên, ngoài valid_range của catalog
    per_mote: Counter = field(default_factory=Counter)
    first: Optional[float] = None
    last: Optional[float] = None


def lab_iso(t: float) -> str:
    """Giây (giờ lab) → chuỗi ISO không múi giờ, để log."""
    return (_EPOCH + timedelta(seconds=t)).isoformat(timespec="seconds")


def parse_timestamp(date: str, clock: str) -> float:
    """"2004-02-28" "00:59:16.02785" → giây (float). Tự tách thay vì strptime: nhanh hơn ~5 lần trên 2,3 triệu dòng."""
    if len(date) != 10 or date[4] != "-" or date[7] != "-":
        raise ValueError(date)
    hms, _, frac = clock.partition(".")
    if len(hms) != 8 or hms[2] != ":" or hms[5] != ":" or (frac and not frac.isdigit()):
        raise ValueError(clock)
    moment = datetime(int(date[:4]), int(date[5:7]), int(date[8:]), int(hms[:2]), int(hms[3:5]), int(hms[6:]))
    micro = int(frac[:6].ljust(6, "0")) if frac else 0
    return (moment - _EPOCH).total_seconds() + micro / 1e6


def parse_line(line: str) -> Tuple[Optional[Reading], Optional[str]]:
    """(Reading, None) hoặc (None, lý do bỏ). Dòng thiếu cột cuối vẫn dùng được các cột đầu."""
    parts = line.split()
    if len(parts) < 5:
        return None, "thiếu cột"
    try:
        t = parse_timestamp(parts[0], parts[1])
        epoch, mote = int(parts[2]), int(parts[3])
    except ValueError:
        return None, "không đọc được"
    if mote not in MOTE_RANGE:
        return None, "mote ngoài 1-54"
    values = []
    for _, index in COLUMNS:
        try:
            values.append(float(parts[index]) if index < len(parts) else None)
        except ValueError:
            values.append(math.nan)  # có cột nhưng không đọc được: đếm như giá trị không hữu hạn
    return Reading(t, mote, epoch, *values), None


def open_text(path: Path):
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="ascii", errors="replace")
    return open(path, encoding="ascii", errors="replace")


def load_readings(lines: Iterable[str], motes: Optional[Sequence[int]], catalog: Catalog,
                  start: Optional[float] = None, end: Optional[float] = None) -> Tuple[List[Reading], LoadStats]:
    """Đọc mọi dòng, giữ mote được chọn trong [start, end), sắp theo timestamp (ổn định: cùng giây giữ thứ tự file)."""
    wanted = set(motes) if motes else None
    stats = LoadStats()
    readings: List[Reading] = []
    for line in lines:
        stats.lines += 1
        reading, reason = parse_line(line)
        if reading is None:
            stats.skipped[reason] += 1
            continue
        if wanted is not None and reading.mote not in wanted:
            continue
        if (start is not None and reading.t < start) or (end is not None and reading.t >= end):
            continue
        finite = []
        for sensor_type, _ in COLUMNS:
            value = getattr(reading, sensor_type)
            if value is not None and not math.isfinite(value):
                stats.dropped_values[sensor_type] += 1
                value = None
            if value is not None:
                stats.values[sensor_type] += 1
                sensor = catalog.sensors[sensor_type]
                if not sensor.valid_min <= value <= sensor.valid_max:
                    stats.out_of_range[sensor_type] += 1
            finite.append(value)
        if all(value is None for value in finite):
            stats.skipped["không có giá trị"] += 1
            continue
        readings.append(Reading(reading.t, reading.mote, reading.epoch, *finite))
        stats.per_mote[reading.mote] += 1
    readings.sort(key=lambda r: r.t)
    stats.kept = len(readings)
    if readings:
        stats.first, stats.last = readings[0].t, readings[-1].t
    return readings, stats


# --- Ánh xạ sang topology và sensor_event.v1 ------------------------------------------------

@dataclass(frozen=True)
class ZoneSlot:
    mote: int
    greenhouse_id: str
    zone_id: str

    @property
    def node(self) -> str:
        return f"{self.greenhouse_id}/{self.zone_id}"


def zone_slots(motes: Sequence[int], greenhouse_start: int, zones_per_greenhouse: int) -> Dict[int, ZoneSlot]:
    """Mote thứ i → gh{start + i // zpg}/z{i % zpg + 1}, theo thứ tự đã chọn."""
    if zones_per_greenhouse < 1:
        raise ValueError("zones_per_greenhouse phải ≥ 1")
    if len(set(motes)) != len(motes):
        raise ValueError("danh sách mote bị trùng")
    last_gh = greenhouse_start + (len(motes) - 1) // zones_per_greenhouse
    if greenhouse_start < 1 or last_gh > 99:
        raise ValueError(f"greenhouse_id phải trong gh01–gh99 (device_id của contract), cần tới gh{last_gh}")
    return {mote: ZoneSlot(mote, f"gh{greenhouse_start + i // zones_per_greenhouse:02d}",
                           f"z{i % zones_per_greenhouse + 1}")
            for i, mote in enumerate(motes)}


class EventBuilder:
    """Reading → các Outgoing sensor_event.v1. `seq` tăng liên tục trong (device_id, boot_id)."""

    def __init__(self, catalog: Catalog, slots: Dict[int, ZoneSlot], boot_id: str):
        self.catalog = catalog
        self.slots = slots
        self.boot_id = boot_id
        self.seq: Dict[str, int] = {}

    def nodes(self) -> List[Node]:
        return [Node(s.node, f"greenhouse/{s.node}/status", None) for s in self.slots.values()]

    def message_id(self, reading: Reading, sensor_type: str) -> str:
        return str(uuid.uuid5(_ID_NAMESPACE, f"{self.boot_id}/{reading.mote}/{reading.t:.6f}/{reading.epoch}/"
                                             f"{sensor_type}"))

    def build(self, reading: Reading, event_time: datetime) -> List[Outgoing]:
        slot = self.slots[reading.mote]
        outs = []
        for sensor_type, value in reading.values:
            device_id = f"{slot.greenhouse_id}-{slot.zone_id}-{sensor_type}"
            seq = self.seq.get(device_id, 0)
            self.seq[device_id] = seq + 1
            payload = {
                "schema_version": SCHEMA_VERSION,
                "message_id": self.message_id(reading, sensor_type),
                "device_id": device_id,
                "greenhouse_id": slot.greenhouse_id,
                "zone_id": slot.zone_id,
                "scope": "zone",
                "sensor_type": sensor_type,
                "value": value,
                "unit": self.catalog.sensors[sensor_type].unit,
                "event_time": iso_utc(event_time),
                "seq": seq,
                "boot_id": self.boot_id,
                "dataset_id": DATASET_ID,
                "source": SOURCE,
            }
            outs.append(Outgoing(slot.node, f"greenhouse/{slot.node}/sensor/{sensor_type}",
                                 json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))
        return outs


# --- Đồng hồ replay -------------------------------------------------------------------------

class ReplayClock:
    """Ánh xạ t_gốc → giờ thật: `wall_start + (t - data_start) / speed`. `rebase` dời mốc khi replay bị chậm."""

    def __init__(self, data_start: float, wall_start: datetime, speed: float):
        if not speed > 0:
            raise ValueError("speed phải > 0")
        self.data_start, self.wall_start, self.speed = data_start, wall_start, speed
        self.rebases = 0

    def due(self, t: float) -> datetime:
        return self.wall_start + timedelta(seconds=(t - self.data_start) / self.speed)

    def rebase(self, t: float, now: datetime) -> None:
        self.data_start, self.wall_start = t, now
        self.rebases += 1

    def describe(self) -> str:
        return (f"mốc replay: dữ liệu {lab_iso(self.data_start)} "
                f"(giờ lab) ↔ {iso_utc(self.wall_start)}, ×{self.speed:g}")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def replay(readings: Sequence[Reading], builder: EventBuilder, publisher, clock: ReplayClock, stop: threading.Event,
           max_lag_s: float = DEFAULT_MAX_LAG_S, duration_s: Optional[float] = None,
           now: Callable[[], datetime] = utc_now, wait: Optional[Callable[[float], None]] = None) -> Dict[str, int]:
    """Phát lần lượt theo đồng hồ replay. Trả số đếm. `now`/`wait` thay được để test không phải chờ thật."""
    wait = wait or stop.wait
    counts = Counter()
    started = now()
    deadline = started + timedelta(seconds=duration_s) if duration_s is not None else None
    next_stats = time.monotonic() + STATS_INTERVAL_S
    logger.info(clock.describe())
    for reading in readings:
        if stop.is_set():
            break
        due = clock.due(reading.t)
        current = now()
        lag = (current - due).total_seconds()
        if lag > max_lag_s:
            clock.rebase(reading.t, current)
            due = current
            logger.warning("replay chậm %.0f s so với lịch: dời %s", lag, clock.describe())
        if deadline is not None and max(due, current) > deadline:  # xét giờ phát, không chỉ giờ hiện tại
            break
        delay = (due - current).total_seconds()
        if delay > 0:
            wait(delay)
            if stop.is_set():
                break
        for out in builder.build(reading, due):
            publisher.publish(out)
            counts["events"] += 1
        counts["readings"] += 1
        if time.monotonic() >= next_stats:
            logger.info("đã phát %d dòng / %d bản tin, dữ liệu tới %s (giờ lab), published=%d dropped=%d",
                        counts["readings"], counts["events"],
                        lab_iso(reading.t),
                        publisher.published, publisher.dropped)
            next_stats = time.monotonic() + STATS_INTERVAL_S
    counts["rebases"] = clock.rebases
    return dict(counts)


# --- CLI ------------------------------------------------------------------------------------

def parse_motes(value: Optional[str]) -> Tuple[int, ...]:
    """"" → DEFAULT_MOTES; "all" → 1..54; "31,29,23" → (31, 29, 23)."""
    value = (value or "").strip().lower()
    if not value:
        return DEFAULT_MOTES
    if value == "all":
        return tuple(MOTE_RANGE)
    motes = tuple(int(part) for part in value.split(",") if part.strip())
    bad = [m for m in motes if m not in MOTE_RANGE]
    if bad or not motes:
        raise ValueError(f"mote phải trong 1–54, nhận {value!r}")
    return motes


def parse_lab_time(value: Optional[str]) -> Optional[float]:
    """"2004-03-01" hoặc "2004-03-01T12:30" (giờ lab) → giây; trống → None."""
    value = (value or "").strip()
    if not value:
        return None
    date, _, clock = value.replace(" ", "T").partition("T")
    clock = clock or "00:00:00"
    if len(clock) == 5:
        clock += ":00"
    return parse_timestamp(date, clock)


def _env(name: str, default: str = "") -> str:
    return os.getenv(name) or default


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="greenhouse_sim.intel_lab", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--file", default=_env("REPLAY_FILE", "/datasets/intel_lab/data.txt.gz"),
                        help="data.txt hoặc data.txt.gz (REPLAY_FILE)")
    parser.add_argument("--speed", type=float, default=float(_env("REPLAY_SPEED", str(DEFAULT_SPEED))),
                        help=f"hệ số tua nhanh (REPLAY_SPEED, mặc định {DEFAULT_SPEED:g})")
    parser.add_argument("--motes", default=_env("REPLAY_MOTES"),
                        help="danh sách mote, 'all', hoặc trống = 12 mote nhiều dữ liệu nhất (REPLAY_MOTES)")
    parser.add_argument("--greenhouse-start", type=int,
                        default=int(_env("REPLAY_GREENHOUSE_START", str(DEFAULT_GREENHOUSE_START))),
                        help="số của nhà kính đầu tiên (REPLAY_GREENHOUSE_START, mặc định 11 → gh11)")
    parser.add_argument("--zones-per-greenhouse", type=int, default=None,
                        help="mặc định theo catalog (REPLAY_ZONES_PER_GREENHOUSE)")
    parser.add_argument("--from", dest="start", default=_env("REPLAY_FROM"),
                        help="bắt đầu từ thời điểm này của dữ liệu, giờ lab, vd 2004-03-01 (REPLAY_FROM)")
    parser.add_argument("--to", dest="end", default=_env("REPLAY_TO"), help="dừng trước thời điểm này (REPLAY_TO)")
    parser.add_argument("--duration", type=float, default=None, help="dừng sau N giây chạy thật")
    parser.add_argument("--max-lag", type=float, default=DEFAULT_MAX_LAG_S,
                        help="chậm hơn lịch quá N giây thì dời mốc thay vì xả dồn")
    parser.add_argument("--dry-run", action="store_true", help="in bản tin ra stdout thay vì gửi MQTT")
    args = parser.parse_args(argv)

    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    catalog = load_catalog()
    motes = parse_motes(args.motes)
    zpg = args.zones_per_greenhouse or int(_env("REPLAY_ZONES_PER_GREENHOUSE", str(catalog.zones_per_greenhouse)))
    slots = zone_slots(motes, args.greenhouse_start, zpg)
    path = Path(args.file)
    if not path.is_file():
        logger.error("Không thấy %s; tải bằng `make intel-lab-data`", path)
        return 2

    loaded_at = time.monotonic()
    with open_text(path) as handle:
        readings, stats = load_readings(handle, motes, catalog, parse_lab_time(args.start), parse_lab_time(args.end))
    logger.info("đọc %s: %d dòng, giữ %d dòng của %d mote trong %.1f s; bỏ %s; giá trị không hữu hạn %s",
                path.name, stats.lines, stats.kept, len(stats.per_mote), time.monotonic() - loaded_at,
                dict(stats.skipped) or "-", dict(stats.dropped_values) or "-")
    if not readings:
        logger.error("Không còn dòng nào để phát (kiểm --motes/--from/--to)")
        return 1
    span_s = stats.last - stats.first
    logger.info("dữ liệu %s → %s (giờ lab, %.1f ngày) ×%g ≈ %.1f giờ chạy; giá trị %s, ngoài valid_range catalog %s "
                "(pipeline phải đánh out_of_range)",
                lab_iso(stats.first),
                lab_iso(stats.last), span_s / 86400, args.speed,
                span_s / args.speed / 3600, dict(stats.values), dict(stats.out_of_range))
    boot_id = f"replay-intel-lab-{uuid.uuid4().hex[:12]}"
    builder = EventBuilder(catalog, slots, boot_id)
    logger.info("boot_id=%s, zone: %s", boot_id,
                ", ".join(f"mote {s.mote}→{s.node}" for s in slots.values()))

    if args.dry_run:
        from .runner import StdoutPublisher
        publisher = StdoutPublisher(sys.stdout)  # sys.stdout lúc chạy, không phải lúc import runner
    else:
        from .mqtt_io import MqttPublisher  # import muộn: --dry-run không cần paho
        publisher = MqttPublisher(host=_env("MQTT_HOST", "localhost"), port=int(_env("MQTT_PORT", "1883")),
                                  username=os.getenv("MQTT_USERNAME") or None,
                                  password=os.getenv("MQTT_PASSWORD") or None,
                                  tls=_env("MQTT_TLS").strip().lower() in ("1", "true", "yes", "on"),
                                  client_prefix=_env("REPLAY_CLIENT_PREFIX", "replay"))
    stop = threading.Event()
    previous = {sig: signal.signal(sig, lambda *_: stop.set()) for sig in (signal.SIGINT, signal.SIGTERM)}
    publisher.start(builder.nodes(), lambda *_: None)
    try:
        counts = replay(readings, builder, publisher, ReplayClock(readings[0].t, utc_now(), args.speed), stop,
                        max_lag_s=args.max_lag, duration_s=args.duration)
    finally:
        publisher.stop()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    logger.info("xong: %s, published=%d dropped=%d", counts, publisher.published, publisher.dropped)
    return 0 if publisher.dropped == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
