"""Replay bộ dữ liệu Autonomous Greenhouse Challenge 2019 (WUR) qua MQTT, như thiết bị thật.

    python -m greenhouse_sim.agc2019 --dir /datasets/agc2019            # publish MQTT theo biến môi trường
    python -m greenhouse_sim.agc2019 --dir /datasets/agc2019 --dry-run  # in ra stdout

Dữ liệu: cà chua trồng 16/12/2019–30/5/2020 trong 6 khoang nhà kính thật ở Bleiswijk (Hà Lan), 5 đội điều khiển bằng
AI và 1 khoang Reference do người trồng chuyên nghiệp điều khiển; mỗi khoang 47.809 dòng, 5 phút/dòng. Nguồn: Hemming
và cộng sự (2020), 4TU.ResearchData, https://doi.org/10.4121/uuid:88d22c60-21b3-4ea8-90db-20249a5be2a7, giấy phép CC0.
Tải bằng `make agc-data` (scripts/fetch_agc2019.py).

Ánh xạ cột → catalog (đơn vị theo ReadMe.pdf của bộ dữ liệu):
    temperature      ← GreenhouseClimate.Tair        °C
    humidity         ← GreenhouseClimate.Rhair       %
    co2              ← GreenhouseClimate.CO2air      ppm
    light            ← GreenhouseClimate.Tot_PAR     µmol/m²/s × 54 → lux (xấp xỉ, xem PAR_TO_LUX)
    soil_ph          ← GreenhouseClimate.pH_drain_PC pH nước thoát của giá thể (gần nhất với pH vùng rễ)
    soil_moisture    ← GrodanSens.WC_slab1           % nước trong tấm rockwool, cảm biến Grodan số 1
    soil_ec          ← GrodanSens.EC_slab1           dS/m = mS/cm
    soil_temperature ← GrodanSens.t_slab1            °C
Không có water_level (bồn chứa) và water_flow: bộ dữ liệu chỉ có lít tưới cộng dồn theo ngày, không có lưu lượng tức
thời. Cảm biến số 2 của Grodan, thời tiết ngoài trời và setpoint không có chỗ trong catalog nên không gửi.

Chính sách (giống intel_lab.py, khác ở chỗ ghi dưới đây):
- Mỗi khoang là một zone theo thứ tự COMPARTMENTS: mặc định gh21/z1–z4 rồi gh22/z1–z2, không trộn với simulator
  gh01–gh03 và Intel Lab gh11–gh13. Zone replay không nhận lệnh bơm.
- Thời gian: cột `%time` là số ngày kiểu Excel (gốc 30/12/1899), file không ghi múi giờ; nhịp 5 phút đều suốt mùa
  (không thấy nhảy giờ mùa hè), nên dùng như giờ địa phương không múi, làm tròn tới giây. Mặc định ×60: mỗi khoang một
  dòng mỗi 5 s, bằng period_s của temperature trong catalog. `event_time` = giờ thật lúc phát (ReplayClock).
- Giá trị gửi nguyên văn, không làm sạch: lỗi thật như CO2air −499 ppm hay Rhair −22,2 % của khoang Reference phải
  được pipeline đánh `out_of_range`. Chỉ bỏ ô NaN/rỗng (Grodan trống khoảng 4,8 %, có dữ liệu tới 26/5).
- `message_id` = uuid5(boot_id, khoang, t_gốc, sensor). `source = replay`, `dataset_id = agc-2019`.
"""
import argparse
import csv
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
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from .catalog import Catalog, load_catalog
from .intel_lab import ReplayClock, ZoneSlot, lab_iso, parse_lab_time, replay, utc_now, zone_slots
from .simulation import Node, Outgoing, iso_utc

logger = logging.getLogger("greenhouse_sim.agc2019")

