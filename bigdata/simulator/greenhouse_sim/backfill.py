"""Sinh dữ liệu lịch sử cho backfill (A06-01, A02-06, ADR-0011). Không I/O: ghi Kafka ở `mqtt_bridge/backfill.py`.

Một lượt backfill chạy chính `Simulation` (mô hình vật lý, thiết bị, chèn lỗi theo seed) theo giờ mô phỏng, từ 00:00
giờ địa phương của `start_day` qua `days` ngày, nhanh hết mức CPU cho phép thay vì theo giờ thật:

- `boot_id` = `dataset_id` = `backfill-{run_id}`, `run_id` của ground truth = `run_id`: cùng spec cho cùng bản tin,
  cùng `message_id`, cùng lỗi.
- Không zone nào nhận lệnh từ core (bộ điều khiển cục bộ tưới mọi zone), không nhận lệnh chèn lỗi: lịch sử cũ không
  phát lệnh điều khiển thật (kế hoạch mục A06, quy tắc backfill).
- Hết khoảng thời gian thì `FaultInjector.close`: bản tin còn giữ (late/duplicate) được gửi kèm nhãn, lỗi kéo dài
  đang chạy có bản `end`.

`BackfillTally` đếm để lập manifest, gồm số dòng silver kỳ vọng của từng ngày UTC: bản tin hợp lệ khác nhau =
bản tin cảm biến − bản malformed − spike vượt khoảng (invalid) − bản sao của lỗi duplicate. Nhãn của một bản tin luôn
đi cùng lô với bản tin đó (malformed, spike) hoặc với bản sao (duplicate), nên đếm nhãn trước rồi tới bản tin trong
mỗi lô là đủ, không cần nhớ hàng chục triệu `message_id`.
"""
import json
import re
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, Iterator, List, Optional, Tuple
from zoneinfo import ZoneInfo

from .catalog import Catalog
from .faults import GROUND_TRUTH_TOPIC, MALFORMED_EXPECTED, FaultConfig
from .simulation import Outgoing, Simulation

# Tên topic Kafka chứa run_id: chỉ chữ thường, số, gạch ngang (Kafka cho phép [a-zA-Z0-9._-], tối đa 249 ký tự).
RUN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
INVALID_REASON_OF_SPIKE = "out_of_range"
_MESSAGE_ID = b'"message_id":"'
_EVENT_TIME = b'"event_time":"'


def validate_run_id(run_id: str) -> str:
    if not RUN_ID_RE.match(run_id or ""):
        raise ValueError(f"run_id {run_id!r} không hợp lệ: chữ thường, số, gạch ngang, ≤ 40 ký tự")
    return run_id


def topics(run_id: str) -> Dict[str, str]:
    """Topic riêng của một lượt, tách khỏi realtime (`iot.*`)."""
    validate_run_id(run_id)
    return {"sensor": f"backfill.{run_id}.sensor.raw", "ground_truth": f"backfill.{run_id}.sim.ground_truth",
            "manifest": f"backfill.{run_id}.manifest"}


@dataclass(frozen=True)
class BackfillSpec:
    run_id: str
    start_day: date            # ngày địa phương (topology.timezone) bắt đầu, từ 00:00
    days: int
    greenhouses: int
    zones_per_greenhouse: int
    seed: int
    faults: FaultConfig
    chunk_s: int = 60

    def __post_init__(self):
        validate_run_id(self.run_id)
        if self.days < 1 or self.greenhouses < 1 or self.zones_per_greenhouse < 1 or self.chunk_s < 1:
            raise ValueError("days, greenhouses, zones_per_greenhouse, chunk_s phải ≥ 1")

    @property
    def label(self) -> str:
        return f"backfill-{self.run_id}"

    def window(self, catalog: Catalog) -> Tuple[datetime, datetime]:
        """[00:00 start_day, 00:00 start_day + days) giờ địa phương, đổi ra UTC."""
        tz = ZoneInfo(catalog.timezone)
        start = datetime.combine(self.start_day, time.min, tzinfo=tz)
        end = datetime.combine(self.start_day + timedelta(days=self.days), time.min, tzinfo=tz)
        return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def build_simulation(spec: BackfillSpec, catalog: Catalog) -> Simulation:
    start, _ = spec.window(catalog)
    faults = replace(spec.faults, run_id=spec.run_id, commands_enabled=False)
    return Simulation(catalog, greenhouses=spec.greenhouses, zones_per_greenhouse=spec.zones_per_greenhouse,
                      seed=spec.seed, start=start, tz_offset_hours=catalog.utc_offset_hours(start),
                      primary_zones=(), auto_refill=True, boot_id=spec.label, max_catch_up_s=None, faults=faults,
                      dataset_id=spec.label, local_zone_commands=False)


