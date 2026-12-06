"""Đọc sensor catalog (nguồn chuẩn duy nhất), không giữ bản sao chỉnh tay."""
import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

_HERE = Path(__file__).resolve()


@dataclass(frozen=True)
class SensorDef:
    sensor_type: str
    unit: str
    scope: str  # "zone" | "greenhouse"
    period_s: int
    valid_min: float
    valid_max: float
    stale_after_s: int = 0  # max(3 × period_s, 15 s) theo catalog; dùng để biết dropout nào gây device_silent


@dataclass(frozen=True)
class Catalog:
    version: str
    greenhouses: int
    zones_per_greenhouse: int
    greenhouse_scope_key: str
    timezone: str  # IANA, giờ địa phương của nhà kính
    sensors: Dict[str, SensorDef]

    def utc_offset_hours(self, at: datetime) -> float:
        """Độ lệch giờ địa phương so với UTC tại thời điểm `at` (tính cả giờ mùa hè nếu múi giờ có)."""
        return ZoneInfo(self.timezone).utcoffset(at).total_seconds() / 3600

    def zone_sensors(self) -> List[SensorDef]:
        return [s for s in self.sensors.values() if s.scope == "zone"]

    def greenhouse_sensors(self) -> List[SensorDef]:
        return [s for s in self.sensors.values() if s.scope == "greenhouse"]


def _candidate_paths() -> List[Path]:
    paths = []
    env = os.getenv("SENSOR_CATALOG_PATH")
    if env:
        paths.append(Path(env))
    paths.append(Path("/app/contracts/sensor_catalog.json"))  # vị trí trong image
    # Chạy từ repo: bigdata/simulator/greenhouse_sim/catalog.py → repo root là parents[3].
    if len(_HERE.parents) > 3:
        paths.append(_HERE.parents[3] / "packages" / "contracts" / "sensor_catalog.json")
    return paths


def load_catalog(path: Optional[Path] = None) -> Catalog:
    candidates = [Path(path)] if path else _candidate_paths()
    for candidate in candidates:
        if candidate.is_file():
            raw = json.loads(candidate.read_text(encoding="utf-8"))
            return parse_catalog(raw)
    raise FileNotFoundError(
        "Không tìm thấy sensor_catalog.json; đặt SENSOR_CATALOG_PATH. Đã thử: "
        + ", ".join(str(p) for p in candidates)
    )


def parse_catalog(raw: dict) -> Catalog:
    sensors = {}
    for item in raw["sensors"]:
        sensors[item["sensor_type"]] = SensorDef(
            sensor_type=item["sensor_type"],
            unit=item["unit"],
            scope=item["scope"],
            period_s=int(item["period_s"]),
            valid_min=float(item["valid_range"]["min"]),
            valid_max=float(item["valid_range"]["max"]),
            stale_after_s=int(item.get("stale_after_s") or max(3 * int(item["period_s"]), 15)),
        )
    topology = raw["topology"]
    return Catalog(
        version=raw["catalog_version"],
        greenhouses=int(topology["greenhouses"]),
        zones_per_greenhouse=int(topology["zones_per_greenhouse"]),
        greenhouse_scope_key=topology["greenhouse_scope_key"],
        timezone=topology["timezone"],
        sensors=sensors,
    )