SCHEMA_VERSION = 1
SOURCE = "replay"
DATASET_ID = "agc-2019"
COMPARTMENTS = ("Reference", "AICU", "Automatoes", "Digilog", "IUACAAS", "TheAutomators")
CLIMATE_FILE = "GreenhouseClimate.csv"
ROOT_FILE = "GrodanSens.csv"
# Hệ số đổi PAR ánh sáng mặt trời sang lux (Thimijan & Heins 1983: 1 µmol/m²/s ≈ 54 lux). Tot_PAR gồm cả đèn HPS/LED,
# với các nguồn này hệ số khác (HPS ≈ 82), nên light của replay này là ước lượng, không phải số đo lux.
PAR_TO_LUX = 54.0
# (sensor_type, file, cột gốc, hệ số nhân)
COLUMNS = (
    ("temperature", CLIMATE_FILE, "Tair", 1.0),
    ("humidity", CLIMATE_FILE, "Rhair", 1.0),
    ("co2", CLIMATE_FILE, "CO2air", 1.0),
    ("light", CLIMATE_FILE, "Tot_PAR", PAR_TO_LUX),
    ("soil_ph", CLIMATE_FILE, "pH_drain_PC", 1.0),
    ("soil_moisture", ROOT_FILE, "WC_slab1", 1.0),
    ("soil_ec", ROOT_FILE, "EC_slab1", 1.0),
    ("soil_temperature", ROOT_FILE, "t_slab1", 1.0),
)
SENSORS = tuple(c[0] for c in COLUMNS)
DEFAULT_SPEED = 60.0      # 5 phút/dòng → 5 s/dòng
DEFAULT_GREENHOUSE_START = 21
DEFAULT_MAX_LAG_S = 30.0
EXCEL_UNIX_DAYS = 25569   # 1970-01-01 tính theo số ngày Excel
_ID_NAMESPACE = uuid.UUID("0b8f3a52-6c1e-5d2a-8f47-2e9c4a7d1b60")


@dataclass(frozen=True, slots=True)
class Reading:
    t: float                               # giây kể từ 1970-01-01 theo giờ ghi trong file (không múi)
    compartment: str
    values: Tuple[Optional[float], ...]    # theo thứ tự COLUMNS, None = không có giá trị

    @property
    def pairs(self) -> Tuple[Tuple[str, float], ...]:
        return tuple((s, v) for s, v in zip(SENSORS, self.values) if v is not None)


@dataclass
class LoadStats:
    rows: int = 0
    kept: int = 0
    skipped: Counter = field(default_factory=Counter)         # lý do bỏ cả dòng
    missing_values: Counter = field(default_factory=Counter)  # ô NaN/rỗng, theo sensor_type
    values: Counter = field(default_factory=Counter)          # số giá trị sẽ gửi, theo sensor_type
    out_of_range: Counter = field(default_factory=Counter)    # trong số trên, ngoài valid_range của catalog
    per_compartment: Counter = field(default_factory=Counter)
    first: Optional[float] = None
    last: Optional[float] = None


def excel_to_seconds(serial: float) -> float:
    """Ngày kiểu Excel → giây kể từ 1970-01-01. Làm tròn tới giây: file chỉ giữ 5 chữ số thập phân (≈ 0,86 s)."""
    return float(round((serial - EXCEL_UNIX_DAYS) * 86400))


def _number(cell: str) -> float:
    try:
        return float(cell)  # float() bỏ khoảng trắng và đọc được "NaN"
    except ValueError:
        return math.nan


def read_columns(path: Path, wanted: Sequence[str]) -> Tuple[Dict[float, Tuple[float, ...]], Counter]:
    """{t: giá trị các cột `wanted`} của một file CSV, và số dòng bỏ theo lý do."""
    skipped = Counter()
    with open(path, newline="", encoding="utf-8", errors="replace") as handle:
        reader = csv.reader(handle)
        header = [h.strip() for h in next(reader)]
        missing = [c for c in wanted if c not in header]
        if missing:
            raise ValueError(f"{path}: thiếu cột {missing}")
        index = [header.index(c) for c in wanted]
        table = {}
        for row in reader:
            try:
                t = excel_to_seconds(float(row[0]))
            except (ValueError, IndexError):
                skipped["không đọc được"] += 1
                continue
            table[t] = tuple(_number(row[i]) if i < len(row) else math.nan for i in index)
        return table, skipped


