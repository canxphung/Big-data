import logging
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
from config.config import CONFIDENCE_THRESHOLD
from src.core.catalog import normalize_sensor_dict
from src.external_api.openai_client import OpenAIClient
from src.models.chatbot_model import ChatbotModel
from src.models.irrigation_model import IrrigationModel

DEFAULT_API_CONFIDENCE = 0.9
HYBRID_DISAGREEMENT_CONFIDENCE = 0.8
DEFAULT_PUMP_DURATION_MINUTES = 10
FALLBACK_SOIL_MOISTURE_THRESHOLD = 30.0
EMERGENCY_FALLBACK_CONFIDENCE = 0.5

logger = logging.getLogger("decision_engine")


class DecisionEngine:
    """Decision engine coordinating local 10-sensor ML models, optional Gemini LLM, and ResourceOptimizer."""

    def __init__(self, confidence_threshold: Optional[float] = None):
        self.confidence_threshold: float = (
            confidence_threshold if confidence_threshold is not None else CONFIDENCE_THRESHOLD
        )
        self.irrigation_model: Optional[IrrigationModel] = None
        self.chatbot_model: Optional[ChatbotModel] = None
        self.openai_client: Optional[OpenAIClient] = None
        self.resource_optimizer: Optional[Any] = None
        self.api_call_count: int = 0
        self.api_last_called: Optional[datetime] = None

    def initialize_components(
        self,
        use_local_models: bool = True,
        use_api: bool = True,
        resource_optimizer_instance: Optional[Any] = None,
    ):
        self.resource_optimizer = resource_optimizer_instance
        if use_local_models:
            try:
                self.irrigation_model = IrrigationModel()
                self.irrigation_model.load_model()
            except Exception as exc:
                logger.error(f"Error initializing irrigation model: {exc}")
                self.irrigation_model = None

            try:
                self.chatbot_model = ChatbotModel()
                self.chatbot_model.load_model()
            except Exception as exc:
                logger.error(f"Error initializing chatbot model: {exc}")
                self.chatbot_model = None

        if use_api:
            try:
                client = OpenAIClient(use_cache=True)
                self.openai_client = client if client.enabled else None
            except Exception as exc:
                logger.warning(f"Error initializing OpenAI/Gemini client: {exc}")
                self.openai_client = None

    def get_irrigation_decision(self, sensor_data: Dict[str, Any]) -> Dict[str, Any]:
        start_time = time.time()
        norm = normalize_sensor_dict(sensor_data)
        water_level = norm.get("water_level")
        soil_moisture = norm.get("soil_moisture")

        # Hard safety lock on greenhouse tank water_level < 15%
        if water_level is not None and water_level < 15.0:
            return {
                "should_irrigate": False,
                "blocked_reason": "water_tank_critical_low",
                "confidence": 0.99,
                "duration_minutes": 0.0,
                "reason": f"Khóa an toàn: mực nước bồn ({water_level:.1f}%) dưới 15%.",
                "used_resource_optimizer": bool(self.resource_optimizer),
                "source": "safety_lock",
                "execution_time_seconds": round(time.time() - start_time, 4),
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "used_api": False,
            }

        local_prediction: Optional[Dict[str, Any]] = None
        api_prediction: Optional[Dict[str, Any]] = None
        source = "fallback_rule"

        if self.irrigation_model is not None:
            try:
                local_prediction = self.irrigation_model.predict(norm)
                if local_prediction["confidence"] >= self.confidence_threshold:
                    source = "local_model"
                else:
                    source = "local_model_low_confidence"
            except Exception as exc:
                logger.error(f"Local irrigation model predict failed: {exc}")
                local_prediction = None
                source = "local_model_error"

        use_api = (
            self.openai_client is not None
            and getattr(self.openai_client, "enabled", False)
            and (local_prediction is None or local_prediction["confidence"] < self.confidence_threshold)
        )

        if use_api:
            try:
                api_prediction = self.openai_client.recommend_irrigation(norm)
                self.api_call_count += 1
                self.api_last_called = datetime.now(timezone.utc)
            except Exception as exc:
                logger.warning(f"Gemini irrigation recommendation failed: {exc}")
                api_prediction = None

        if api_prediction is not None:
            should = bool(api_prediction.get("should_irrigate", False))
            duration = float(api_prediction.get("duration_minutes", DEFAULT_PUMP_DURATION_MINUTES if should else 0))
            reason = api_prediction.get("reason", "Phân tích từ Gemini AI")
            if local_prediction is not None:
                source = "hybrid_local_api"
                conf = (
                    max(local_prediction["confidence"], DEFAULT_API_CONFIDENCE)
                    if local_prediction["should_irrigate"] == should
                    else HYBRID_DISAGREEMENT_CONFIDENCE
                )
            else:
                source = "gemini_api"
                conf = DEFAULT_API_CONFIDENCE
            final_decision = {
                "should_irrigate": should,
                "confidence": conf,
                "duration_minutes": duration,
                "reason": reason,
            }
        elif local_prediction is not None:
            should = bool(local_prediction["should_irrigate"])
            final_decision = {
                "should_irrigate": should,
                "confidence": float(local_prediction["confidence"]),
                "duration_minutes": float(DEFAULT_PUMP_DURATION_MINUTES if should else 0),
                "reason": (
                    f"Mô hình cục bộ đề xuất tưới (độ ẩm đất {soil_moisture}%)"
                    if should
                    else f"Mô hình cục bộ đánh giá chưa cần tưới (độ ẩm đất {soil_moisture}%)"
                ),
            }
        else:
            should = soil_moisture is not None and soil_moisture < FALLBACK_SOIL_MOISTURE_THRESHOLD
            final_decision = {
                "should_irrigate": should,
                "confidence": EMERGENCY_FALLBACK_CONFIDENCE,
                "duration_minutes": float(DEFAULT_PUMP_DURATION_MINUTES if should else 0),
                "reason": "Quy tắc dự phòng theo ngưỡng độ ẩm đất (< 30%).",
            }

        final_decision["used_resource_optimizer"] = False
        if self.resource_optimizer is not None:
            try:
                opt = self.resource_optimizer.optimize_schedule(norm, ["default"])
                if opt:
                    final_decision["should_irrigate"] = bool(opt.get("should_irrigate", final_decision["should_irrigate"]))
                    final_decision["duration_minutes"] = float(opt.get("duration_minutes", final_decision["duration_minutes"]))
                    if opt.get("blocked_reason"):
                        final_decision["blocked_reason"] = opt["blocked_reason"]
                    if opt.get("reason"):
                        final_decision["reason"] = opt["reason"]
                    final_decision["used_resource_optimizer"] = True
                    source = f"{source}_optimized"
            except Exception as exc:
                logger.warning(f"ResourceOptimizer adjustment failed: {exc}")

        final_decision.update({
            "source": source,
            "execution_time_seconds": round(time.time() - start_time, 4),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "used_api": api_prediction is not None,
        })
        return final_decision

    def process_user_message(self, message_text: str) -> Dict[str, Any]:
        start_time = time.time()
        local_result: Optional[Dict[str, Any]] = None
        api_result: Optional[Dict[str, Any]] = None
        intent = "unknown"
        entities: Dict[str, Any] = {}
        source = "fallback"

        if self.chatbot_model is not None:
            try:
                local_result = self.chatbot_model.predict(message_text)
                intent = local_result["intent"]
                entities = dict(local_result.get("entities") or {})
                source = "local_model"
            except Exception as exc:
                logger.error(f"ChatbotModel predict failed: {exc}")
                local_result = None

        use_api = (
            self.openai_client is not None
            and getattr(self.openai_client, "enabled", False)
            and (local_result is None or intent == "unknown" or local_result.get("confidence", 0) < self.confidence_threshold)
        )
        if use_api:
            try:
                api_result = self.openai_client.analyze_user_input(message_text)
                self.api_call_count += 1
                self.api_last_called = datetime.now(timezone.utc)
                api_intent = api_result.get("intent", "unknown")
                if api_intent and api_intent != "unknown":
                    intent = api_intent
                entities = {**entities, **(api_result.get("entities") or {})}
                source = "hybrid_local_api" if local_result else "gemini_api"
            except Exception as exc:
                logger.warning(f"Gemini analyze_user_input failed: {exc}")
                api_result = None

        action = self._get_action_from_intent(intent, entities)
        return {
            "intent": intent,
            "entities": entities,
            "response": None,
            "action": action,
            "source": source,
            "execution_time_seconds": round(time.time() - start_time, 4),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "used_api": api_result is not None,
        }

    @staticmethod
    def _get_action_from_intent(intent: str, entities: Dict[str, Any]) -> Dict[str, Any]:
        action: Dict[str, Any] = {"type": "none", "parameters": {}}
        sensor_intent_map = {
            "query_soil_moisture": "soil_moisture",
            "query_temperature": "temperature",
            "query_humidity": "humidity",
            "query_light": "light",
            "query_co2": "co2",
            "query_soil_temperature": "soil_temperature",
            "query_soil_ph": "soil_ph",
            "query_soil_ec": "soil_ec",
            "query_water_level": "water_level",
            "query_water_flow": "water_flow",
        }
        if intent == "turn_on_pump":
            action["type"] = "activate_pump"
            action["parameters"]["duration_minutes"] = entities.get("duration_minutes", DEFAULT_PUMP_DURATION_MINUTES)
        elif intent == "turn_off_pump":
            action["type"] = "deactivate_pump"
        elif intent in sensor_intent_map:
            action["type"] = "get_sensor_data"
            action["parameters"]["sensor_type"] = sensor_intent_map[intent]
        elif intent == "get_status":
            action["type"] = "get_system_status"
        elif intent == "compare_zones":
            action["type"] = "compare_zones"
        elif intent == "query_alerts":
            action["type"] = "query_alerts"
        elif intent == "recommend_irrigation":
            action["type"] = "recommend_irrigation"
        elif intent == "schedule_irrigation":
            action["type"] = "schedule_irrigation"
            if "time" in entities:
                action["parameters"]["time"] = entities["time"]
            if "duration_minutes" in entities:
                action["parameters"]["duration_minutes"] = entities["duration_minutes"]
        return action
