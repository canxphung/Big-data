"""Tích hợp dữ liệu thực từ Big Data Pipeline (core-operations /api/bigdata/* và Redis)."""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import aiohttp
import redis

from src.core.catalog import (
    evaluate_sensor_status,
    get_all_sensor_types,
    get_default_greenhouses,
    get_default_zones,
    get_sensors_by_type,
    get_zone_sensor_types,
    get_zone_stale_after_s,
    normalize_sensor_type,
)

logger = logging.getLogger(__name__)


def _iso_utc(dt: Optional[datetime] = None) -> str:
    moment = dt or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_iso(val: Optional[str]) -> Optional[datetime]:
    if not val:
        return None
    try:
        parsed = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _zone_sort_key(zone_id: str):
    return (0, int(zone_id[1:])) if len(zone_id) > 1 and zone_id[1:].isdigit() else (1, zone_id)


class CoreOperationsIntegration:
    """Lớp tích hợp hai chiều với Core Operations Service và Redis pipeline."""

    def __init__(self, config):
        self.config = config
        self.base_url = (getattr(config, "CORE_OPS_API_URL", None) or "http://localhost:8001").rstrip("/")
        self.api_key = getattr(config, "CORE_OPS_API_KEY", "") or ""
        self.headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        self.session: Optional[aiohttp.ClientSession] = None
        self.redis_key_prefix = "ai:"
        self.core_zones = frozenset(
            part.strip()
            for part in os.getenv("PUMP_CORE_ZONES", "gh01/z1").split(",")
            if part.strip()
        )

        try:
            host = getattr(config, "CORE_OPS_REDIS_HOST", "localhost") or "localhost"
            port = int(getattr(config, "CORE_OPS_REDIS_PORT", 6379) or 6379)
            db = int(getattr(config, "CORE_OPS_REDIS_DB", 0) or 0)
            password = getattr(config, "CORE_OPS_REDIS_PASSWORD", "") or None
            self.redis = redis.Redis(
                host=host,
                port=port,
                db=db,
                password=password,
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=2,
            )
        except Exception as exc:
            logger.warning(f"Failed to configure Core Operations Redis client: {exc}")
            self.redis = None

    async def initialize(self):
        if self.session is None or self.session.closed:
            timeout = aiohttp.ClientTimeout(total=10)
            self.session = aiohttp.ClientSession(timeout=timeout)

    async def close(self):
        if self.session and not self.session.closed:
            await self.session.close()
        self.session = None

    def _build_headers(self, auth_header: Optional[str] = None) -> Dict[str, str]:
        if auth_header:
            return {"Authorization": auth_header}
        return dict(self.headers)

    async def _get_json(
        self,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        auth_header: Optional[str] = None,
    ) -> Optional[Any]:
        await self.initialize()
        url = f"{self.base_url}{path}"
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            async with self.session.get(url, params=clean_params, headers=self._build_headers(auth_header)) as resp:
                if resp.status == 200:
                    return await resp.json()
                logger.debug(f"GET {url} returned {resp.status}")
                return None
        except Exception as exc:
            logger.debug(f"GET {url} failed: {exc}")
            return None

    def _read_redis_hash(self, key: str) -> Dict[str, str]:
        if not self.redis:
            return {}
        try:
            raw = self.redis.hgetall(key) or {}
            return {
                (k.decode("utf-8") if isinstance(k, bytes) else str(k)): (
                    v.decode("utf-8") if isinstance(v, bytes) else str(v)
                )
                for k, v in raw.items()
            }
        except Exception:
            return {}

    def _pump_mode(self, gh: str, zone: str) -> str:
        return "core" if f"{gh}/{zone}" in self.core_zones else "local"

    def _read_water_level_from_redis(self, gh: str, now: datetime) -> Optional[Dict[str, Any]]:
        fields = self._read_redis_hash(f"gh:{gh}:water_level:latest")
        if not fields:
            return None
        event_dt = _parse_iso(fields.get("event_time"))
        try:
            val = float(fields["value"]) if fields.get("value") not in (None, "") else None
        except ValueError:
            val = None
        if val is None and event_dt is None:
            return None
        stale_after = int(get_sensors_by_type().get("water_level", {}).get("stale_after_s", 30))
        age_s = (now - event_dt).total_seconds() if event_dt else None
        status = fields.get("status") or evaluate_sensor_status("water_level", val, event_dt)
        return {
            "value": val,
            "unit": fields.get("unit") or "%",
            "status": status,
            "quality": fields.get("quality") or "valid",
            "scope": "greenhouse",
            "event_time": fields.get("event_time"),
            "source": fields.get("source"),
            "age_s": round(age_s, 3) if age_s is not None else None,
            "is_stale": age_s is None or age_s > stale_after,
        }

    def _read_pump_from_redis(self, gh: str, zone: str) -> Dict[str, Any]:
        state_fields = self._read_redis_hash(f"gh:{gh}:z:{zone}:actuator:pump:state")
        ctrl_fields = self._read_redis_hash(f"gh:{gh}:z:{zone}:pump:control")
        control = None
        if ctrl_fields:
            control = {
                "actor": ctrl_fields.get("actor"),
                "command_id": ctrl_fields.get("command_id"),
                "action": ctrl_fields.get("action"),
                "until": ctrl_fields.get("until"),
            }
        return {
            "state": state_fields.get("state") or None,
            "command_id": state_fields.get("command_id") or None,
            "event_time": state_fields.get("event_time"),
            "mode": self._pump_mode(gh, zone),
            "control": control,
        }

    def _read_zone_latest_from_redis(self, gh: str, zone: str, now: datetime) -> Dict[str, Any]:
        sensors = get_sensors_by_type()
        readings: Dict[str, Optional[Dict[str, Any]]] = {}
        pump = self._read_pump_from_redis(gh, zone)
        pump_state = pump.get("state")

        for sensor_type, definition in sensors.items():
            if definition.get("scope") == "greenhouse":
                readings[sensor_type] = self._read_water_level_from_redis(gh, now)
                continue
            fields = self._read_redis_hash(f"gh:{gh}:z:{zone}:latest:{sensor_type}")
            event_dt = _parse_iso(fields.get("event_time"))
            if not fields or event_dt is None:
                readings[sensor_type] = None
                continue
            try:
                val = float(fields["value"]) if fields.get("value") not in (None, "") else None
            except ValueError:
                val = None
            age_s = (now - event_dt).total_seconds()
            stale_after = int(definition.get("stale_after_s", 15))
            status = fields.get("status") or evaluate_sensor_status(sensor_type, val, event_dt, pump_state)
            readings[sensor_type] = {
                "value": val,
                "unit": fields.get("unit") or definition.get("unit"),
                "status": status,
                "quality": fields.get("quality") or "valid",
                "scope": definition.get("scope", "zone"),
                "event_time": fields.get("event_time"),
                "age_s": round(age_s, 3),
                "is_stale": age_s > stale_after,
                "source": fields.get("source"),
            }
        return {"readings": readings, "pump": pump}

    def _skeleton_zones(self, now: datetime) -> Dict[str, Any]:
        stale_after = get_zone_stale_after_s()
        greenhouses = []
        for gh in get_default_greenhouses():
            zones = [
                {
                    "zone_id": zone,
                    "last_seen": None,
                    "is_stale": True,
                    "pump_state": None,
                    "pump_mode": self._pump_mode(gh, zone),
                }
                for zone in get_default_zones()
            ]
            greenhouses.append({"greenhouse_id": gh, "water_level": None, "zones": zones})
        return {
            "greenhouses": greenhouses,
            "stale_after_s": stale_after,
            "server_time": _iso_utc(now),
        }

    async def get_zones(self, auth_header: Optional[str] = None) -> Dict[str, Any]:
        """Lấy topology 3x4 nhà kính/zone từ /api/bigdata/zones, fallback Redis, rồi khung rỗng."""
        now = datetime.now(timezone.utc)
        stale_after = get_zone_stale_after_s()
        zone_sensors = get_zone_sensor_types()

        data = await self._get_json("/api/bigdata/zones", auth_header=auth_header)
        if isinstance(data, dict) and data.get("greenhouses"):
            enriched_gh = []
            for gh_entry in data["greenhouses"]:
                gh = gh_entry["greenhouse_id"]
                water_level = self._read_water_level_from_redis(gh, now)
                zones_out = []
                for z in gh_entry.get("zones", []):
                    zid = z["zone_id"]
                    pump = self._read_pump_from_redis(gh, zid)
                    zones_out.append({
                        "zone_id": zid,
                        "last_seen": z.get("last_seen"),
                        "is_stale": bool(z.get("is_stale", True)),
                        "pump_state": pump.get("state"),
                        "pump_mode": pump.get("mode"),
                    })
                enriched_gh.append({
                    "greenhouse_id": gh,
                    "water_level": water_level,
                    "zones": zones_out,
                })
            return {
                "greenhouses": enriched_gh,
                "stale_after_s": data.get("stale_after_s", stale_after),
                "server_time": data.get("server_time") or _iso_utc(now),
            }

        # Fallback: đọc Redis trực tiếp
        if self.redis:
            try:
                keys = sorted(self.redis.scan_iter(match="gh:*:active_zones"))
                if keys:
                    greenhouses = []
                    for key in keys:
                        gh = key.split(":")[1]
                        zone_ids = sorted(self.redis.smembers(key), key=_zone_sort_key)
                        zone_list = []
                        for zid in zone_ids:
                            stamps = []
                            for sensor in zone_sensors:
                                ts = self.redis.hget(f"gh:{gh}:z:{zid}:latest:{sensor}", "event_time")
                                if ts:
                                    stamps.append(ts)
                            last_seen = max(stamps) if stamps else None
                            last_dt = _parse_iso(last_seen)
                            age = (now - last_dt).total_seconds() if last_dt else None
                            pump = self._read_pump_from_redis(gh, zid)
                            zone_list.append({
                                "zone_id": zid,
                                "last_seen": last_seen,
                                "is_stale": age is None or age > stale_after,
                                "pump_state": pump.get("state"),
                                "pump_mode": pump.get("mode"),
                            })
                        greenhouses.append({
                            "greenhouse_id": gh,
                            "water_level": self._read_water_level_from_redis(gh, now),
                            "zones": zone_list,
                        })
                    return {
                        "greenhouses": greenhouses,
                        "stale_after_s": stale_after,
                        "server_time": _iso_utc(now),
                    }
            except Exception as exc:
                logger.debug(f"Redis fallback get_zones failed: {exc}")

        return self._skeleton_zones(now)

    async def get_zone_latest(
        self,
        gh: str = "gh01",
        zone: str = "z1",
        auth_header: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Lấy giá trị mới nhất của 10 cảm biến, trạng thái bơm và cảnh báo active của (gh, zone)."""
        now = datetime.now(timezone.utc)
        latest_resp = await self._get_json(f"/api/bigdata/zones/{gh}/{zone}/latest", auth_header=auth_header)
        pump_resp = await self._get_json(f"/api/bigdata/zones/{gh}/{zone}/pump", auth_header=auth_header)
        alerts_resp = await self.get_alerts(gh, status="active", limit=50, auth_header=auth_header)

        all_sensors = get_all_sensor_types()
        readings: Dict[str, Optional[Dict[str, Any]]] = {s: None for s in all_sensors}

        if isinstance(latest_resp, dict) and isinstance(latest_resp.get("readings"), dict):
            for s in all_sensors:
                r = latest_resp["readings"].get(s)
                if r is not None:
                    readings[s] = r
            pump = (
                {
                    "state": pump_resp.get("state"),
                    "mode": pump_resp.get("mode") or self._pump_mode(gh, zone),
                    "control": pump_resp.get("control"),
                }
                if isinstance(pump_resp, dict)
                else self._read_pump_from_redis(gh, zone)
            )
        else:
            redis_data = self._read_zone_latest_from_redis(gh, zone, now)
            readings = redis_data["readings"]
            pump = (
                {
                    "state": pump_resp.get("state"),
                    "mode": pump_resp.get("mode") or self._pump_mode(gh, zone),
                    "control": pump_resp.get("control"),
                }
                if isinstance(pump_resp, dict)
                else redis_data["pump"]
            )

        zone_alerts = [
            a for a in (alerts_resp or [])
            if a.get("zone_id") in (zone, None)
        ]

        flat_values: Dict[str, Optional[float]] = {}
        timestamps: List[str] = []
        for s in all_sensors:
            entry = readings.get(s)
            flat_values[s] = entry.get("value") if isinstance(entry, dict) else None
            if isinstance(entry, dict) and entry.get("event_time"):
                timestamps.append(entry["event_time"])

        has_data = any(v is not None for v in flat_values.values())
        latest_ts = max(timestamps) if timestamps else None

        return {
            "greenhouse_id": gh,
            "zone_id": zone,
            "has_data": has_data,
            "readings": readings,
            "pump": pump,
            "active_alerts": zone_alerts,
            "flat_values": flat_values,
            **flat_values,
            "timestamp": latest_ts,
        }

    async def get_aggregates(
        self,
        gh: str,
        sensor_type: str,
        start_dt: datetime,
        end_dt: datetime,
        zone: Optional[str] = None,
        max_items: int = 4000,
        auth_header: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        canonical = normalize_sensor_type(sensor_type) or sensor_type
        scope = get_sensors_by_type().get(canonical, {}).get("scope", "zone")
        eff_zone = None if scope == "greenhouse" else zone

        items: List[Dict[str, Any]] = []
        cursor: Optional[str] = None
        while len(items) < max_items:
            page_limit = min(2000, max_items - len(items))
            data = await self._get_json(
                "/api/bigdata/aggregates",
                params={
                    "gh": gh,
                    "sensor_type": canonical,
                    "from": _iso_utc(start_dt),
                    "to": _iso_utc(end_dt),
                    "zone": eff_zone,
                    "limit": page_limit,
                    "cursor": cursor,
                },
                auth_header=auth_header,
            )
            if not isinstance(data, dict):
                break
            batch = data.get("items") or []
            items.extend(batch)
            cursor = data.get("next_cursor")
            if not cursor or not batch:
                break
        return items[:max_items]

    async def get_readings(
        self,
        gh: str,
        sensor_type: str,
        start_dt: datetime,
        end_dt: datetime,
        zone: Optional[str] = None,
        limit: int = 1000,
        auth_header: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        canonical = normalize_sensor_type(sensor_type) or sensor_type
        scope = get_sensors_by_type().get(canonical, {}).get("scope", "zone")
        eff_zone = None if scope == "greenhouse" else zone
        data = await self._get_json(
            "/api/bigdata/readings",
            params={
                "gh": gh,
                "sensor_type": canonical,
                "from": _iso_utc(start_dt),
                "to": _iso_utc(end_dt),
                "zone": eff_zone,
                "limit": limit,
            },
            auth_header=auth_header,
        )
        if isinstance(data, dict):
            return list(data.get("items") or [])
        return []

    async def get_daily_stats(
        self,
        gh: str,
        sensor_type: str,
        zone: Optional[str] = None,
        days: int = 7,
        from_day=None,
        to_day=None,
        auth_header: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        canonical = normalize_sensor_type(sensor_type) or sensor_type
        scope = get_sensors_by_type().get(canonical, {}).get("scope", "zone")
        eff_zone = None if scope == "greenhouse" else zone
        params: Dict[str, Any] = {
            "gh": gh,
            "sensor_type": canonical,
            "zone": eff_zone,
        }
        if from_day is not None and to_day is not None:
            params["from"] = from_day.isoformat() if hasattr(from_day, "isoformat") else str(from_day)
            params["to"] = to_day.isoformat() if hasattr(to_day, "isoformat") else str(to_day)
        else:
            params["days"] = days
        data = await self._get_json("/api/bigdata/daily-stats", params=params, auth_header=auth_header)
        if isinstance(data, dict):
            return list(data.get("stats") or [])
        return []

    async def get_alerts(
        self,
        gh: str,
        status: str = "all",
        start_dt: Optional[datetime] = None,
        end_dt: Optional[datetime] = None,
        limit: int = 200,
        auth_header: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {
            "gh": gh,
            "status": status,
            "limit": limit,
        }
        if start_dt is not None:
            params["from"] = _iso_utc(start_dt)
        if end_dt is not None:
            params["to"] = _iso_utc(end_dt)
        data = await self._get_json("/api/bigdata/alerts", params=params, auth_header=auth_header)
        if isinstance(data, dict):
            return list(data.get("alerts") or [])
        return []

    async def fetch_sensor_data(
        self,
        gh: str = "gh01",
        zone: str = "z1",
        hours_back: Optional[int] = None,
        *,
        hours: Optional[int] = None,
        interval_minutes: Optional[int] = None,
        auth_header: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Lấy chuỗi dữ liệu hợp nhất 10 cảm biến cho (gh, zone) từ Big Data aggregates/latest."""
        effective_hours = hours_back if hours_back is not None else (hours if hours is not None else 24)
        end_dt = datetime.now(timezone.utc)
        start_dt = end_dt - timedelta(hours=effective_hours)

        buckets: Dict[str, Dict[str, Any]] = {}
        for sensor in get_all_sensor_types():
            items = await self.get_aggregates(
                gh,
                sensor,
                start_dt,
                end_dt,
                zone=zone,
                max_items=1000,
                auth_header=auth_header,
            )
            for item in items:
                ts = item.get("window_start")
                if not ts:
                    continue
                bucket = buckets.setdefault(ts, {"timestamp": ts, "greenhouse_id": gh, "zone_id": zone})
                bucket[sensor] = item.get("avg")

        if buckets:
            rows = sorted(buckets.values(), key=lambda r: r["timestamp"], reverse=True)
            return rows

        # Fallback: lấy điểm mới nhất nếu chưa có aggregate
        latest = await self.get_zone_latest(gh, zone, auth_header=auth_header)
        if latest.get("has_data"):
            row = {
                "timestamp": latest.get("timestamp") or _iso_utc(end_dt),
                "greenhouse_id": gh,
                "zone_id": zone,
                **latest.get("flat_values", {}),
            }
            return [row]
        return []

    async def get_irrigation_history(
        self,
        gh: str = "gh01",
        zone: Optional[str] = None,
        days_back: Optional[int] = None,
        *,
        days: Optional[int] = None,
        auth_header: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Lấy lịch sử tưới từ Core Operations (/api/control/history)."""
        effective_days = days_back if days_back is not None else (days if days is not None else 14)
        data = await self._get_json(
            "/api/control/history",
            params={"days": effective_days, "gh": gh, "zone": zone},
            auth_header=auth_header,
        )
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            events = data.get("irrigation_events") or data.get("items") or data.get("events") or []
            if isinstance(events, list):
                if zone:
                    filtered = [
                        ev for ev in events
                        if not isinstance(ev, dict)
                        or ev.get("zone_id") in (None, zone)
                        and ev.get("greenhouse_id") in (None, gh)
                    ]
                    return filtered
                return events
        return []

    async def send_recommendation(
        self,
        recommendation_data: Dict[str, Any],
        priority: str = "normal",
        auth_header: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Gửi khuyến nghị tưới đến Core Operations (/api/control/recommendation)."""
        await self.initialize()
        endpoint = f"{self.base_url}/api/control/recommendation"
        payload = {
            "source": "ai_service",
            "recommendation": recommendation_data,
            "priority": priority,
            "timestamp": _iso_utc(),
        }
        try:
            async with self.session.post(
                endpoint,
                json=payload,
                headers=self._build_headers(auth_header),
            ) as response:
                text = await response.text()
                if response.status in (200, 202):
                    try:
                        return json.loads(text)
                    except ValueError:
                        return {"success": True, "message": text}
                logger.warning(f"Core Operations returned {response.status}: {text}")
                return {
                    "success": False,
                    "error": f"API error: {response.status}",
                    "message": text,
                }
        except Exception as exc:
            logger.warning(f"Failed to send recommendation via HTTP: {exc}")
            if self.redis:
                try:
                    stored = self.store_recommendation_in_redis(recommendation_data, priority)
                    if stored:
                        return {
                            "success": True,
                            "message": "Recommendation stored in Redis (API fallback)",
                            "via": "redis_fallback",
                            "accepted": True,
                            "action_taken": "queued",
                        }
                except Exception as redis_err:
                    logger.error(f"Redis fallback failed: {redis_err}")
            return {"success": False, "error": str(exc)}

    def store_recommendation_in_redis(self, recommendation_data: Dict[str, Any], priority: str = "normal") -> bool:
        if not self.redis:
            return False
        try:
            now = datetime.now(timezone.utc)
            gh = recommendation_data.get("greenhouse_id") or "gh01"
            zone = recommendation_data.get("zone_id") or "z1"
            key = f"{self.redis_key_prefix}recommendation:{gh}:{zone}:{now.strftime('%Y%m%d%H%M%S')}"
            data = {
                "recommendation": recommendation_data,
                "priority": priority,
                "timestamp": _iso_utc(now),
                "from": "ai_service",
            }
            self.redis.setex(key, 86400, json.dumps(data, ensure_ascii=False))
            self.redis.publish(
                "notifications:recommendations",
                json.dumps({
                    "type": "new_recommendation",
                    "key": key,
                    "greenhouse_id": gh,
                    "zone_id": zone,
                    "priority": priority,
                    "timestamp": _iso_utc(now),
                }),
            )
            return True
        except Exception as exc:
            logger.error(f"Error storing recommendation in Redis: {exc}")
            return False