def load_compartment(directory: Path, compartment: str, catalog: Catalog, stats: LoadStats,
                     start: Optional[float] = None, end: Optional[float] = None) -> List[Reading]:
    """Ghép GreenhouseClimate và GrodanSens của một khoang theo timestamp, giữ [start, end)."""
    tables = {}
    for name in (CLIMATE_FILE, ROOT_FILE):
        wanted = [c[2] for c in COLUMNS if c[1] == name]
        tables[name], skipped = read_columns(directory / compartment / name, wanted)
        stats.skipped.update(skipped)
    position = {name: 0 for name in tables}
    sources = []  # (file, vị trí trong bộ giá trị của file đó) theo thứ tự COLUMNS
    for _, name, _, _ in COLUMNS:
        sources.append((name, position[name]))
        position[name] += 1
    readings = []
    for t in sorted(set().union(*tables.values())):
        stats.rows += 1
        if (start is not None and t < start) or (end is not None and t >= end):
            continue
        values = []
        for (sensor_type, _, _, scale), (name, i) in zip(COLUMNS, sources):
            row = tables[name].get(t)
            value = row[i] if row is not None else math.nan
            if not math.isfinite(value):
                stats.missing_values[sensor_type] += 1
                values.append(None)
                continue
            value = round(value * scale, 3) if scale != 1.0 else value
            stats.values[sensor_type] += 1
            sensor = catalog.sensors[sensor_type]
            if not sensor.valid_min <= value <= sensor.valid_max:
                stats.out_of_range[sensor_type] += 1
            values.append(value)
        if all(v is None for v in values):
            stats.skipped["không có giá trị"] += 1
            continue
        readings.append(Reading(t, compartment, tuple(values)))
    stats.per_compartment[compartment] += len(readings)
    return readings


def load_readings(directory: Path, compartments: Sequence[str], catalog: Catalog, start: Optional[float] = None,
                  end: Optional[float] = None) -> Tuple[List[Reading], LoadStats]:
    """Mọi khoang được chọn, sắp theo timestamp; cùng timestamp giữ thứ tự `compartments`."""
    stats = LoadStats()
    readings: List[Reading] = []
    for compartment in compartments:
        readings.extend(load_compartment(directory, compartment, catalog, stats, start, end))
    readings.sort(key=lambda r: r.t)
    stats.kept = len(readings)
    if readings:
        stats.first, stats.last = readings[0].t, readings[-1].t
    return readings, stats


class EventBuilder:
    """Reading → các Outgoing sensor_event.v1. `seq` tăng liên tục trong (device_id, boot_id)."""

    def __init__(self, catalog: Catalog, slots: Dict[str, ZoneSlot], boot_id: str):
        self.catalog = catalog
        self.slots = slots
        self.boot_id = boot_id
        self.seq: Dict[str, int] = {}

    def nodes(self) -> List[Node]:
        return [Node(s.node, f"greenhouse/{s.node}/status", None) for s in self.slots.values()]

    def message_id(self, reading: Reading, sensor_type: str) -> str:
        return str(uuid.uuid5(_ID_NAMESPACE, f"{self.boot_id}/{reading.compartment}/{reading.t:.0f}/{sensor_type}"))

    def build(self, reading: Reading, event_time: datetime) -> List[Outgoing]:
        slot = self.slots[reading.compartment]
        outs = []
        for sensor_type, value in reading.pairs:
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


def parse_compartments(value: Optional[str]) -> Tuple[str, ...]:
    """"" → cả 6 khoang; "reference,aicu" → ("Reference", "AICU") (không phân biệt hoa thường, giữ thứ tự nhập)."""
    names = [part.strip() for part in (value or "").split(",") if part.strip()]
    if not names:
        return COMPARTMENTS
    known = {c.lower(): c for c in COMPARTMENTS}
    bad = [n for n in names if n.lower() not in known]
    if bad:
        raise ValueError(f"khoang không có: {bad}; chọn trong {', '.join(COMPARTMENTS)}")
    return tuple(known[n.lower()] for n in names)


