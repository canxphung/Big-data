"""Main Greenhouse AI Service coordinating 10-sensor models, Big Data pipeline, and recommendations."""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
from config.config import DEFAULT_GREENHOUSE_ID, DEFAULT_IRRIGATION_DURATION, DEFAULT_ZONE_ID
from src.core.cache_manager import APICacheManager
from src.core.catalog import (
    evaluate_sensor_status,
    get_all_sensor_types,
    get_catalog_version,
    get_default_zones,
    get_sensors_by_type,
    normalize_sensor_dict,
)
from src.core.decision_engine import DecisionEngine
from src.core.model_registry import ModelRegistry
from src.core.resource_optimizer import ResourceOptimizer
from src.database import check_db_connection, get_db_session, init_db
from src.database.recommendations import RecommendationRecord
from src.database.sensor_data import SensorData
from src.external_api.core_operations_integration import CoreOperationsIntegration
from src.external_api.openai_client import OpenAIClient

logger = logging.getLogger("greenhouse_ai_service")


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class GreenhouseAIService:
    """Main AI service class integrated with 12-zone / 10-sensor Big Data pipeline."""

    def __init__(self, use_api: bool = True, config=None):
        self.config = config
        init_db()

        self.model_registry = ModelRegistry()
        self.cache_manager = APICacheManager()
        self.resource_optimizer = ResourceOptimizer(self.config, self.model_registry)
        self.core_ops_integration = CoreOperationsIntegration(self.config)

        self.openai_client: Optional[OpenAIClient] = None
        if use_api:
            client = OpenAIClient(use_cache=True)
            self.openai_client = client if client.enabled else None

        self.decision_engine = DecisionEngine()
        self.decision_engine.initialize_components(
            use_local_models=True,
            use_api=use_api,
            resource_optimizer_instance=self.resource_optimizer,
        )

        self.is_running = False
        self.recommendation_store: Dict[str, Dict[str, Any]] = {}
        self.stats = {
            "recommendations_created": 0,
            "recommendations_sent": 0,
            "api_calls": 0,
            "last_api_call": None,
            "messages_processed": 0,
            "service_start_time": datetime.now(timezone.utc),
        }

    def start(self):
        if self.is_running:
            return
        init_db()
        self.is_running = True
        self._start_background_tasks()
        logger.info("Greenhouse AI Service started successfully")

    async def stop(self):
        if not self.is_running:
            return
        self.is_running = False
        if hasattr(self.core_ops_integration, "close"):
            await self.core_ops_integration.close()
        logger.info("Greenhouse AI Service stopped successfully")

    async def process_sensor_data(self, sensor_data: Dict[str, Any]) -> Dict[str, Any]:
        """Store 10-sensor readings in DB, run decision engine & advisories, and create recommendation if needed."""
        gh = sensor_data.get("greenhouse_id") or DEFAULT_GREENHOUSE_ID
        zone = sensor_data.get("zone_id") or DEFAULT_ZONE_ID
        norm = normalize_sensor_dict(sensor_data)

        try:
            with get_db_session() as session:
                SensorData.create(
                    session=session,
                    greenhouse_id=gh,
                    zone_id=zone,
                    temperature=norm.get("temperature"),
                    humidity=norm.get("humidity"),
                    light=norm.get("light"),
                    soil_moisture=norm.get("soil_moisture"),
                    co2=norm.get("co2"),
                    soil_temperature=norm.get("soil_temperature"),
                    soil_ph=norm.get("soil_ph"),
                    soil_ec=norm.get("soil_ec"),
                    water_level=norm.get("water_level"),
                    water_flow=norm.get("water_flow"),
                    source=sensor_data.get("source") or "api",
                )
        except Exception as exc:
            logger.warning(f"Failed to persist sensor data to DB: {exc}")

        decision = self.decision_engine.get_irrigation_decision(norm)
        advisories = self.resource_optimizer.evaluate_advisories(
            norm,
            plant_types=["default"],
            pump_state=sensor_data.get("pump_state"),
        )
        actions_taken: List[str] = []

        if decision.get("should_irrigate") and decision.get("confidence", 0.0) >= 0.7:
            rec = await self.create_irrigation_recommendation(
                plant_types=["default"],
                greenhouse_id=gh,
                zone_id=zone,
                sensor_snapshot_override={**norm, "greenhouse_id": gh, "zone_id": zone},
                priority="normal",
                auto_generated=True,
                auto_send=False,
            )
            actions_taken.append(f"Created automatic irrigation recommendation (ID: {rec['id']})")

        return {
            "greenhouse_id": gh,
            "zone_id": zone,
            "decision": decision,
            "advisories": advisories,
            "actions_taken": actions_taken,
            "timestamp": _utc_iso(),
        }

    async def process_user_message(
        self,
        message_text: str,
        user_id: Optional[str] = None,
        greenhouse_id: Optional[str] = None,
        zone_id: Optional[str] = None,
        auth_header: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Process Vietnamese user chat message against live 10-sensor / 12-zone context."""
        self.stats["messages_processed"] += 1
        parsed = self.decision_engine.process_user_message(message_text)
        intent = parsed["intent"]
        entities = dict(parsed.get("entities") or {})
        action = parsed.get("action") or {"type": "none", "parameters": {}}

        target_gh = entities.get("greenhouse_id") or greenhouse_id or DEFAULT_GREENHOUSE_ID
        target_zone = entities.get("zone_id") or zone_id or DEFAULT_ZONE_ID

        latest = await self.core_ops_integration.get_zone_latest(target_gh, target_zone, auth_header=auth_header)
        if not latest.get("has_data"):
            local_fallback = self._get_current_sensor_data(target_gh, target_zone)
            if any(local_fallback.get(s) is not None for s in get_all_sensor_types()):
                latest = self._wrap_local_as_latest(target_gh, target_zone, local_fallback)

        flat_sensors = dict(latest.get("flat_values") or {})
        pump_info = latest.get("pump") or {}
        active_alerts = list(latest.get("active_alerts") or [])
        advisories = self.resource_optimizer.evaluate_advisories(
            flat_sensors,
            plant_types=["default"],
            pump_state=pump_info.get("state"),
            active_alerts=active_alerts,
        )

        actions_taken: List[str] = []
        recommendation_id: Optional[str] = None
        extra_context_parts: List[str] = []
        response_text = ""

        if action["type"] == "compare_zones":
            zone_snapshots = []
            for z in get_default_zones():
                z_latest = await self.core_ops_integration.get_zone_latest(target_gh, z, auth_header=auth_header)
                z_vals = z_latest.get("flat_values") or {}
                zone_snapshots.append((z, z_vals, (z_latest.get("pump") or {}).get("state")))
            response_text = self._format_compare_zones(target_gh, zone_snapshots)
            extra_context_parts.append(response_text)
            actions_taken.append(f"Compared zones in {target_gh}")

        elif action["type"] == "query_alerts":
            gh_alerts = await self.core_ops_integration.get_alerts(target_gh, status="active", limit=50, auth_header=auth_header)
            if entities.get("zone_id"):
                gh_alerts = [a for a in gh_alerts if a.get("zone_id") in (target_zone, None)]
            response_text = self._format_alerts_response(target_gh, entities.get("zone_id"), gh_alerts)
            extra_context_parts.append(response_text)
            actions_taken.append(f"Checked active alerts for {target_gh}")

        elif action["type"] == "recommend_irrigation":
            rec = await self.create_irrigation_recommendation(
                plant_types=["tomato"],
                greenhouse_id=target_gh,
                zone_id=target_zone,
                priority="normal",
                auto_send=False,
                auth_header=auth_header,
            )
            recommendation_id = rec["id"]
            actions_taken.append(f"Created recommendation {recommendation_id}")
            if rec.get("blocked_reason") == "water_tank_critical_low":
                response_text = f"Không thể khuyến nghị tưới cho {target_gh}/{target_zone}: {rec['reason']}"
            elif rec.get("should_irrigate"):
                response_text = (
                    f"Khuyến nghị tưới cho {target_gh}/{target_zone} (ID: {recommendation_id}): "
                    f"nên tưới {rec['duration_minutes']} phút lúc {rec.get('irrigation_time') or 'ngay'} — {rec['reason']}"
                )
            else:
                response_text = f"Khuyến nghị cho {target_gh}/{target_zone} (ID: {recommendation_id}): chưa cần tưới — {rec['reason']}"
            extra_context_parts.append(response_text)

        elif action["type"] == "activate_pump":
            duration = int(action["parameters"].get("duration_minutes", DEFAULT_IRRIGATION_DURATION))
            water_level = flat_sensors.get("water_level")
            if water_level is not None and water_level < 15.0:
                response_text = (
                    f"Từ chối bật bơm tại {target_gh}/{target_zone} vì mực nước bồn chứa ({water_level:.1f}%) "
                    "đang dưới ngưỡng an toàn 15%."
                )
                actions_taken.append("Blocked pump activation due to critical low water_level")
            else:
                rec = await self.create_irrigation_recommendation(
                    plant_types=["default"],
                    greenhouse_id=target_gh,
                    zone_id=target_zone,
                    priority="high",
                    auto_send=True,
                    duration_override=duration,
                    auth_header=auth_header,
                )
                recommendation_id = rec["id"]
                actions_taken.append(f"Created and dispatched high-priority recommendation {recommendation_id} ({duration}m)")
                if rec.get("sent_to_core"):
                    response_text = (
                        f"Đã tạo và gửi lệnh tưới {duration} phút cho {target_gh}/{target_zone} "
                        f"(ID: {recommendation_id}, mã lệnh: {rec.get('core_command_id') or 'đang xử lý'})."
                    )
                else:
                    response_text = (
                        f"Đã tạo khuyến nghị tưới {duration} phút cho {target_gh}/{target_zone} (ID: {recommendation_id}), "
                        f"nhưng gửi sang Core Operations chưa thành công: {rec.get('reason', '')}."
                    )
            extra_context_parts.append(response_text)

        elif action["type"] == "deactivate_pump":
            rec_payload = {
                "id": str(uuid.uuid4()),
                "greenhouse_id": target_gh,
                "zone_id": target_zone,
                "should_irrigate": False,
                "duration_minutes": 0,
                "action": "off",
                "reason": "Người dùng yêu cầu dừng tưới qua trợ lý AI",
            }
            send_res = await self.core_ops_integration.send_recommendation(
                rec_payload, priority="high", auth_header=auth_header
            )
            actions_taken.append(f"Requested pump stop for {target_gh}/{target_zone}")
            response_text = (
                f"Đã gửi yêu cầu dừng bơm cho {target_gh}/{target_zone}."
                if send_res.get("success")
                else f"Đã ghi nhận yêu cầu dừng bơm tại {target_gh}/{target_zone} (trạng thái core: {send_res.get('message', 'đã lưu')})."
            )

        elif action["type"] == "get_sensor_data":
            sensor_type = action["parameters"].get("sensor_type")
            response_text = self._format_single_sensor_response(target_gh, target_zone, sensor_type, latest)
            actions_taken.append(f"Retrieved {sensor_type} for {target_gh}/{target_zone}")

        elif action["type"] == "schedule_irrigation":
            sched = await self.get_optimized_irrigation_schedule(days=14, gh=target_gh, zone=target_zone)
            slots = (sched.get("schedule") or [{}])[0].get("schedule", [])
            slot_str = ", ".join(f"{s['time']} ({s['duration_minutes']} phút)" for s in slots) or "06:00, 18:00"
            response_text = (
                f"Lịch tưới tối ưu đề xuất cho {target_gh}/{target_zone}: {slot_str}. {sched.get('recommendation', '')}"
            )
            actions_taken.append(f"Generated optimal schedule for {target_gh}/{target_zone}")

        elif action["type"] == "get_system_status":
            response_text = self._format_full_status_response(target_gh, target_zone, latest, advisories)
            actions_taken.append(f"Retrieved 10-sensor status for {target_gh}/{target_zone}")

        else:
            if not latest.get("has_data"):
                response_text = (
                    f"Hiện chưa có số đo mới tại {target_gh}/{target_zone}. "
                    "Bạn có thể hỏi trạng thái 10 cảm biến, so sánh 4 zone, kiểm tra cảnh báo hoặc tạo khuyến nghị tưới."
                )
            else:
                response_text = self._format_full_status_response(target_gh, target_zone, latest, advisories)

        # Optional Gemini enhancement when GOOGLE_API_KEY is configured and no direct command action was executed
        llm_source = parsed.get("source", "local_model")
        if (
            self.openai_client is not None
            and self.openai_client.enabled
            and action["type"] not in ("activate_pump", "deactivate_pump", "recommend_irrigation")
        ):
            try:
                ctx = "\n".join(filter(None, [
                    f"Nhà kính/Zone: {target_gh}/{target_zone}",
                    f"Bơm: state={pump_info.get('state')}, mode={pump_info.get('mode')}",
                    f"Cảnh báo đang mở: {len(active_alerts)}",
                    f"Tóm tắt chuẩn: {response_text}",
                    *extra_context_parts,
                ]))
                llm_text = self.openai_client.generate_response(intent, entities, flat_sensors, ctx)
                if llm_text:
                    response_text = llm_text
                    llm_source = "gemini_api"
                    self.stats["api_calls"] += 1
                    self.stats["last_api_call"] = datetime.now(timezone.utc)
            except Exception as exc:
                logger.warning(f"Gemini generate_response failed, keeping deterministic reply: {exc}")

        return {
            "response": response_text,
            "intent": intent,
            "greenhouse_id": target_gh,
            "zone_id": target_zone,
            "entities": entities,
            "sensor_context": {
                "has_data": bool(latest.get("has_data")),
                "flat_values": flat_sensors,
                "pump": pump_info,
                "active_alerts_count": len(active_alerts),
            },
            "advisories": advisories,
            "recommendation_id": recommendation_id,
            "actions_taken": actions_taken,
            "source": llm_source,
            "timestamp": _utc_iso(),
        }

    async def create_irrigation_recommendation(
        self,
        plant_types: List[str],
        zones: Optional[List[Any]] = None,
        priority: str = "normal",
        auto_generated: bool = False,
        auto_send: bool = False,
        greenhouse_id: str = "gh01",
        zone_id: Optional[str] = "z1",
        sensor_snapshot_override: Optional[Dict[str, Any]] = None,
        duration_override: Optional[float] = None,
        auth_header: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Tạo khuyến nghị tưới cho 1 zone hoặc cả 4 zone dựa trên dữ liệu thực 10 cảm biến."""
        gh = greenhouse_id or DEFAULT_GREENHOUSE_ID
        plants = plant_types or ["tomato"]
        rec_id = str(uuid.uuid4())
        now_iso = _utc_iso()

        zone_inputs: List[Dict[str, Any]] = []
        primary_snapshot: Dict[str, Any] = {}
        primary_pump_state: Optional[str] = None
        all_alerts: List[Dict[str, Any]] = []

        if zones:
            for idx, z in enumerate(zones):
                zd = z.model_dump() if hasattr(z, "model_dump") else (z.dict() if hasattr(z, "dict") else dict(z))
                zid = zd.get("zone_id") or zd.get("id") or f"z{idx + 1}"
                z_latest = await self.core_ops_integration.get_zone_latest(gh, zid, auth_header=auth_header)
                z_flat = dict(z_latest.get("flat_values") or {})
                if zd.get("soil_moisture") is not None:
                    z_flat["soil_moisture"] = zd["soil_moisture"]
                for s in get_all_sensor_types():
                    if zd.get(s) is not None:
                        z_flat[s] = zd[s]
                z_pump = (z_latest.get("pump") or {}).get("state")
                z_alerts = list(z_latest.get("active_alerts") or [])
                all_alerts.extend(z_alerts)
                zone_inputs.append({
                    **zd,
                    "id": zid,
                    "zone_id": zid,
                    "plant_types": zd.get("plant_types") or plants,
                    "sensors": z_flat,
                    "soil_moisture": z_flat.get("soil_moisture"),
                    "pump_state": z_pump,
                    "active_alerts": z_alerts,
                })
                if idx == 0:
                    primary_snapshot = z_flat
                    primary_pump_state = z_pump
        else:
            target_zones = get_default_zones() if (zone_id is None or zone_id == "all") else [zone_id]
            for idx, zid in enumerate(target_zones):
                if sensor_snapshot_override and len(target_zones) == 1:
                    z_flat = normalize_sensor_dict(sensor_snapshot_override)
                    z_pump = sensor_snapshot_override.get("pump_state")
                    z_alerts = []
                else:
                    z_latest = await self.core_ops_integration.get_zone_latest(gh, zid, auth_header=auth_header)
                    if not z_latest.get("has_data"):
                        local_fb = self._get_current_sensor_data(gh, zid)
                        if any(local_fb.get(s) is not None for s in get_all_sensor_types()):
                            z_latest = self._wrap_local_as_latest(gh, zid, local_fb)
                    z_flat = dict(z_latest.get("flat_values") or {})
                    z_pump = (z_latest.get("pump") or {}).get("state")
                    z_alerts = list(z_latest.get("active_alerts") or [])
                all_alerts.extend(z_alerts)
                zone_inputs.append({
                    "id": zid,
                    "zone_id": zid,
                    "name": zid,
                    "plant_types": plants,
                    "sensors": z_flat,
                    "soil_moisture": z_flat.get("soil_moisture"),
                    "pump_state": z_pump,
                    "active_alerts": z_alerts,
                })
                if idx == 0:
                    primary_snapshot = z_flat
                    primary_pump_state = z_pump

        optimized = self.resource_optimizer.optimize_schedule(
            primary_snapshot,
            plants,
            zones=zone_inputs,
            pump_state=primary_pump_state,
            active_alerts=all_alerts,
        )

        if duration_override is not None and optimized.get("blocked_reason") != "water_tank_critical_low":
            dur = float(duration_override)
            optimized["should_irrigate"] = dur > 0
            optimized["duration_minutes"] = dur
            for zr in optimized.get("zones") or []:
                zr["should_irrigate"] = dur > 0
                zr["duration_minutes"] = dur

        observed_flow = primary_snapshot.get("water_flow")
        current_usage = self._estimate_current_water_usage(optimized.get("zones") or [], primary_snapshot)
        savings = self.resource_optimizer.calculate_water_savings(
            current_usage,
            optimized,
            flow_rate_l_min=observed_flow,
        )

        decision_conf = 0.0
        if primary_snapshot.get("soil_moisture") is not None:
            try:
                dec = self.decision_engine.get_irrigation_decision(primary_snapshot)
                decision_conf = float(dec.get("confidence", 0.75))
            except Exception:
                decision_conf = 0.75

        status = "skipped" if optimized.get("blocked_reason") == "missing_sensor_data" else "created"

        recommendation: Dict[str, Any] = {
            "id": rec_id,
            "timestamp": now_iso,
            "greenhouse_id": gh,
            "zone_id": zone_id,
            "plant_types": plants,
            "should_irrigate": bool(optimized.get("should_irrigate", False)),
            "blocked_reason": optimized.get("blocked_reason"),
            "confidence": round(decision_conf, 4),
            "zones": optimized.get("zones") or [],
            "duration_minutes": float(optimized.get("duration_minutes") or 0.0),
            "irrigation_time": optimized.get("irrigation_time"),
            "irrigation_datetime": optimized.get("irrigation_datetime"),
            "soil_moisture": optimized.get("soil_moisture"),
            "water_level": primary_snapshot.get("water_level"),
            "sensor_snapshot": primary_snapshot,
            "advisories": optimized.get("advisories") or [],
            "reason": optimized.get("reason") or "",
            "water_savings": savings,
            "status": status,
            "sent_to_core": False,
            "core_command_id": None,
            "auto_generated": auto_generated,
        }

        self.recommendation_store[rec_id] = recommendation
        self.stats["recommendations_created"] += 1
        self._persist_recommendation(recommendation)

        if auto_send and recommendation["should_irrigate"]:
            send_res = await self.send_recommendation_to_core(rec_id, priority=priority, auth_header=auth_header)
            recommendation["sent_to_core"] = bool(send_res.get("success", False))
            recommendation["status"] = "sent" if send_res.get("success") else recommendation["status"]
            recommendation["core_command_id"] = send_res.get("core_command_id")

        return recommendation

    def _persist_recommendation(self, recommendation: Dict[str, Any]) -> None:
        try:
            with get_db_session() as session:
                RecommendationRecord.upsert_from_recommendation(session, recommendation)
        except Exception as exc:
            logger.warning(f"Could not persist recommendation to DB (using in-memory fallback): {exc}")

    async def send_recommendation_to_core(
        self,
        recommendation_id: str,
        priority: str = "normal",
        auth_header: Optional[str] = None,
    ) -> Dict[str, Any]:
        recommendation = await self.get_recommendation_by_id(recommendation_id)
        if not recommendation:
            return {
                "success": False,
                "not_found": True,
                "message": f"Recommendation {recommendation_id} not found",
            }

        result = await self.core_ops_integration.send_recommendation(
            recommendation, priority=priority, auth_header=auth_header
        )
        command_ids = result.get("command_ids") or []
        core_command_id = result.get("command_id") or (command_ids[0] if command_ids else None)

        if result.get("success", False):
            new_status = "applied" if result.get("action_taken") in ("immediate_irrigation", "auto_irrigation") else "sent"
            recommendation["sent_to_core"] = True
            recommendation["status"] = new_status
            recommendation["core_command_id"] = core_command_id
            recommendation["result"] = result
            self.stats["recommendations_sent"] += 1
            self.recommendation_store[recommendation_id] = recommendation

            try:
                with get_db_session() as session:
                    RecommendationRecord.update_delivery(
                        session,
                        rec_id=recommendation_id,
                        status=new_status,
                        sent_to_core=True,
                        core_command_id=core_command_id,
                        result=result,
                    )
            except Exception as exc:
                logger.warning(f"Could not update recommendation delivery in DB: {exc}")

        return {**result, "core_command_id": core_command_id}

    async def get_recommendation_by_id(self, recommendation_id: str) -> Optional[Dict[str, Any]]:
        try:
            with get_db_session() as session:
                row = RecommendationRecord.get_by_id(session, recommendation_id)
                if row is not None:
                    return row.to_recommendation_dict()
        except Exception as exc:
            logger.debug(f"DB lookup for recommendation {recommendation_id} failed: {exc}")
        return self.recommendation_store.get(recommendation_id)

    async def get_recommendation_history(
        self,
        limit: int = 20,
        days: int = 30,
        gh: Optional[str] = None,
        zone: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        db_items: List[Dict[str, Any]] = []
        seen_ids = set()
        try:
            with get_db_session() as session:
                rows = RecommendationRecord.list_history(
                    session, greenhouse_id=gh, zone_id=zone, days=days, limit=limit
                )
                for row in rows:
                    item = row.to_history_dict()
                    db_items.append(item)
                    seen_ids.add(row.id)
        except Exception as exc:
            logger.debug(f"DB history query failed, using in-memory fallback: {exc}")

        for rec_id, rec in self.recommendation_store.items():
            if rec_id in seen_ids:
                continue
            if gh and rec.get("greenhouse_id") != gh:
                continue
            if zone and zone != "all" and rec.get("zone_id") != zone:
                continue
            db_items.append({
                "id": rec_id,
                "timestamp": rec.get("timestamp"),
                "greenhouse_id": rec.get("greenhouse_id", "gh01"),
                "zone_id": rec.get("zone_id"),
                "status": rec.get("status", "created"),
                "sent_to_core": bool(rec.get("sent_to_core", False)),
                "core_command_id": rec.get("core_command_id"),
                "recommendation": rec,
                "water_savings": rec.get("water_savings"),
                "result": rec.get("result"),
            })

        db_items.sort(key=lambda x: x.get("timestamp") or "", reverse=True)
        return db_items[:limit]

    async def get_optimized_irrigation_schedule(
        self,
        days: int = 14,
        gh: str = "gh01",
        zone: Optional[str] = "z1",
        plant_type: str = "tomato",
        auth_header: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Tạo lịch tưới tối ưu dựa trên daily-stats / aggregates thực tế của (gh, zone)."""
        eff_zone = zone or "z1"
        sensor_rows: List[Dict[str, Any]] = []

        for stype in ("soil_moisture", "temperature", "humidity", "light", "water_flow"):
            stats = await self.core_ops_integration.get_daily_stats(
                gh, stype, zone=eff_zone, days=days, auth_header=auth_header
            )
            for row in stats:
                sensor_rows.append({"sensor_type": stype, **row})

        aggs = await self.core_ops_integration.fetch_sensor_data(
            gh=gh, zone=eff_zone, hours_back=min(days * 24, 168), auth_header=auth_header
        )
        irrigation_history = await self.core_ops_integration.get_irrigation_history(
            gh=gh, zone=eff_zone, days_back=days, auth_header=auth_header
        )

        data_points = len(sensor_rows) + len(aggs)
        best_hours = self._analyze_optimal_irrigation_times(aggs, irrigation_history, plant_type)

        schedule = []
        for day in ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]:
            slots = []
            for hour, eff, reason in best_hours:
                slots.append({
                    "time": f"{hour:02d}:00",
                    "duration_minutes": 10 if eff >= 0.75 else 6,
                    "effectiveness": round(eff, 2),
                    "reason": reason,
                })
            schedule.append({"day": day, "schedule": slots})

        return {
            "greenhouse_id": gh,
            "zone_id": eff_zone,
            "plant_type": plant_type,
            "analysis_period_days": days,
            "data_points_analyzed": data_points,
            "schedule": schedule,
            "recommendation": (
                f"Lịch tưới tối ưu cho {gh}/{eff_zone} ({plant_type}) dựa trên {data_points} điểm dữ liệu "
                f"trong {days} ngày gần nhất, ưu tiên khung giờ mát ít bốc hơi (sáng sớm/chiều tối)."
            ),
        }

    def get_service_stats(self) -> Dict[str, Any]:
        uptime = (datetime.now(timezone.utc) - self.stats["service_start_time"]).total_seconds()
        return {
            "is_running": self.is_running,
            "uptime_seconds": round(uptime, 2),
            "recommendations_created": self.stats["recommendations_created"],
            "recommendations_sent": self.stats["recommendations_sent"],
            "api_calls": self.stats["api_calls"],
            "messages_processed": self.stats["messages_processed"],
            "last_api_call": (
                self.stats["last_api_call"].isoformat() if self.stats["last_api_call"] else None
            ),
            "service_start_time": self.stats["service_start_time"].isoformat(),
            "llm_enabled": bool(self.openai_client and self.openai_client.enabled),
            "db_connected": check_db_connection(),
            "catalog_version": get_catalog_version(),
            "cache_stats": self.cache_manager.get_stats(),
        }

    def retrain_model(self, model_type: str) -> Dict[str, Any]:
        try:
            model = self.model_registry.train_new_model(model_type)
            if model_type == "irrigation":
                self.decision_engine.irrigation_model = model
            elif model_type == "chatbot":
                self.decision_engine.chatbot_model = model
            return {
                "success": True,
                "model_type": model_type,
                "version": model.version,
                "timestamp": _utc_iso(),
            }
        except Exception as exc:
            return {
                "success": False,
                "model_type": model_type,
                "error": str(exc),
                "timestamp": _utc_iso(),
            }

    def _get_current_sensor_data(self, gh: str = "gh01", zone: str = "z1") -> Dict[str, Any]:
        empty = {s: None for s in get_all_sensor_types()}
        empty.update({"greenhouse_id": gh, "zone_id": zone, "timestamp": None})
        try:
            with get_db_session() as session:
                latest = SensorData.get_latest(session, greenhouse_id=gh, zone_id=zone)
                if latest:
                    return latest.to_sensor_dict()
        except Exception as exc:
            logger.debug(f"DB _get_current_sensor_data error: {exc}")
        return empty

    def _wrap_local_as_latest(self, gh: str, zone: str, row: Dict[str, Any]) -> Dict[str, Any]:
        sensors_meta = get_sensors_by_type()
        ts = row.get("timestamp")
        readings: Dict[str, Optional[Dict[str, Any]]] = {}
        flat_values: Dict[str, Optional[float]] = {}
        for s in get_all_sensor_types():
            val = row.get(s)
            flat_values[s] = val
            if val is None:
                readings[s] = None
            else:
                meta = sensors_meta.get(s, {})
                readings[s] = {
                    "value": val,
                    "unit": meta.get("unit"),
                    "status": evaluate_sensor_status(s, val),
                    "quality": "valid",
                    "scope": meta.get("scope", "zone"),
                    "event_time": ts,
                    "age_s": 0.0,
                    "is_stale": False,
                    "source": row.get("source") or "local_db",
                }
        return {
            "greenhouse_id": gh,
            "zone_id": zone,
            "has_data": any(v is not None for v in flat_values.values()),
            "readings": readings,
            "pump": {"state": None, "mode": None, "control": None},
            "active_alerts": [],
            "flat_values": flat_values,
            **flat_values,
            "timestamp": ts,
        }

    def _estimate_current_water_usage(self, zone_recs: List[Dict[str, Any]], sensor_data: Dict[str, Any]) -> Dict[str, Any]:
        if zone_recs:
            zones_baseline = []
            for zr in zone_recs:
                sm = zr.get("soil_moisture")
                if sm is None:
                    zones_baseline.append({"should_irrigate": False, "duration_minutes": 0})
                    continue
                if sm < 30:
                    dur = 18
                elif sm < 45:
                    dur = 12
                elif sm < 60:
                    dur = 8
                else:
                    dur = 0
                zones_baseline.append({"should_irrigate": dur > 0, "duration_minutes": dur})
            return {"zones": zones_baseline}

        sm = sensor_data.get("soil_moisture")
        dur = 15 if (sm is not None and sm < 30) else (10 if (sm is not None and sm < 45) else 0)
        return {"should_irrigate": dur > 0, "duration_minutes": dur}

    def _analyze_optimal_irrigation_times(self, sensor_data, irrigation_history, plant_type: str = "tomato"):
        base_scores = {
            6: (0.92, "Sáng sớm mát mẻ, giảm bốc hơi nước"),
            18: (0.86, "Chiều mát, giúp rễ phục hồi qua đêm"),
            7: (0.80, "Đầu ngày trước khi bức xạ mặt trời tăng cao"),
            17: (0.74, "Cuối chiều khi nhiệt độ bắt đầu hạ"),
        }
        # Adjust using observed aggregates if available
        hot_hours = set()
        for row in sensor_data or []:
            ts = row.get("timestamp")
            temp = row.get("temperature")
            if ts and temp is not None and temp > 32:
                try:
                    dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
                    hot_hours.add(dt.hour)
                except ValueError:
                    pass

        candidates = []
        for hour, (score, reason) in base_scores.items():
            adj = score - (0.15 if hour in hot_hours else 0.0)
            candidates.append((hour, max(0.2, min(0.98, adj)), reason))
        candidates.sort(key=lambda x: x[1], reverse=True)
        return candidates[:2]

    @staticmethod
    def _format_single_sensor_response(gh: str, zone: str, sensor_type: str, latest: Dict[str, Any]) -> str:
        meta = get_sensors_by_type().get(sensor_type or "", {})
        label = meta.get("label", sensor_type)
        unit = meta.get("unit", "")
        entry = (latest.get("readings") or {}).get(sensor_type)
        if not entry or entry.get("value") is None:
            return f"Hiện chưa có số đo {label} tại {gh}/{zone}."
        val = entry["value"]
        status = entry.get("status", "unknown")
        stale_note = " (dữ liệu đã cũ)" if entry.get("is_stale") else ""
        return f"{label} tại {gh}/{zone} hiện tại là {val} {unit} (trạng thái: {status}){stale_note}.".replace("  ", " ")

    @staticmethod
    def _format_full_status_response(
        gh: str,
        zone: str,
        latest: Dict[str, Any],
        advisories: List[Dict[str, Any]],
    ) -> str:
        if not latest.get("has_data"):
            return f"Hiện chưa có dữ liệu cảm biến cho {gh}/{zone}."
        flat = latest.get("flat_values") or {}
        meta = get_sensors_by_type()
        pump = latest.get("pump") or {}
        pump_state = pump.get("state") or "chưa rõ"
        parts = []
        for s in get_all_sensor_types():
            v = flat.get(s)
            if v is not None:
                info = meta.get(s, {})
                parts.append(f"{info.get('label', s)}: {v} {info.get('unit', '')}".strip())
        summary = f"Trạng thái {gh}/{zone} (bơm: {pump_state}): " + "; ".join(parts) + "."
        if advisories:
            summary += " Lưu ý: " + " | ".join(a["message"] for a in advisories[:3])
        return summary

    @staticmethod
    def _format_compare_zones(gh: str, zone_snapshots: List[Any]) -> str:
        lines = [f"So sánh các zone trong {gh}:"]
        driest = None
        for zid, vals, pstate in zone_snapshots:
            sm = vals.get("soil_moisture")
            temp = vals.get("temperature")
            hum = vals.get("humidity")
            if sm is None and temp is None:
                lines.append(f"- {zid}: chưa có dữ liệu")
                continue
            if sm is not None and (driest is None or sm < driest[1]):
                driest = (zid, sm)
            lines.append(
                f"- {zid}: ẩm đất {sm if sm is not None else 'N/A'}%, "
                f"nhiệt độ {temp if temp is not None else 'N/A'}°C, "
                f"ẩm KK {hum if hum is not None else 'N/A'}%, bơm {pstate or 'N/A'}"
            )
        if driest is not None:
            lines.append(f"=> Zone khô nhất hiện tại là {driest[0]} ({driest[1]}%).")
        return "\n".join(lines)

    @staticmethod
    def _format_alerts_response(gh: str, zone: Optional[str], alerts: List[Dict[str, Any]]) -> str:
        scope_label = f"{gh}/{zone}" if zone else gh
        if not alerts:
            return f"Hiện không có cảnh báo nào đang mở tại {scope_label}."
        lines = [f"Có {len(alerts)} cảnh báo đang mở tại {scope_label}:"]
        for a in alerts[:5]:
            lines.append(
                f"- [{a.get('severity', 'warning')}] {a.get('zone_id') or gh} / {a.get('sensor_type')}: "
                f"{a.get('message') or a.get('rule')}"
            )
        return "\n".join(lines)

    def _start_background_tasks(self):
        def maintenance_task():
            while self.is_running:
                try:
                    self.cache_manager.perform_maintenance()
                except Exception as exc:
                    logger.debug(f"Maintenance task error: {exc}")
                for _ in range(3600):
                    if not self.is_running:
                        break
                    time.sleep(1)

        t = threading.Thread(target=maintenance_task, daemon=True)
        t.start()
