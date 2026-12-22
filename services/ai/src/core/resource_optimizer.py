"""Tối ưu hóa tài nguyên nước & khuyến nghị vi khí hậu/dinh dưỡng cho 10 cảm biến / 12 zone."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from src.core.catalog import (
    evaluate_sensor_status,
    get_all_sensor_types,
    get_sensors_by_type,
    get_timezone,
    load_plant_profiles,
    normalize_sensor_dict,
)

logger = logging.getLogger(__name__)


class ResourceOptimizer:
    """Tối ưu hóa lịch tưới & sinh cảnh báo/khuyến nghị nông học trên đủ 10 cảm biến."""

    def __init__(self, config, model_registry=None, weather_client=None):
        self.config = config
        self.model_registry = model_registry
        self.weather_client = weather_client

        ro_cfg = getattr(config, "RESOURCE_OPTIMIZATION", {}) or {}
        self.preferred_times = list(ro_cfg.get("preferred_times", ["06:00", "18:00"]))
        self.avoid_times = list(ro_cfg.get("avoid_times", ["12:00", "13:00"]))
        self.min_water_saving_percent = float(ro_cfg.get("min_water_saving_percent", 10))
        self.nominal_flow_l_min = float(getattr(config, "NOMINAL_FLOW_L_MIN", 8.0))
        self.plant_profiles = self._load_plant_profiles()

    def _load_plant_profiles(self) -> Dict[str, Dict[str, Any]]:
        try:
            return load_plant_profiles()
        except Exception as exc:
            logger.warning(f"Could not load plant profiles: {exc}")
            return {
                "default": {
                    "water_need_factor": 1.0,
                    "optimal_soil_moisture": 60,
                    "optimal_ph_range": [5.5, 7.5],
                    "optimal_ec_range": [0.8, 3.0],
                    "optimal_temp_range": [15, 35],
                    "drought_tolerance": 0.5,
                }
            }

    def _get_profile(self, plant_type: str) -> Dict[str, Any]:
        key = (plant_type or "default").strip().lower()
        return self.plant_profiles.get(key) or self.plant_profiles.get("default") or {
            "water_need_factor": 1.0,
            "optimal_soil_moisture": 60,
            "optimal_ph_range": [5.5, 7.5],
            "optimal_ec_range": [0.8, 3.0],
            "optimal_temp_range": [15, 35],
            "drought_tolerance": 0.5,
        }

    def evaluate_advisories(
        self,
        sensor_data: Dict[str, Any],
        plant_types: Optional[List[str]] = None,
        pump_state: Optional[str] = None,
        active_alerts: Optional[List[Dict[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        """Đánh giá 10 cảm biến (bồn nước, thủy lực, vi khí hậu, pH/EC) để sinh danh sách advisories."""
        norm = normalize_sensor_dict(sensor_data)
        profiles = [self._get_profile(p) for p in (plant_types or ["default"])]
        primary_profile = profiles[0]
        advisories: List[Dict[str, Any]] = []

        # 1. Mực nước bồn chứa (scope greenhouse)
        water_level = norm.get("water_level")
        if water_level is not None:
            if water_level < 15:
                advisories.append({
                    "sensor_type": "water_level",
                    "severity": "critical",
                    "message": f"Mực nước bồn chứa ở mức nguy hiểm ({water_level:.1f}% < 15%). Khóa tưới và nạp bổ sung nước ngay.",
                })
            elif water_level < 30:
                advisories.append({
                    "sensor_type": "water_level",
                    "severity": "warning",
                    "message": f"Mực nước bồn chứa thấp ({water_level:.1f}% < 30%). Giới hạn thời lượng tưới tối đa 50% và chuẩn bị nạp bồn.",
                })

        # 2. Thủy lực: water_flow + active alerts leak / pump_no_flow
        water_flow = norm.get("water_flow")
        eff_pump = (pump_state or "").strip().lower() or None
        if eff_pump == "off" and water_flow is not None and water_flow > 0.5:
            advisories.append({
                "sensor_type": "water_flow",
                "severity": "critical",
                "message": f"Phát hiện rò rỉ đường ống: bơm đang tắt nhưng lưu lượng vẫn đạt {water_flow:.2f} L/min. Kiểm tra van/đường ống.",
            })
        elif eff_pump == "on" and water_flow is not None and water_flow < 0.5:
            advisories.append({
                "sensor_type": "water_flow",
                "severity": "critical",
                "message": f"Bơm đang bật nhưng không có dòng chảy ({water_flow:.2f} L/min). Kiểm tra tắc nghẽn hoặc hụt nước.",
            })

        for alert in active_alerts or []:
            rule = alert.get("rule")
            if rule in ("leak", "pump_no_flow"):
                label = "rò rỉ nước (leak)" if rule == "leak" else "bơm chạy không tải (pump_no_flow)"
                advisories.append({
                    "sensor_type": alert.get("sensor_type") or "water_flow",
                    "severity": "critical",
                    "message": f"Đang có cảnh báo thủy lực {label} tại {alert.get('zone_id') or 'nhà kính'}. Kiểm tra van và đường ống.",
                })

        # 3. Đất & Dinh dưỡng: soil_ph, soil_ec
        soil_ph = norm.get("soil_ph")
        if soil_ph is not None:
            ph_min, ph_max = primary_profile.get("optimal_ph_range", [5.5, 7.5])
            if soil_ph < 5.0:
                advisories.append({
                    "sensor_type": "soil_ph",
                    "severity": "critical",
                    "message": f"Độ pH đất quá chua ({soil_ph:.2f} < 5.0). Bổ sung vôi/đệm pH trước khi bón phân.",
                })
            elif soil_ph < min(5.5, ph_min):
                advisories.append({
                    "sensor_type": "soil_ph",
                    "severity": "warning",
                    "message": f"Đất hơi chua (pH {soil_ph:.2f}, tối ưu {ph_min}-{ph_max}). Cân nhắc điều chỉnh pH.",
                })
            elif soil_ph > 8.0:
                advisories.append({
                    "sensor_type": "soil_ph",
                    "severity": "critical",
                    "message": f"Độ pH đất quá kiềm ({soil_ph:.2f} > 8.0), hạn chế hấp thu vi lượng.",
                })
            elif soil_ph > max(7.5, ph_max):
                advisories.append({
                    "sensor_type": "soil_ph",
                    "severity": "warning",
                    "message": f"Độ pH đất hơi kiềm ({soil_ph:.2f}, tối ưu {ph_min}-{ph_max}).",
                })

        soil_ec = norm.get("soil_ec")
        if soil_ec is not None:
            ec_min, ec_max = primary_profile.get("optimal_ec_range", [0.8, 3.0])
            if soil_ec > 4.0:
                advisories.append({
                    "sensor_type": "soil_ec",
                    "severity": "critical",
                    "message": f"Độ dẫn điện EC quá cao ({soil_ec:.2f} mS/cm > 4.0). Nguy cơ sốc mặn, cần tưới rửa muối bằng nước sạch.",
                })
            elif soil_ec > max(3.0, ec_max):
                advisories.append({
                    "sensor_type": "soil_ec",
                    "severity": "warning",
                    "message": f"EC đất cao ({soil_ec:.2f} mS/cm, tối ưu {ec_min}-{ec_max}). Nên tưới rửa muối bằng nước sạch, tạm ngưng châm phân.",
                })
            elif soil_ec < 0.5:
                advisories.append({
                    "sensor_type": "soil_ec",
                    "severity": "warning",
                    "message": f"EC đất rất thấp ({soil_ec:.2f} mS/cm < 0.5), cây thiếu dinh dưỡng hòa tan.",
                })
            elif soil_ec < min(0.8, ec_min):
                advisories.append({
                    "sensor_type": "soil_ec",
                    "severity": "info",
                    "message": f"EC đất thấp ({soil_ec:.2f} mS/cm, tối ưu {ec_min}-{ec_max}), cân nhắc bổ sung dinh dưỡng.",
                })

        # 4. Vi khí hậu: temperature, humidity, light, soil_temperature, co2
        now_utc = datetime.now(timezone.utc)
        for stype in ("temperature", "humidity", "light", "soil_temperature", "co2"):
            val = norm.get(stype)
            if val is None:
                continue
            status = evaluate_sensor_status(stype, val, event_time=now_utc)
            if status in ("warning", "critical"):
                meta = get_sensors_by_type().get(stype, {})
                label = meta.get("label", stype)
                unit = meta.get("unit", "")
                advisories.append({
                    "sensor_type": stype,
                    "severity": status,
                    "message": f"{label} đang ở mức {status} ({val:.1f} {unit}).".strip(),
                })

        # Deduplicate preserving order
        seen = set()
        unique: List[Dict[str, Any]] = []
        for adv in advisories:
            key = (adv["sensor_type"], adv["severity"], adv["message"])
            if key not in seen:
                seen.add(key)
                unique.append(adv)
        return unique

    def _calculate_water_needs(self, sensor_data: Dict[str, Any], plant_types: List[str]) -> Dict[str, float]:
        norm = normalize_sensor_dict(sensor_data)
        soil_moisture = norm.get("soil_moisture")
        if soil_moisture is None:
            return {p: 0.0 for p in (plant_types or ["default"])}

        temperature = norm.get("temperature") if norm.get("temperature") is not None else 25.0
        humidity = norm.get("humidity") if norm.get("humidity") is not None else 60.0
        light = norm.get("light") if norm.get("light") is not None else 2000.0
        soil_temp = norm.get("soil_temperature") if norm.get("soil_temperature") is not None else 22.0
        co2 = norm.get("co2") if norm.get("co2") is not None else 600.0

        # Hệ số bốc thoát hơi tổng hợp từ vi khí hậu
        temp_factor = max(0.0, temperature / 30.0) * max(0.1, 1.0 - (humidity / 100.0))
        light_boost = min(0.25, max(0.0, (light - 2000.0) / 30000.0))
        soil_temp_boost = min(0.15, max(0.0, (soil_temp - 24.0) / 40.0))
        co2_mod = -0.05 if co2 > 1000.0 else 0.0
        evap_factor = max(0.0, temp_factor + light_boost + soil_temp_boost + co2_mod)

        water_needs: Dict[str, float] = {}
        for plant in plant_types or ["default"]:
            profile = self._get_profile(plant)
            optimal_sm = float(profile.get("optimal_soil_moisture", 60))
            deficit = max(0.0, optimal_sm - soil_moisture)
            base_duration = deficit * 0.25
            need = base_duration * float(profile.get("water_need_factor", 1.0)) * (1.0 + evap_factor)
            need *= max(0.5, 2.0 - float(profile.get("drought_tolerance", 0.5)))
            water_needs[plant] = max(0.0, min(30.0, round(need, 1)))
        return water_needs

    def _determine_optimal_times(self, sensor_data: Dict[str, Any]) -> List[str]:
        norm = normalize_sensor_dict(sensor_data)
        times = list(self.preferred_times)
        temperature = norm.get("temperature") or 25.0
        light = norm.get("light") or 0.0
        if temperature > 30 or light > 10000:
            if "06:00" not in times:
                times.insert(0, "06:00")
            for hot_t in ("12:00", "13:00"):
                if hot_t in times:
                    times.remove(hot_t)
        return times or ["06:00", "18:00"]

    def _should_irrigate_zone(
        self,
        duration: float,
        sensor_data: Dict[str, Any],
        zone_moisture: Optional[float] = None,
    ) -> bool:
        norm = normalize_sensor_dict(sensor_data)
        water_level = norm.get("water_level")
        if water_level is not None and water_level < 15:
            return False
        sm = zone_moisture if zone_moisture is not None else norm.get("soil_moisture")
        if sm is None:
            return False
        if sm < 30:
            return True
        if sm < 45:
            return duration >= 4.0
        if sm < 60:
            return duration >= 8.0
        return False

    def _evaluate_single_zone(
        self,
        zone_id: str,
        zone_name: str,
        sensor_data: Dict[str, Any],
        plant_types: List[str],
        optimal_times: List[str],
        time_idx: int = 0,
        pump_state: Optional[str] = None,
        active_alerts: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        norm = normalize_sensor_dict(sensor_data)
        now_local = datetime.now(get_timezone())
        soil_moisture = norm.get("soil_moisture")
        water_level = norm.get("water_level")
        advisories = self.evaluate_advisories(norm, plant_types, pump_state=pump_state, active_alerts=active_alerts)
        gh_id = sensor_data.get("greenhouse_id") if isinstance(sensor_data, dict) else None
        flow_rate = float(norm.get("water_flow") if (norm.get("water_flow") or 0) > 0.5 else self.nominal_flow_l_min)

        def _summarize_status(sm_val: Optional[float]) -> str:
            severities = {a.get("severity") for a in advisories}
            if "critical" in severities or (water_level is not None and water_level < 15) or (sm_val is not None and (sm_val < 20 or sm_val > 90)):
                return "critical"
            if "warning" in severities or (sm_val is not None and (sm_val < 30 or sm_val > 80)):
                return "warning"
            if sm_val is None:
                return "unknown"
            return "normal"

        blocked_reason: Optional[str] = None
        if water_level is not None and water_level < 15:
            blocked_reason = "water_tank_critical_low"
            return {
                "greenhouse_id": gh_id,
                "zone_id": zone_id,
                "name": zone_name,
                "should_irrigate": False,
                "blocked_reason": blocked_reason,
                "duration_minutes": 0.0,
                "recommended_water_liters": 0.0,
                "status_summary": "critical",
                "irrigation_time": None,
                "irrigation_datetime": None,
                "plant_types": plant_types,
                "soil_moisture": soil_moisture,
                "advisories": advisories,
                "reason": f"Khóa an toàn: mực nước bồn ({water_level:.1f}%) dưới ngưỡng tối thiểu 15%.",
            }

        if soil_moisture is None:
            blocked_reason = "missing_sensor_data"
            return {
                "greenhouse_id": gh_id,
                "zone_id": zone_id,
                "name": zone_name,
                "should_irrigate": False,
                "blocked_reason": blocked_reason,
                "duration_minutes": 0.0,
                "recommended_water_liters": None,
                "status_summary": _summarize_status(None),
                "irrigation_time": None,
                "irrigation_datetime": None,
                "plant_types": plant_types,
                "soil_moisture": None,
                "advisories": advisories,
                "reason": f"Thiếu dữ liệu độ ẩm đất tại {zone_id}, chưa thể lập lịch tưới.",
            }

        water_needs = self._calculate_water_needs(norm, plant_types)
        duration = round(sum(water_needs.values()) / max(1, len(water_needs)), 1)
        should_irrigate = self._should_irrigate_zone(duration, norm, soil_moisture)

        if should_irrigate and duration <= 0:
            duration = 10.0 if soil_moisture < 25 else 5.0

        # Giới hạn thời lượng tối đa 50% khi bồn nước cảnh báo thấp [15, 30)
        tank_note = ""
        if should_irrigate and water_level is not None and 15 <= water_level < 30:
            duration = round(max(1.0, duration * 0.5), 1)
            tank_note = f" (Đã giảm 50% thời lượng do mực nước bồn thấp: {water_level:.1f}%)"

        irrigation_time = None
        irrigation_datetime = None
        if should_irrigate and optimal_times:
            irrigation_time = optimal_times[time_idx % len(optimal_times)]
            hour, minute = map(int, irrigation_time.split(":"))
            target_dt = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if target_dt < now_local:
                target_dt = target_dt + timedelta(days=1)
            irrigation_datetime = target_dt.isoformat()

        eff_duration = float(duration if should_irrigate else 0.0)
        reason = self._generate_reason(norm, water_needs, should_irrigate) + tank_note
        return {
            "greenhouse_id": gh_id,
            "zone_id": zone_id,
            "name": zone_name,
            "should_irrigate": should_irrigate,
            "blocked_reason": blocked_reason,
            "duration_minutes": eff_duration,
            "recommended_water_liters": round(eff_duration * flow_rate, 1),
            "status_summary": _summarize_status(soil_moisture),
            "irrigation_time": irrigation_time,
            "irrigation_datetime": irrigation_datetime,
            "plant_types": plant_types,
            "soil_moisture": soil_moisture,
            "advisories": advisories,
            "reason": reason,
        }

    def optimize_schedule(
        self,
        sensor_data: Dict[str, Any],
        plant_types: List[str],
        zones: Optional[List[Dict[str, Any]]] = None,
        pump_state: Optional[str] = None,
        active_alerts: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Tạo lịch tưới tối ưu cho 1 zone hoặc nhiều zone với đủ 10 cảm biến."""
        base_norm = normalize_sensor_dict(sensor_data)
        plants = plant_types or ["tomato"]
        optimal_times = self._determine_optimal_times(base_norm)

        if zones:
            zone_recs: List[Dict[str, Any]] = []
            all_advisories: List[Dict[str, Any]] = []
            for idx, z in enumerate(zones):
                z_dict = z.model_dump() if hasattr(z, "model_dump") else (z.dict() if hasattr(z, "dict") else dict(z))
                zid = z_dict.get("zone_id") or z_dict.get("id") or f"z{idx + 1}"
                zname = z_dict.get("name") or zid
                z_plants = z_dict.get("plant_types") or plants
                z_sensors = {**base_norm}
                for key in get_all_sensor_types():
                    if z_dict.get(key) is not None:
                        z_sensors[key] = z_dict[key]
                if isinstance(z_dict.get("sensors"), dict):
                    z_sensors.update(normalize_sensor_dict(z_dict["sensors"]))
                z_pump = z_dict.get("pump_state") or pump_state
                z_alerts = z_dict.get("active_alerts") if z_dict.get("active_alerts") is not None else [
                    a for a in (active_alerts or []) if a.get("zone_id") in (zid, None)
                ]
                rec = self._evaluate_single_zone(
                    zid, zname, z_sensors, z_plants, optimal_times, idx, pump_state=z_pump, active_alerts=z_alerts
                )
                zone_recs.append(rec)
                all_advisories.extend(rec.get("advisories") or [])

            # Deduplicate advisories across zones
            seen = set()
            merged_advs = []
            for adv in all_advisories:
                k = (adv["sensor_type"], adv["severity"], adv["message"])
                if k not in seen:
                    seen.add(k)
                    merged_advs.append(adv)

            irrigating = [z for z in zone_recs if z["should_irrigate"]]
            total_duration = round(sum(z["duration_minutes"] for z in irrigating), 1)
            blocked_reasons = [z["blocked_reason"] for z in zone_recs if z.get("blocked_reason")]
            top_blocked = blocked_reasons[0] if not irrigating and blocked_reasons else None
            first_active = irrigating[0] if irrigating else zone_recs[0]
            avg_sm_vals = [z["soil_moisture"] for z in zone_recs if z.get("soil_moisture") is not None]
            avg_sm = round(sum(avg_sm_vals) / len(avg_sm_vals), 2) if avg_sm_vals else base_norm.get("soil_moisture")

            if irrigating:
                reason = f"Đề xuất tưới {len(irrigating)}/{len(zone_recs)} zone (tổng {total_duration} phút)."
            elif top_blocked == "water_tank_critical_low":
                reason = first_active["reason"]
            elif top_blocked == "missing_sensor_data":
                reason = "Chưa có đủ dữ liệu độ ẩm đất từ các zone để lập lịch tưới."
            else:
                reason = f"Độ ẩm đất các zone hiện ổn định ({avg_sm}%), chưa cần tưới."

            return {
                "should_irrigate": bool(irrigating),
                "blocked_reason": top_blocked,
                "zones": zone_recs,
                "duration_minutes": total_duration,
                "irrigation_time": first_active.get("irrigation_time"),
                "irrigation_datetime": first_active.get("irrigation_datetime"),
                "soil_moisture": avg_sm,
                "water_level": base_norm.get("water_level"),
                "advisories": merged_advs,
                "reason": reason,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }

        # Single zone / general
        single_zid = base_norm.get("zone_id") or "z1"
        single = self._evaluate_single_zone(
            single_zid, single_zid, base_norm, plants, optimal_times, 0, pump_state=pump_state, active_alerts=active_alerts
        )
        return {
            "should_irrigate": single["should_irrigate"],
            "blocked_reason": single.get("blocked_reason"),
            "zones": [single],
            "duration_minutes": single["duration_minutes"],
            "irrigation_time": single["irrigation_time"],
            "irrigation_datetime": single["irrigation_datetime"],
            "soil_moisture": single["soil_moisture"],
            "water_level": base_norm.get("water_level"),
            "advisories": single["advisories"],
            "reason": single["reason"],
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    def calculate_water_savings(
        self,
        current_schedule: Dict[str, Any],
        optimized_schedule: Dict[str, Any],
        flow_rate_l_min: Optional[float] = None,
    ) -> Dict[str, float]:
        """Tính lượng nước tiết kiệm dùng lưu lượng thực hoặc lưu lượng danh định (8.0 L/phút)."""
        rate = float(flow_rate_l_min) if (flow_rate_l_min and flow_rate_l_min > 0.5) else self.nominal_flow_l_min

        current_duration = 0.0
        cur_items = current_schedule.get("zones") or [current_schedule]
        for item in cur_items:
            if item.get("should_irrigate", False):
                current_duration += float(item.get("duration_minutes") or 0.0)

        optimized_duration = 0.0
        opt_items = optimized_schedule.get("zones") or [optimized_schedule]
        for item in opt_items:
            if item.get("should_irrigate", False):
                optimized_duration += float(item.get("duration_minutes") or 0.0)

        current_water = current_duration * rate
        optimized_water = optimized_duration * rate
        saved_water = max(0.0, current_water - optimized_water)
        saved_pct = (saved_water / current_water * 100.0) if current_water > 0 else 0.0

        return {
            "saved_water_liters": round(saved_water, 1),
            "saved_percentage": round(saved_pct, 1),
            "current_water_usage": round(current_water, 1),
            "optimized_water_usage": round(optimized_water, 1),
        }

    @staticmethod
    def _generate_reason(sensor_data: Dict[str, Any], water_needs: Dict[str, float], should_irrigate: bool) -> str:
        sm = sensor_data.get("soil_moisture")
        temp = sensor_data.get("temperature")
        hum = sensor_data.get("humidity")
        if sm is not None and sm < 30:
            return f"Độ ẩm đất thấp ({sm:.1f}% < 30%), cần tưới bổ sung để tránh khô hạn."
        if should_irrigate and temp is not None and hum is not None and temp > 30 and hum < 50:
            return f"Thời tiết nóng ({temp:.1f}°C) và khô ({hum:.1f}%), cần tưới bổ sung."
        if should_irrigate and water_needs:
            return f"Độ ẩm đất ({sm:.1f}%) thấp hơn ngưỡng tối ưu của cây trồng."
        return f"Độ ẩm đất ({sm:.1f}%) đang ở mức phù hợp, chưa cần tưới."