def _env(name: str, default: str = "") -> str:
    return os.getenv(name) or default


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="greenhouse_sim.agc2019", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", default=_env("REPLAY_DIR", "/datasets/agc2019"),
                        help="thư mục đã giải nén, chứa <khoang>/GreenhouseClimate.csv (REPLAY_DIR)")
    parser.add_argument("--speed", type=float, default=float(_env("REPLAY_SPEED", str(DEFAULT_SPEED))),
                        help=f"hệ số tua nhanh (REPLAY_SPEED, mặc định {DEFAULT_SPEED:g})")
    parser.add_argument("--compartments", default=_env("REPLAY_COMPARTMENTS"),
                        help="danh sách khoang, trống = cả 6 (REPLAY_COMPARTMENTS)")
    parser.add_argument("--greenhouse-start", type=int,
                        default=int(_env("REPLAY_GREENHOUSE_START", str(DEFAULT_GREENHOUSE_START))),
                        help="số của nhà kính đầu tiên (REPLAY_GREENHOUSE_START, mặc định 21 → gh21)")
    parser.add_argument("--zones-per-greenhouse", type=int, default=None,
                        help="mặc định theo catalog (REPLAY_ZONES_PER_GREENHOUSE)")
    parser.add_argument("--from", dest="start", default=_env("REPLAY_FROM"),
                        help="bắt đầu từ thời điểm này của dữ liệu, giờ gốc, vd 2020-03-01 (REPLAY_FROM)")
    parser.add_argument("--to", dest="end", default=_env("REPLAY_TO"), help="dừng trước thời điểm này (REPLAY_TO)")
    parser.add_argument("--duration", type=float, default=None, help="dừng sau N giây chạy thật")
    parser.add_argument("--max-lag", type=float, default=DEFAULT_MAX_LAG_S,
                        help="chậm hơn lịch quá N giây thì dời mốc thay vì xả dồn")
    parser.add_argument("--dry-run", action="store_true", help="in bản tin ra stdout thay vì gửi MQTT")
    args = parser.parse_args(argv)

    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    catalog = load_catalog()
    compartments = parse_compartments(args.compartments)
    zpg = args.zones_per_greenhouse or int(_env("REPLAY_ZONES_PER_GREENHOUSE", str(catalog.zones_per_greenhouse)))
    slots = zone_slots(compartments, args.greenhouse_start, zpg)
    directory = Path(args.dir)
    absent = [c for c in compartments for name in (CLIMATE_FILE, ROOT_FILE) if not (directory / c / name).is_file()]
    if absent:
        logger.error("Thiếu file của khoang %s trong %s; tải bằng `make agc-data`", sorted(set(absent)), directory)
        return 2

    loaded_at = time.monotonic()
    readings, stats = load_readings(directory, compartments, catalog, parse_lab_time(args.start),
                                    parse_lab_time(args.end))
    logger.info("đọc %s: %d dòng, giữ %d dòng của %d khoang trong %.1f s; bỏ %s; ô trống/NaN %s",
                directory, stats.rows, stats.kept, len(stats.per_compartment), time.monotonic() - loaded_at,
                dict(stats.skipped) or "-", dict(stats.missing_values) or "-")
    if not readings:
        logger.error("Không còn dòng nào để phát (kiểm --compartments/--from/--to)")
        return 1
    span_s = stats.last - stats.first
    logger.info("dữ liệu %s → %s (giờ gốc, %.1f ngày) ×%g ≈ %.1f giờ chạy; giá trị %s, ngoài valid_range catalog %s "
                "(pipeline phải đánh out_of_range)", lab_iso(stats.first), lab_iso(stats.last), span_s / 86400,
                args.speed, span_s / args.speed / 3600, dict(stats.values), dict(stats.out_of_range) or "-")
    boot_id = f"replay-agc-2019-{uuid.uuid4().hex[:12]}"
    builder = EventBuilder(catalog, slots, boot_id)
    logger.info("boot_id=%s, zone: %s", boot_id, ", ".join(f"{c}→{s.node}" for c, s in slots.items()))

    if args.dry_run:
        from .runner import StdoutPublisher
        publisher = StdoutPublisher(sys.stdout)  # sys.stdout lúc chạy, không phải lúc import runner
    else:
        from .mqtt_io import MqttPublisher  # import muộn: --dry-run không cần paho
        publisher = MqttPublisher(host=_env("MQTT_HOST", "localhost"), port=int(_env("MQTT_PORT", "1883")),
                                  username=os.getenv("MQTT_USERNAME") or None,
                                  password=os.getenv("MQTT_PASSWORD") or None,
                                  tls=_env("MQTT_TLS").strip().lower() in ("1", "true", "yes", "on"),
                                  client_prefix=_env("REPLAY_CLIENT_PREFIX", "replay-agc"))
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
