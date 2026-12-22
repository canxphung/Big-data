"""Canonical 10-sensor catalog & 12-zone topology loader from packages/contracts/sensor_catalog.json."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional
from zoneinfo import ZoneInfo

_CATALOG_CACHE: Optional[Dict[str, Any]] = None
_PLANT_PROFILES_CACHE: Optional[Dict[str, Dict[str, Any]]] = None


def resolve_catalog_path() -> Path:
    """Resolve sensor_catalog.json in priority order:
    1. SENSOR_CATALOG_PATH env var
    2. /app/contracts/sensor_catalog.json (Docker image)
    3. <repo_root>/packages/contracts/sensor_catalog.json (host / tests)
    """
    candidates: List[Path] = []
    env_path = (os.getenv("SENSOR_CATALOG_PATH") or "").strip()
    if env_path:
        candidates.append(Path(env_path))
    candidates.append(Path("/app/contracts/sensor_catalog.json"))
    here = Path(__file__).resolve()
    # services/ai/src/core/catalog.py -> parents[4] is repo root
    if len(here.parents) > 4:
        candidates.append(here.parents[4] / "packages" / "contracts" / "sensor_catalog.json")
    # Fallback relative to CWD
    candidates.append(Path.cwd() / "packages" / "contracts" / "sensor_catalog.json")

    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError(
        f"sensor_catalog.json not found in any expected location: {[str(p) for p in candidates]}"
    )


def load_catalog(force_reload: bool = False) -> Dict[str, Any]:
    global _CATALOG_CACHE
    if _CATALOG_CACHE is None or force_reload:
        path = resolve_catalog_path()
        _CATALOG_CACHE = json.loads(path.read_text(encoding="utf-8"))
    return _CATALOG_CACHE


def get_catalog() -> Dict[str, Any]:
    return load_catalog(force_reload=False)


def get_catalog_version() -> str:
    return str(get_catalog().get("catalog_version", "1.1.0"))


def get_topology() -> Dict[str, Any]:
    return dict(get_catalog().get("topology", {}))


def get_timezone() -> ZoneInfo:
    tz_name = get_topology().get("timezone", "Asia/Ho_Chi_Minh")
    return ZoneInfo(tz_name)


def get_default_greenhouses() -> List[str]:
    count = int(get_topology().get("greenhouses", 3))
    return [f"gh{i:02d}" for i in range(1, count + 1)]


def get_default_zones() -> List[str]:
    count = int(get_topology().get("zones_per_greenhouse", 4))
    return [f"z{i}" for i in range(1, count + 1)]


def get_sensors() -> List[Dict[str, Any]]:
    return list(get_catalog().get("sensors", []))


def get_sensors_by_type() -> Dict[str, Dict[str, Any]]:
    return {s["sensor_type"]: s for s in get_sensors()}


def get_all_sensor_types() -> List[str]:
    return [s["sensor_type"] for s in get_sensors()]


def get_zone_sensor_types() -> List[str]:
    return [s["sensor_type"] for s in get_sensors() if s.get("scope") == "zone"]


def get_greenhouse_sensor_types() -> List[str]:
    return [s["sensor_type"] for s in get_sensors() if s.get("scope") == "greenhouse"]


def get_zone_stale_after_s() -> int:
    zone_sensors = [s for s in get_sensors() if s.get("scope") == "zone"]
    if not zone_sensors:
        return 15
    return min(int(s.get("stale_after_s", 15)) for s in zone_sensors)


def _build_alias_map() -> Dict[str, str]:
    aliases: Dict[str, str] = {
        "light_level": "light",
        "moisture": "soil_moisture",
        "soil": "soil_moisture",
    }
    for s in get_sensors():
        canonical = s["sensor_type"]
        aliases[canonical] = canonical
        for alias in s.get("aliases") or []:
            aliases[str(alias).lower()] = canonical
    return aliases


def normalize_sensor_type(sensor_type: Optional[str]) -> Optional[str]:
    if not sensor_type:
        return None
    key = str(sensor_type).strip().lower()
    return _build_alias_map().get(key, key)


def is_valid_sensor_type(sensor_type: Optional[str]) -> bool:
    norm = normalize_sensor_type(sensor_type)
    return bool(norm and norm in get_sensors_by_type())


def normalize_sensor_dict(data: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Normalize sensor keys (e.g. light_level -> light, moisture/soil -> soil_moisture).
    Canonical keys take precedence over legacy aliases.
    """
    if not data:
        return {}
    alias_map = _build_alias_map()
    result: Dict[str, Any] = {}
    # Copy non-alias or canonical keys first
    for k, v in data.items():
        lk = str(k).strip().lower()
        canonical = alias_map.get(lk)
        if canonical is None:
            result[k] = v
        elif lk == canonical and v is not None:
            result[canonical] = v
    # Fill from aliases if canonical missing or None
    for k, v in data.items():
        lk = str(k).strip().lower()
        canonical = alias_map.get(lk)
        if canonical and (canonical not in result or result[canonical] is None) and v is not None:
            result[canonical] = v
    return result


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def evaluate_sensor_status(
    sensor_type: str,
    value: Optional[float],
    event_time: Optional[datetime] = None,
    pump_state: Optional[str] = None,
) -> str:
    """Evaluate sensor status following packages/contracts/build_catalog.py rules:
    1. critical_below / critical_above (exclusive < / >) evaluated BEFORE normal_min / normal_max (inclusive).
    2. light respects active_hours_local in topology.timezone (Asia/Ho_Chi_Minh).
    3. water_flow uses pump_state_cross_rule (leak when pump off and flow > 0.5; no_flow when pump on and flow < 0.5).
    """
    canonical = normalize_sensor_type(sensor_type)
    sensors = get_sensors_by_type()
    definition = sensors.get(canonical or "")
    if definition is None or value is None:
        return "unknown"

    try:
        num = float(value)
    except (TypeError, ValueError):
        return "unknown"

    rule = definition.get("status_rule") or {}
    rule_type = rule.get("type", "static")

    if rule_type == "pump_state_cross_rule":
        state = (pump_state or "").strip().lower()
        if state == "off":
            leak_above = float(rule.get("pump_off_leak_above", 0.5))
            return "warning" if num > leak_above else "normal"
        if state == "on":
            no_flow_below = float(rule.get("pump_on_no_flow_below", 0.5))
            return "critical" if num < no_flow_below else "normal"
        return "unknown"

    active = rule.get("active_hours_local")
    if active and event_time is not None:
        local_hhmm = _ensure_utc(event_time).astimezone(get_timezone()).strftime("%H:%M")
        if not (active["start"] <= local_hhmm < active["end"]):
            return str(rule.get("outside_active_hours") or "normal")

    crit_below = rule.get("critical_below")
    crit_above = rule.get("critical_above")
    if (crit_below is not None and num < crit_below) or (crit_above is not None and num > crit_above):
        return "critical"

    norm_min = rule.get("normal_min")
    norm_max = rule.get("normal_max")
    if (norm_min is not None and num < norm_min) or (norm_max is not None and num > norm_max):
        return "warning"

    return "normal"


