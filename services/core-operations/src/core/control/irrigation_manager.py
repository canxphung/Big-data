"""
Quản lý tổng hợp hệ thống tưới.
"""
import logging
import json
import os
import threading
import time
from typing import Dict, Any, List, Optional
from datetime import datetime, timedelta, timezone

# Tránh circular import ở đây
# from src.infrastructure import ServiceFactory
from src.adapters.cloud.actuators.water_pump import WaterPumpController
from src.core.control.scheduling import IrrigationScheduler
from src.core.control.irrigation import IrrigationDecisionMaker

logger = logging.getLogger(__name__)

class IrrigationManager:
    """
    Quản lý tổng hợp hệ thống tưới.
    """
    
    _instance = None
    
    def __new__(cls):
        """Singleton pattern."""
        if cls._instance is None:
            cls._instance = super(IrrigationManager, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance
    
    def __init__(self):
        """Khởi tạo IrrigationManager."""
        if self._initialized:
            return
            
        logger.info("Initializing IrrigationManager")
        
        # Khởi tạo các services (lazy import để tránh circular import)
        from src.infrastructure import get_service_factory
        factory = get_service_factory()
        self.config = factory.get_config_loader()
        
        # Khởi tạo các thành phần
        self.pump_controller = WaterPumpController()
        self.scheduler = IrrigationScheduler()
        self.decision_maker = IrrigationDecisionMaker()
        
        # Biến theo dõi trạng thái
        self.background_thread = None
        self.is_running = False
        
        # Lấy interval từ cấu hình mới
        self.check_interval = self.config.get_interval('auto_decision', 900)
        logger.info(f"IrrigationManager initialized with check interval: {self.check_interval}s")
        
        # Đồng bộ trạng thái
        self._initialized = True
        logger.info("IrrigationManager initialized")
    
    def start_system(self) -> Dict[str, Any]:
        """
        Khởi động toàn bộ hệ thống tưới.
        
        Returns:
            Dict chứa kết quả
        """
        result = {
            "success": True,
            "components": {}
        }
        
        # Khởi động scheduler
        try:
            scheduler_result = self.scheduler.start_background_checking()
            result["components"]["scheduler"] = {
                "success": scheduler_result,
                "message": "Irrigation scheduler started" if scheduler_result else "Failed to start irrigation scheduler"
            }
        except Exception as e:
            logger.error(f"Error starting scheduler: {str(e)}")
            result["components"]["scheduler"] = {
                "success": False,
                "message": f"Error: {str(e)}"
            }
            result["success"] = False
            
        # Khởi động auto decision maker
        try:
            self.start_background_decisions()
            result["components"]["auto_decision"] = {
                "success": True,
                "message": "Auto decision maker started"
            }
        except Exception as e:
            logger.error(f"Error starting auto decision maker: {str(e)}")
            result["components"]["auto_decision"] = {
                "success": False,
                "message": f"Error: {str(e)}"
            }
            result["success"] = False
            
        return result
    
    def stop_system(self) -> Dict[str, Any]:
        """
        Dừng toàn bộ hệ thống tưới.
        
        Returns:
            Dict chứa kết quả
        """
        result = {
            "success": True,
            "components": {}
        }
        
        # Dừng scheduler
        try:
            scheduler_result = self.scheduler.stop_background_checking()
            result["components"]["scheduler"] = {
                "success": scheduler_result,
                "message": "Irrigation scheduler stopped" if scheduler_result else "Failed to stop irrigation scheduler"
            }
        except Exception as e:
            logger.error(f"Error stopping scheduler: {str(e)}")
            result["components"]["scheduler"] = {
                "success": False,
                "message": f"Error: {str(e)}"
            }
            result["success"] = False
            
        # Dừng auto decision maker
        try:
            self.stop_background_decisions()
            result["components"]["auto_decision"] = {
                "success": True,
                "message": "Auto decision maker stopped"
            }
        except Exception as e:
            logger.error(f"Error stopping auto decision maker: {str(e)}")
            result["components"]["auto_decision"] = {
                "success": False,
                "message": f"Error: {str(e)}"
            }
            result["success"] = False
            
        # Đảm bảo máy bơm đã tắt
        try:
            pump_status = self.pump_controller.get_status()
            if pump_status["is_on"]:
                stop_result = self.pump_controller.turn_off(source="system", details={"reason": "system_shutdown"})
                result["components"]["pump"] = {
                    "success": stop_result["success"],
                    "message": "Water pump stopped" if stop_result["success"] else "Failed to stop water pump"
                }
            else:
                result["components"]["pump"] = {
                    "success": True,
                    "message": "Water pump already OFF"
                }
        except Exception as e:
            logger.error(f"Error stopping pump: {str(e)}")
            result["components"]["pump"] = {
                "success": False,
                "message": f"Error: {str(e)}"
            }
            result["success"] = False
            
        return result
    
    def get_system_status(self) -> Dict[str, Any]:
        """
        Lấy trạng thái tổng hợp của hệ thống tưới.
        
        Returns:
            Dict chứa trạng thái hệ thống
        """
        status = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "pump": self.pump_controller.get_status(),
            "scheduler": {
                "active": self.scheduler.is_running,
                "schedules_count": len(self.scheduler.get_schedules()),
                "schedules": self.scheduler.get_schedules()
            },
            "auto_irrigation": {
                "enabled": self.decision_maker.is_auto_irrigation_enabled(),
                "active": self.is_running,
                # Tưới tự động và /control/pump chỉ điều khiển zone chính
                "zone": self.primary_zone(),
                "config": self.decision_maker.get_configuration(),
                "last_decision": self.decision_maker.get_last_decision()
            }
        }
        
        return status

    def primary_zone(self) -> Dict[str, str]:
        """Zone mà bộ điều khiển bơm cũ (tưới tự động, /control/pump) điều khiển."""
        actuator = getattr(self.pump_controller, "actuator", None)
        greenhouse_id = getattr(actuator, "greenhouse_id", None)
        zone_id = getattr(actuator, "zone_id", None)
        return {
            "greenhouse_id": greenhouse_id if isinstance(greenhouse_id, str) else os.getenv("PRIMARY_GREENHOUSE_ID", "gh01"),
            "zone_id": zone_id if isinstance(zone_id, str) else os.getenv("PRIMARY_ZONE_ID", "z1"),
        }
    
    def manually_control_pump(self, action: str, duration: int = 300) -> Dict[str, Any]:
        """
        Điều khiển thủ công máy bơm nước.
        
        Args:
            action: 'on' hoặc 'off'
            duration: Thời gian tưới nếu bật (giây)
            
        Returns:
            Dict chứa kết quả điều khiển
        """
        if action.lower() == "on":
            return self.pump_controller.turn_on(duration=duration, source="manual")
        elif action.lower() == "off":
            return self.pump_controller.turn_off(source="manual")
        else:
            return {
                "success": False,
                "message": f"Invalid action: {action}. Valid actions: 'on' or 'off'"
            }
    
    def start_background_decisions(self) -> bool:
        """
        Bắt đầu kiểm tra và đưa ra quyết định tưới tự động ngầm.
        
        Returns:
            bool: Thành công hay thất bại
        """
        if self.is_running:
            logger.warning("Background decision making is already running")
            return False
            
        self.is_running = True
        
        def decision_worker():
            logger.info(f"Starting background decision making every {self.check_interval} seconds")
            while self.is_running:
                try:
                    # Kiểm tra xem có thể đưa ra quyết định không
                    if self.decision_maker.is_auto_irrigation_enabled():
                        check_result = self.decision_maker.can_make_decision()
                        
                        if check_result["can_decide"]:
                            # Đưa ra quyết định
                            result = self.decision_maker.make_decision()
                            
                            if result["success"] and result["decision"]["needs_water"]:
                                logger.info(f"Auto irrigation triggered: {result['decision']['reason']}")
                        else:
                            logger.debug(f"Cannot make decision: {check_result['reason']}")
                except Exception as e:
                    logger.error(f"Error in background decision making: {str(e)}")
                    
                # Sleep for the specified interval
                for _ in range(self.check_interval):
                    if not self.is_running:
                        break
                    time.sleep(1)
        
        self.background_thread = threading.Thread(target=decision_worker)
        self.background_thread.daemon = True
        self.background_thread.start()
        
        return True
    
    def stop_background_decisions(self) -> bool:
        """
        Dừng kiểm tra và đưa ra quyết định tưới tự động ngầm.
        
        Returns:
            bool: Thành công hay thất bại
        """
        if not self.is_running:
            logger.warning("Background decision making is not running")
            return False
            
        self.is_running = False
        
        if self.background_thread:
            self.background_thread.join(timeout=5.0)
            
        logger.info("Background decision making stopped")
        return True
    
    def trigger_manual_decision(self) -> Dict[str, Any]:
        """
        Kích hoạt quyết định tưới thủ công.
        
        Returns:
            Dict chứa kết quả quyết định
        """
        return self.decision_maker.make_decision()
    
    def get_irrigation_history(self) -> Dict[str, Any]:
        """
        Lấy lịch sử tưới tổng hợp.
        
        Returns:
            Dict chứa lịch sử tưới
        """
        pump_history = self.pump_controller.get_irrigation_history(limit=20)
        decision_history = self.decision_maker.get_decision_history(limit=20)
        
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "irrigation_events": pump_history,
            "auto_decisions": decision_history,
            "statistics": self.pump_controller.calculate_statistics()
        }
    def process_ai_recommendation(self, recommendation_data: Any) -> Dict[str, Any]:
        """
        Xử lý khuyến nghị tưới từ AI Service (hỗ trợ cả dict và Pydantic model, đa zone Big Data).
        """
        from src.adapters.bigdata.pump_commands import PumpCommandConflict, PumpCommandError
        from src.core.ports import DependencyUnavailable
        from src.infrastructure import get_service_factory

        if hasattr(recommendation_data, "model_dump"):
            payload = recommendation_data.model_dump()
        elif hasattr(recommendation_data, "dict"):
            payload = recommendation_data.dict()
        else:
            payload = dict(recommendation_data or {})

        logger.info(f"Received AI recommendation: {payload}")

        source = payload.get("source", "unknown")
        priority = str(payload.get("priority", "normal")).lower()
        raw_rec = payload.get("recommendation", {})
        if hasattr(raw_rec, "model_dump"):
            recommendation = raw_rec.model_dump()
        elif hasattr(raw_rec, "dict"):
            recommendation = raw_rec.dict()
        else:
            recommendation = dict(raw_rec or {})

        config = self.config.get('control.ai_recommendation', {}) or {}
        apply_recommendations = bool(config.get('enabled', False))
        allowed_sources = config.get('allowed_sources') or ['ai_service', 'all']

        if source not in allowed_sources and 'all' not in allowed_sources:
            return {
                "success": False,
                "message": f"Source '{source}' is not allowed",
                "accepted": False
            }

        should_irrigate = bool(recommendation.get("should_irrigate", False))
        duration_minutes = float(recommendation.get("duration_minutes") or 0)
        top_gh = recommendation.get("greenhouse_id") or payload.get("greenhouse_id")
        top_zone = recommendation.get("zone_id") or payload.get("zone_id")
        zones = recommendation.get("zones")

        zone_targets = []
        if isinstance(zones, list) and zones:
            for z in zones:
                z_dict = z.model_dump() if hasattr(z, "model_dump") else (z.dict() if hasattr(z, "dict") else dict(z))
                z_should = bool(z_dict.get("should_irrigate", should_irrigate))
                z_dur = float(z_dict.get("duration_minutes") if z_dict.get("duration_minutes") is not None else duration_minutes)
                z_gh = z_dict.get("greenhouse_id") or top_gh
                z_id = z_dict.get("zone_id") or z_dict.get("id")
                if z_should and z_dur > 0 and z_gh and z_id:
                    zone_targets.append((z_gh, z_id, z_dur))
        elif should_irrigate and duration_minutes > 0 and top_gh and top_zone and top_zone != "all":
            zone_targets.append((top_gh, top_zone, duration_minutes))

        if (should_irrigate and duration_minutes > 0) or zone_targets:
            if priority == "high" or apply_recommendations:
                if zone_targets:
                    try:
                        pump_service = get_service_factory().create_pump_command_service()
                    except DependencyUnavailable as exc:
                        return {
                            "success": False,
                            "accepted": True,
                            "action_taken": "failed",
                            "message": str(exc),
                            "command_ids": [],
                            "zone_results": [
                                {"greenhouse_id": gh, "zone_id": zn, "success": False, "error": str(exc)}
                                for gh, zn, _ in zone_targets
                            ],
                        }

                    command_ids = []
                    zone_results = []
                    for gh, zn, dur_min in zone_targets:
                        duration_s = max(1, min(3600, int(round(dur_min * 60))))
                        try:
                            cmd_res = pump_service.send(
                                gh, zn, "on", duration_s, actor="auto", audit_source="auto"
                            )
                            cmd_id = cmd_res.get("command_id")
                            if cmd_id:
                                command_ids.append(cmd_id)
                            zone_results.append({
                                "greenhouse_id": gh,
                                "zone_id": zn,
                                "success": True,
                                "command_id": cmd_id,
                                "status": cmd_res.get("status", "pending"),
                            })
                        except (PumpCommandConflict, PumpCommandError, DependencyUnavailable) as exc:
                            zone_results.append({
                                "greenhouse_id": gh,
                                "zone_id": zn,
                                "success": False,
                                "error": str(exc),
                            })

                    any_ok = any(r["success"] for r in zone_results)
                    action_label = "immediate_irrigation" if priority == "high" else "auto_irrigation"
                    msg = (
                        f"Dispatched {len(command_ids)}/{len(zone_results)} pump command(s)"
                        if any_ok
                        else f"Could not dispatch pump command(s): {zone_results[0].get('error', 'unknown')}"
                    )
                    return {
                        "success": any_ok,
                        "message": msg,
                        "accepted": True,
                        "action_taken": action_label,
                        "command_ids": command_ids,
                        "zone_results": zone_results,
                    }

                result = self.manually_control_pump("on", max(1, int(round(duration_minutes * 60))))
                return {
                    "success": result.get("success", False),
                    "message": f"Applied high priority AI recommendation: {result.get('message', '')}",
                    "accepted": True,
                    "action_taken": "immediate_irrigation"
                }

            self._queue_recommendation(recommendation, greenhouse_id=top_gh, zone_id=top_zone, zone_targets=zone_targets)
            return {
                "success": True,
                "message": "Recommendation queued for next decision cycle",
                "accepted": True,
                "action_taken": "queued"
            }

        return {
            "success": True,
            "message": "Recommendation received but no irrigation action needed",
            "accepted": True,
            "action_taken": "none"
        }

    def _queue_recommendation(self, recommendation, greenhouse_id=None, zone_id=None, zone_targets=None):
        """Lưu khuyến nghị vào hàng đợi Redis theo (gh, zone) và key mặc định."""
        from src.infrastructure import get_service_factory

        redis_client = getattr(self, "redis_client", None) or get_service_factory().create_redis_client()
        prefix = getattr(self, "redis_key_prefix", None) or self.config.get("redis.key_prefixes.ai_recommendation", "ai:")
        default_key = f"{prefix}ai_recommendation"
        redis_client.set(default_key, recommendation)

        targets = set()
        if greenhouse_id and zone_id and zone_id != "all":
            targets.add((greenhouse_id, zone_id))
        for gh, zn, _ in (zone_targets or []):
            targets.add((gh, zn))
        for gh, zn in targets:
            redis_client.set(f"{prefix}ai_recommendation:{gh}:{zn}", recommendation)