def generate(sim: Simulation, end: datetime, chunk_s: int) -> Iterator[Tuple[datetime, List[Outgoing]]]:
    """Từng lô (giờ mô phỏng cuối lô, bản tin của lô) trong [start, end), lô cuối là phần `close`.

    `advance(t)` phát cả bản tới hạn đúng lúc `t`, nên chỉ chạy tới `end − 1 µs`: bản đo lúc `end` thuộc ngày sau.
    """
    last = end - timedelta(microseconds=1)
    yield sim.now, sim.initial_messages()
    while sim.now < last:
        t = min(last, sim.now + timedelta(seconds=chunk_s))
        yield t, sim.advance(t)
    yield end, sim.faults.close(sim, end)


def kind_of(out: Outgoing) -> str:
    if out.topic == GROUND_TRUTH_TOPIC:
        return "ground_truth"
    if "/sensor/" in out.topic:
        return "sensor"
    if "/actuator/" in out.topic:
        return "actuator"
    return "other"


def _field(payload: bytes, prefix: bytes, length: int) -> Optional[str]:
    at = payload.find(prefix)
    if at < 0 or at + len(prefix) + length > len(payload):
        return None
    return payload[at + len(prefix):at + len(prefix) + length].decode("ascii", "replace")


class BackfillTally:
    """Đếm bản tin và nhãn của một lượt để lập manifest và đối chiếu sau khi nạp."""

    def __init__(self):
        self.sensor_records = 0
        self.sensor_by_type: Counter = Counter()
        self.ground_truth_records = 0
        self.ground_truth_by_fault: Counter = Counter()
        self.skipped: Counter = Counter()
        self.invalid_expected: Counter = Counter()
        self.duplicates_by_date: Counter = Counter()
        self.valid_by_date: Counter = Counter()
        self.invalid_seen = 0
        self.no_event_date = 0
        self._invalid_ids: set = set()

    def add(self, outs: List[Outgoing]) -> None:
        for out in outs:
            if kind_of(out) == "ground_truth":
                self._label(json.loads(out.payload))
        for out in outs:
            kind = kind_of(out)
            if kind == "sensor":
                self._sensor(out)
            elif kind != "ground_truth":
                self.skipped[kind] += 1

    def _label(self, doc: dict) -> None:
        self.ground_truth_records += 1
        self.ground_truth_by_fault[f"{doc['fault']}/{doc['phase']}"] += 1
        if doc["phase"] != "instant":
            return
        message_id = (doc.get("message_ids") or [None])[0]
        if doc["fault"] == "malformed":
            self._invalid_ids.add(message_id)
            self.invalid_expected[MALFORMED_EXPECTED[doc["details"]["variant"]]] += 1
        elif doc["fault"] == "spike" and doc["details"].get("extreme"):
            self._invalid_ids.add(message_id)
            self.invalid_expected[INVALID_REASON_OF_SPIKE] += 1
        elif doc["fault"] == "duplicate":
            self.duplicates_by_date[doc["start"][:10]] += 1

    def _sensor(self, out: Outgoing) -> None:
        self.sensor_records += 1
        self.sensor_by_type[out.topic.rsplit("/", 1)[-1]] += 1
        if _field(out.payload, _MESSAGE_ID, 36) in self._invalid_ids:
            self.invalid_seen += 1
            return
        day = _field(out.payload, _EVENT_TIME, 10)
        if day is None:
            self.no_event_date += 1
            return
        self.valid_by_date[day] += 1

    def expected_silver_by_date(self) -> Dict[str, int]:
        days = sorted(set(self.valid_by_date) | set(self.duplicates_by_date))
        return {d: self.valid_by_date[d] - self.duplicates_by_date[d] for d in days}

    def summary(self) -> dict:
        return {
            "sensor_records": self.sensor_records,
            "sensor_by_type": dict(sorted(self.sensor_by_type.items())),
            "ground_truth_records": self.ground_truth_records,
            "ground_truth_by_fault": dict(sorted(self.ground_truth_by_fault.items())),
            "invalid_expected": dict(sorted(self.invalid_expected.items())),
            "invalid_records_seen": self.invalid_seen,
            "duplicate_copies": sum(self.duplicates_by_date.values()),
            "expected_silver_by_date": self.expected_silver_by_date(),
            "expected_silver_rows": sum(self.expected_silver_by_date().values()),
            "records_without_event_date": self.no_event_date,
            "skipped": dict(sorted(self.skipped.items())),
        }