def load_plant_profiles(force_reload: bool = False) -> Dict[str, Dict[str, Any]]:
    global _PLANT_PROFILES_CACHE
    if _PLANT_PROFILES_CACHE is not None and not force_reload:
        return _PLANT_PROFILES_CACHE

    candidates: List[Path] = []
    env_path = (os.getenv("PLANT_PROFILES_PATH") or "").strip()
    if env_path:
        candidates.append(Path(env_path))
    candidates.append(Path(__file__).resolve().parents[2] / "config" / "plant_profiles.json")

    for path in candidates:
        if path.is_file():
            _PLANT_PROFILES_CACHE = json.loads(path.read_text(encoding="utf-8"))
            return _PLANT_PROFILES_CACHE

    _PLANT_PROFILES_CACHE = {
        "tomato": {
            "name": "Cà chua",
            "water_need_factor": 1.2,
            "optimal_soil_moisture": 65,
            "optimal_ph_range": [5.8, 6.8],
            "optimal_ec_range": [1.5, 3.0],
            "optimal_temp_range": [18, 28],
            "drought_tolerance": 0.4,
        },
        "default": {
            "name": "Mặc định",
            "water_need_factor": 1.0,
            "optimal_soil_moisture": 60,
            "optimal_ph_range": [5.5, 7.5],
            "optimal_ec_range": [0.8, 3.0],
            "optimal_temp_range": [15, 35],
            "drought_tolerance": 0.5,
        },
    }
    return _PLANT_PROFILES_CACHE
