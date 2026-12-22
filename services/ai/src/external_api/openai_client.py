"""Gemini LLM client (tự động tắt khi GOOGLE_API_KEY trống, không lỗi/retry vô ích)."""
from __future__ import annotations

import json
import logging
import os
import re
import sys
from typing import Any, Dict, List, Optional

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
from config.config import GOOGLE_API_KEY
from src.core.cache_manager import APICacheManager
from src.core.catalog import get_all_sensor_types, get_sensors_by_type, normalize_sensor_dict
from src.external_api.prompts import PromptTemplates

logger = logging.getLogger(__name__)

try:
    import google.generativeai as genai
    from google.generativeai.types import HarmBlockThreshold, HarmCategory
except ImportError:  # pragma: no cover
    genai = None
    HarmBlockThreshold = None
    HarmCategory = None


class OpenAIClient:
    """Client Gemini giữ tên OpenAIClient để tương thích ngược. Chỉ kích hoạt khi GOOGLE_API_KEY khác rỗng."""

    def __init__(self, use_cache: bool = True, api_key: Optional[str] = None):
        resolved_key = (api_key if api_key is not None else (os.getenv("GOOGLE_API_KEY") or GOOGLE_API_KEY or "")).strip()
        self.api_key = resolved_key
        self.use_cache = use_cache
        self.cache = APICacheManager() if use_cache else None
        self.model = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
        self.enabled = bool(resolved_key and genai is not None)
        self.gemini_model = None

        if self.enabled:
            try:
                genai.configure(api_key=self.api_key)
                self.gemini_model = genai.GenerativeModel(
                    self.model,
                    safety_settings={
                        HarmCategory.HARM_CATEGORY_HARASSMENT: HarmBlockThreshold.BLOCK_NONE,
                        HarmCategory.HARM_CATEGORY_HATE_SPEECH: HarmBlockThreshold.BLOCK_NONE,
                        HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT: HarmBlockThreshold.BLOCK_NONE,
                        HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT: HarmBlockThreshold.BLOCK_NONE,
                    },
                )
            except Exception as exc:
                logger.warning(f"Could not initialize Gemini model, disabling LLM: {exc}")
                self.enabled = False
                self.gemini_model = None
        else:
            logger.info("GOOGLE_API_KEY is not configured; Gemini LLM features are disabled.")

    def chat_completion(self, messages, temperature: float = 0.7, max_tokens: Optional[int] = None, use_cache=None):
        if not self.enabled or self.gemini_model is None:
            raise RuntimeError("Gemini LLM is disabled (missing GOOGLE_API_KEY)")

        should_use_cache = self.use_cache if use_cache is None else use_cache
        cache_key = None
        if should_use_cache and self.cache is not None:
            cache_key = self._generate_cache_key(messages, temperature, max_tokens)
            cached = self.cache.get(cache_key)
            if cached:
                return cached

        prompt = self._convert_messages_to_prompt(messages)
        generation_config = genai.types.GenerationConfig(
            temperature=temperature,
            max_output_tokens=max_tokens,
        )
        response = self.gemini_model.generate_content(prompt, generation_config=generation_config)
        text = (getattr(response, "text", None) or "").strip()
        formatted = {
            "choices": [{"message": {"content": text}}],
            "model": self.model,
            "usage": {"total_tokens": len(prompt.split()) + len(text.split())},
        }
        if should_use_cache and self.cache is not None and cache_key:
            self.cache.set(cache_key, formatted)
        return formatted

    @staticmethod
    def _convert_messages_to_prompt(messages: List[Dict[str, Any]]) -> str:
        prompt_parts = []
        for message in messages:
            role = message.get("role", "user")
            content = message.get("content", "")
            if role == "system":
                prompt_parts.insert(0, f"Hướng dẫn hệ thống: {content}\n")
            elif role == "user":
                prompt_parts.append(f"Người dùng: {content}")
            elif role == "assistant":
                prompt_parts.append(f"Trợ lý: {content}")
        prompt = "\n\n".join(prompt_parts)
        if messages and messages[-1].get("role") == "user":
            prompt += "\n\nTrợ lý:"
        return prompt

    def analyze_user_input(self, text: str, intent_filter: Optional[List[str]] = None) -> Dict[str, Any]:
        if not self.enabled:
            return {"intent": "unknown", "entities": {}, "disabled": True}

        allowed = ", ".join(intent_filter) if intent_filter else (
            "get_status, compare_zones, query_alerts, recommend_irrigation, "
            "turn_on_pump, turn_off_pump, schedule_irrigation, "
            "query_soil_moisture, query_temperature, query_humidity, query_light, "
            "query_co2, query_soil_temperature, query_soil_ph, query_soil_ec, "
            "query_water_level, query_water_flow"
        )
        system_prompt = (
            "Bạn là hệ thống phân loại ý định cho nhà kính thông minh 12 zone (gh01..gh03, z1..z4) và 10 cảm biến. "
            f"Phân loại câu hỏi thành một trong các intent: {allowed}. "
            "Trích xuất thực thể: greenhouse_id (gh01..gh03), zone_id (z1..z4), duration_minutes, sensor_type. "
            "CHỈ trả về JSON hợp lệ với 'intent' và 'entities'."
        )
        response = self.chat_completion(
            [{"role": "system", "content": system_prompt}, {"role": "user", "content": text}],
            temperature=0.2,
        )
        content = response["choices"][0]["message"]["content"].strip()
        content = re.sub(r"^```json\s*|\s*```$", "", content)
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            match = re.search(r'intent["\']?\s*:\s*["\']?([^"\'}\s,]+)', content)
            return {"intent": match.group(1) if match else "unknown", "entities": {}, "raw_response": content}

    def recommend_irrigation(self, sensor_data: Dict[str, Any]) -> Dict[str, Any]:
        norm = normalize_sensor_dict(sensor_data)
        soil_moisture = norm.get("soil_moisture")
        water_level = norm.get("water_level")
        if not self.enabled:
            if water_level is not None and water_level < 15:
                return {
                    "should_irrigate": False,
                    "duration_minutes": 0,
                    "reason": f"Khóa an toàn: mực nước bồn ({water_level}%) dưới 15%.",
                }
            should = soil_moisture is not None and soil_moisture < 30
            return {
                "should_irrigate": should,
                "duration_minutes": 10 if should else 0,
                "reason": "Đánh giá theo ngưỡng độ ẩm đất chuẩn.",
            }

        user_prompt = PromptTemplates.format_irrigation_recommendation(norm)
        response = self.chat_completion(
            [
                {"role": "system", "content": PromptTemplates.IRRIGATION_RECOMMENDATION},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.3,
        )
        content = response["choices"][0]["message"]["content"].strip()
        content = re.sub(r"^```json\s*|\s*```$", "", content)
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            should = soil_moisture is not None and soil_moisture < 30
            return {
                "should_irrigate": should,
                "duration_minutes": 10 if should else 0,
                "reason": "Đánh giá theo dữ liệu cảm biến hiện tại.",
                "error": "Failed to parse API response",
            }

    def generate_response(
        self,
        intent: str,
        entities: Dict[str, Any],
        sensor_data: Optional[Dict[str, Any]] = None,
        context: Optional[str] = None,
    ) -> Optional[str]:
        if not self.enabled:
            return None

        sensors_meta = get_sensors_by_type()
        norm = normalize_sensor_dict(sensor_data)
        sensor_lines = []
        for stype in get_all_sensor_types():
            val = norm.get(stype)
            meta = sensors_meta.get(stype, {})
            label = meta.get("label", stype)
            unit = meta.get("unit", "")
            sensor_lines.append(f"- {label} ({stype}): {val if val is not None else 'N/A'} {unit}".strip())

        user_prompt = f"Ý định: {intent}\n"
        if entities:
            user_prompt += f"Thực thể: {json.dumps(entities, ensure_ascii=False)}\n"
        user_prompt += "Dữ liệu 10 cảm biến:\n" + "\n".join(sensor_lines) + "\n"
        if context:
            user_prompt += f"Ngữ cảnh bổ sung (bơm, cảnh báo, so sánh zone):\n{context}\n"

        response = self.chat_completion(
            [
                {"role": "system", "content": PromptTemplates.RESPONSE_GENERATION},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.6,
        )
        return response["choices"][0]["message"]["content"].strip()

    @staticmethod
    def _generate_cache_key(messages, temperature, max_tokens) -> str:
        payload = f"{json.dumps(messages, sort_keys=True)}_{temperature}_{max_tokens}"
        return str(hash(payload))
