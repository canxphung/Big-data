import json
import os
import re
import sys
from typing import Any, Dict, List
import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics import accuracy_score, precision_recall_fscore_support
from sklearn.naive_bayes import MultinomialNB
from sklearn.pipeline import Pipeline

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
from src.models.base_model import BaseModel

INTENT_DATASET: List[Dict[str, Any]] = [
    {
        "intent": "compare_zones",
        "patterns": [
            r"so sánh",
            r"các zone",
            r"4 zone",
            r"tất cả zone",
            r"zone nào khô",
            r"zone nào nóng",
        ],
        "examples": [
            "So sánh 4 zone trong nhà kính 1",
            "So sánh các zone hiện tại",
            "Zone nào đang khô nhất?",
            "Tổng hợp 4 zone của gh01",
        ],
    },
    {
        "intent": "query_alerts",
        "patterns": [
            r"cảnh báo",
            r"báo động",
            r"bất thường",
            r"sự cố",
            r"rò rỉ",
        ],
        "examples": [
            "Có cảnh báo nào đang mở không?",
            "Kiểm tra sự cố của nhà kính",
            "Zone này có cảnh báo gì không?",
            "Có rò rỉ hay lỗi cảm biến nào không?",
        ],
    },
    {
        "intent": "recommend_irrigation",
        "patterns": [
            r"khuyến nghị tưới",
            r"đề xuất tưới",
            r"nên tưới",
            r"cần tưới không",
            r"tư vấn tưới",
        ],
        "examples": [
            "Có nên tưới zone 1 bây giờ không?",
            "Đề xuất tưới cho nhà kính 1",
            "Tạo khuyến nghị tưới cho gh01 z2",
            "Cây có cần tưới không?",
        ],
    },
    {
        "intent": "turn_on_pump",
        "patterns": [
            r"bật\s*(máy\s*)?bơm",
            r"mở\s*bơm",
            r"tưới\s*nước",
            r"tưới\s*cây",
            r"tưới\s*ngay",
        ],
        "examples": [
            "Bật máy bơm zone 1 trong 10 phút",
            "Bật bơm cho gh01 z2",
            "Tưới nước cho cây trong 5 phút",
            "Tưới ngay cho nhà kính 1 zone 1",
        ],
    },
    {
        "intent": "turn_off_pump",
        "patterns": [
            r"tắt\s*(máy\s*)?bơm",
            r"dừng\s*tưới",
            r"ngừng\s*tưới",
            r"ngắt\s*bơm",
        ],
        "examples": [
            "Tắt máy bơm đi",
            "Dừng tưới zone 1",
            "Ngừng tưới cây ngay",
            "Ngắt bơm nhà kính 2",
        ],
    },
    {
        "intent": "schedule_irrigation",
        "patterns": [
            r"hẹn giờ tưới",
            r"đặt lịch",
            r"lịch tưới",
            r"tối ưu lịch",
        ],
        "examples": [
            "Hẹn giờ tưới lúc 6h sáng",
            "Đặt lịch tưới hàng ngày",
            "Xem lịch tưới tối ưu cho zone 1",
        ],
    },
    {
        "intent": "query_soil_temperature",
        "patterns": [
            r"nhiệt độ đất",
            r"đất nóng",
            r"độ ấm đất",
        ],
        "examples": [
            "Nhiệt độ đất hiện tại là bao nhiêu?",
            "Kiểm tra nhiệt độ đất của zone 2",
            "Đất có bị nóng quá không?",
        ],
    },
    {
        "intent": "query_soil_moisture",
        "patterns": [
            r"độ ẩm đất",
            r"đất có khô",
            r"đất có ẩm",
            r"soil[_\s]*moisture",
        ],
        "examples": [
            "Độ ẩm đất hiện tại là bao nhiêu?",
            "Đất ở z1 có khô không?",
            "Kiểm tra độ ẩm đất giúp tôi",
        ],
    },
    {
        "intent": "query_soil_ph",
        "patterns": [
            r"\bph\b",
            r"độ chua",
            r"độ kiềm",
            r"soil[_\s]*ph",
        ],
        "examples": [
            "Độ pH đất hiện tại là bao nhiêu?",
            "Đất có bị chua không?",
            "Kiểm tra pH của zone 3",
        ],
    },
    {
        "intent": "query_soil_ec",
        "patterns": [
            r"\bec\b",
            r"độ dẫn điện",
            r"độ mặn",
            r"dinh dưỡng đất",
            r"soil[_\s]*ec",
        ],
        "examples": [
            "Độ dẫn điện EC đất là bao nhiêu?",
            "Đất có bị mặn không?",
            "Kiểm tra chỉ số EC zone 1",
        ],
    },
    {
        "intent": "query_water_level",
        "patterns": [
            r"mực nước",
            r"bồn nước",
            r"bồn chứa",
            r"còn nước không",
            r"water[_\s]*level",
        ],
        "examples": [
            "Mực nước bồn chứa nhà kính 1 còn bao nhiêu?",
            "Bồn nước có sắp cạn không?",
            "Kiểm tra mực nước bồn chứa",
        ],
    },
    {
        "intent": "query_water_flow",
        "patterns": [
            r"lưu lượng",
            r"dòng chảy",
            r"tốc độ nước",
            r"water[_\s]*flow",
        ],
        "examples": [
            "Lưu lượng nước tưới hiện tại bao nhiêu?",
            "Kiểm tra lưu lượng ống nước zone 1",
        ],
    },
    {
        "intent": "query_co2",
        "patterns": [
            r"co2",
            r"khí cacbonic",
            r"nồng độ khí",
        ],
        "examples": [
            "Nồng độ CO2 trong nhà kính là bao nhiêu?",
            "Kiểm tra CO2 zone 2",
        ],
    },
    {
        "intent": "query_humidity",
        "patterns": [
            r"độ ẩm không khí",
            r"không khí có ẩm",
            r"humidity",
        ],
        "examples": [
            "Độ ẩm không khí hiện tại là bao nhiêu?",
            "Kiểm tra độ ẩm không khí giúp tôi",
        ],
    },
    {
        "intent": "query_temperature",
        "patterns": [
            r"nhiệt độ",
            r"nóng không",
            r"temperature",
        ],
        "examples": [
            "Nhiệt độ không khí hiện tại bao nhiêu?",
            "Trong nhà kính có nóng không?",
            "Kiểm tra nhiệt độ gh02 z1",
        ],
    },
    {
        "intent": "query_light",
        "patterns": [
            r"ánh sáng",
            r"cường độ sáng",
            r"\blux\b",
        ],
        "examples": [
            "Cường độ ánh sáng hiện tại là bao nhiêu?",
            "Kiểm tra ánh sáng trong zone 1",
        ],
    },
    {
        "intent": "get_status",
        "patterns": [
            r"tình trạng",
            r"trạng thái",
            r"báo cáo",
            r"tổng quan",
            r"thông số",
        ],
        "examples": [
            "Cho tôi biết tình trạng nhà kính 1 zone 1",
            "Báo cáo trạng thái hiện tại",
            "Tình trạng các cảm biến thế nào?",
            "Tổng quan nhà kính gh01",
        ],
    },
]

