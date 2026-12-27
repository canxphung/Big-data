"""Đọc sensor_catalog.json (nguồn chuẩn duy nhất) thành các dòng phẳng để broadcast join.

Không phụ thuộc pyspark, nên test được không cần Spark.
"""
import json
import os
from pathlib import Path
from typing import Dict, List, Mapping, Optional

_HERE = Path(__file__).resolve()

# Thứ tự cột của DataFrame catalog (common.transforms.catalog_frame).
CATALOG_COLUMNS = (
    "sensor_type", "unit", "scope", "valid_min", "valid_max", "rule_type",
    "normal_min", "normal_max", "critical_below", "critical_above",
    "active_start", "active_end", "outside_active_status", "topic_zone",
)


def catalog_path(env: Mapping[str, str] = os.environ) -> Path:
    candidates = []
    if env.get("SENSOR_CATALOG_PATH"):
        candidates.append(Path(env["SENSOR_CATALOG_PATH"]))
    candidates.append(Path("/opt/app/contracts/sensor_catalog.json"))  # trong image
    # Chạy từ repo: bigdata/spark/common/catalog.py → repo root là parents[3].
    if len(_HERE.parents) > 3:
        candidates.append(_HERE.parents[3] / "packages" / "contracts" / "sensor_catalog.json")
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError("Không tìm thấy sensor_catalog.json; đặt SENSOR_CATALOG_PATH. Đã thử: "
                            + ", ".join(str(p) for p in candidates))


def load_catalog(path: Optional[Path] = None) -> dict:
    return json.loads((path or catalog_path()).read_text(encoding="utf-8"))


def _num(value) -> Optional[float]:
    return None if value is None else float(value)


def catalog_rows(catalog: dict) -> List[Dict[str, object]]:
    """Mỗi cảm biến một dòng. Ngưỡng `None` nghĩa là không có cận đó (quy tắc trong build_catalog.py).
    `topic_zone`: đoạn zone trong MQTT topic của cảm biến scope nhà kính; None với cảm biến zone (dùng zone_id)."""
    greenhouse_scope_key = catalog["topology"]["greenhouse_scope_key"]
    rows = []
    for sensor in catalog["sensors"]:
        rule = sensor["status_rule"]
        active = rule.get("active_hours_local") or {}
        rows.append({
            "sensor_type": sensor["sensor_type"],
            "unit": sensor["unit"],
            "scope": sensor["scope"],
            "valid_min": _num(sensor["valid_range"]["min"]),
            "valid_max": _num(sensor["valid_range"]["max"]),
            "rule_type": rule["type"],
            "normal_min": _num(rule.get("normal_min")),
            "normal_max": _num(rule.get("normal_max")),
            "critical_below": _num(rule.get("critical_below")),
            "critical_above": _num(rule.get("critical_above")),
            "active_start": active.get("start"),
            "active_end": active.get("end"),
            "outside_active_status": rule.get("outside_active_hours"),
            "topic_zone": greenhouse_scope_key if sensor["scope"] == "greenhouse" else None,
        })
    return rows