SENSOR_QUERY_ORDER = [
    ("soil_temperature", [r"nhiệt độ đất", r"soil[_\s]*temperature"]),
    ("soil_moisture", [r"độ ẩm đất", r"soil[_\s]*moisture", r"đất khô", r"đất ẩm"]),
    ("soil_ph", [r"\bph\b", r"độ chua", r"độ kiềm", r"soil[_\s]*ph"]),
    ("soil_ec", [r"\bec\b", r"độ dẫn điện", r"độ mặn", r"soil[_\s]*ec"]),
    ("water_level", [r"mực nước", r"bồn nước", r"bồn chứa", r"water[_\s]*level"]),
    ("water_flow", [r"lưu lượng", r"dòng chảy", r"water[_\s]*flow"]),
    ("co2", [r"co2"]),
    ("humidity", [r"độ ẩm không khí", r"humidity"]),
    ("temperature", [r"nhiệt độ", r"temperature"]),
    ("light", [r"ánh sáng", r"\blux\b", r"light"]),
]


class ChatbotModel(BaseModel):
    """Vietnamese greenhouse chatbot intent classifier & entity extractor for 12 zones and 10 sensors."""

    def __init__(self, version: str = "1.0.0"):
        super().__init__(model_type="chatbot", version=version)
        self.intents: List[str] = [item["intent"] for item in INTENT_DATASET]
        self.intent_patterns: Dict[str, List[str]] = {
            item["intent"]: list(item["patterns"]) for item in INTENT_DATASET
        }

    def load_model(self, model_path=None):
        try:
            super().load_model(model_path)
            if not self.intents:
                self.intents = [item["intent"] for item in INTENT_DATASET]
            if not self.intent_patterns:
                self.intent_patterns = {item["intent"]: list(item["patterns"]) for item in INTENT_DATASET}
            return self
        except (ValueError, FileNotFoundError):
            if model_path is not None:
                raise
            self._train_default_pipeline()
            return self

    def _train_default_pipeline(self) -> None:
        rows = []
        for item in INTENT_DATASET:
            for example in item["examples"]:
                rows.append({"text": example, "intent": item["intent"]})
        self.train(pd.DataFrame(rows))

    @staticmethod
    def preprocess_input(text: str) -> str:
        text = text.lower()
        text = re.sub(r"[.,!?;:()\[\]{}]", " ", text)
        return re.sub(r"\s+", " ", text).strip()

    @staticmethod
    def extract_entities(text: str) -> Dict[str, Any]:
        entities: Dict[str, Any] = {}
        lower = text.lower()

        # Extract greenhouse_id: gh01 / gh1 / nhà kính 1 / nhà kính số 2
        gh_match = re.search(r"\bgh0?([1-9]\d?)\b", lower)
        if not gh_match:
            gh_match = re.search(r"nhà\s*kính(?:\s*số)?\s*([1-9]\d?)\b", lower)
        if gh_match:
            gh_num = int(gh_match.group(1))
            entities["greenhouse_id"] = f"gh{gh_num:02d}"

        # Extract zone_id: z1..z4 / zone 2 / khu 2 / vùng 2
        zone_match = re.search(r"\bz([1-9]\d*)\b", lower)
        if not zone_match:
            zone_match = re.search(r"(?:zone|khu\s*vực|khu|vùng)\s*([1-9]\d*)\b", lower)
        if zone_match:
            entities["zone_id"] = f"z{int(zone_match.group(1))}"

        # Extract duration_minutes
        dur_match = re.search(r"(\d+)\s*(phút|min|giờ|tiếng|giây)\b", lower)
        if dur_match:
            val = int(dur_match.group(1))
            unit = dur_match.group(2)
            entities["number"] = val
            if unit in ("giờ", "tiếng"):
                entities["time_unit"] = "hours"
                entities["duration_minutes"] = val * 60
            elif unit == "giây":
                entities["time_unit"] = "seconds"
                entities["duration_minutes"] = max(1, round(val / 60))
            else:
                entities["time_unit"] = "minutes"
                entities["duration_minutes"] = val

        # Extract time HH:MM or 6h / 18 giờ
        time_match = re.search(r"\b(\d{1,2})\s*(?::|h|giờ)\s*(\d{2})?\b", lower)
        if time_match and ("lúc" in lower or "giờ" in lower or ":" in time_match.group(0) or "h" in time_match.group(0)):
            hour = int(time_match.group(1))
            minute = int(time_match.group(2) or 0)
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                entities["time"] = f"{hour:02d}:{minute:02d}"

        # Extract sensor_type (most specific first)
        for sensor_type, patterns in SENSOR_QUERY_ORDER:
            if any(re.search(pat, lower) for pat in patterns):
                entities["sensor_type"] = sensor_type
                break

        return entities

    def predict(self, text: str) -> Dict[str, Any]:
        if self.model is None:
            self.load_model()

        processed_text = self.preprocess_input(text)
        entities = self.extract_entities(text)

        # Deterministic ordered pattern matching (more specific intents first in INTENT_DATASET)
        for item in INTENT_DATASET:
            intent_name = item["intent"]
            for pattern in self.intent_patterns.get(intent_name, item["patterns"]):
                if re.search(pattern, processed_text, re.IGNORECASE):
                    return {
                        "intent": intent_name,
                        "confidence": 0.95,
                        "entities": entities,
                    }

        probabilities = self.model.predict_proba([processed_text])[0]
        max_idx = int(np.argmax(probabilities))
        predicted_intent = str(self.model.classes_[max_idx])
        confidence = float(probabilities[max_idx])

        return {
            "intent": predicted_intent,
            "confidence": round(confidence, 4),
            "entities": entities,
        }

    def train(self, data):
        if isinstance(data, str):
            with open(data, "r", encoding="utf-8") as f:
                intent_data = json.load(f)
            texts = []
            intents = []
            for item in intent_data:
                name = item["intent"]
                if "patterns" in item:
                    self.intent_patterns[name] = item["patterns"]
                for example in item.get("examples", []):
                    texts.append(self.preprocess_input(example))
                    intents.append(name)
        elif isinstance(data, pd.DataFrame):
            texts = data["text"].apply(self.preprocess_input).tolist()
            intents = data["intent"].tolist()
        else:
            raise ValueError("Data must be a DataFrame or path to a JSON file")

        self.intents = sorted(set(intents))
        self.model = Pipeline([
            ("tfidf", TfidfVectorizer(ngram_range=(1, 2))),
            ("classifier", MultinomialNB()),
        ])
        self.model.fit(texts, intents)

        predictions = self.model.predict(texts)
        accuracy = float(accuracy_score(intents, predictions))
        self.save_model(accuracy=accuracy, extra_metadata={"intents": self.intents})
        return self

    def evaluate(self, test_data: pd.DataFrame) -> Dict[str, float]:
        if self.model is None:
            raise ValueError("Model not loaded. Call load() or train() first.")
        texts = test_data["text"].apply(self.preprocess_input).tolist()
        intents = test_data["intent"].tolist()
        predictions = self.model.predict(texts)
        accuracy = float(accuracy_score(intents, predictions))
        precision, recall, f1, _ = precision_recall_fscore_support(
            intents, predictions, average="weighted", zero_division=0
        )
        return {
            "accuracy": accuracy,
            "precision": float(precision),
            "recall": float(recall),
            "f1": float(f1),
        }

    def get_intent_examples(self):
        return self.intent_patterns
