from datetime import datetime, timedelta, timezone
import os
import sys
import pandas as pd

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
from src.database import get_db_session
from src.database.irrigation_events import IrrigationEvent
from src.database.sensor_data import SensorData
from src.models.chatbot_model import ChatbotModel, INTENT_DATASET
from src.models.feature_engineering import FeatureEngineering
from src.models.irrigation_model import IrrigationModel


class ModelTraining:
    """Training utilities for 10-sensor irrigation model and 17-intent chatbot model."""

    @staticmethod
    def prepare_irrigation_training_data(days_back: int = 30) -> pd.DataFrame:
        try:
            with get_db_session() as session:
                end_date = datetime.now(timezone.utc)
                start_date = end_date - timedelta(days=days_back)

                sensor_rows = (
                    session.query(SensorData)
                    .filter(SensorData.timestamp >= start_date, SensorData.timestamp <= end_date)
                    .order_by(SensorData.timestamp)
                    .all()
                )
                irrigation_events = (
                    session.query(IrrigationEvent)
                    .filter(IrrigationEvent.start_time >= start_date, IrrigationEvent.start_time <= end_date)
                    .order_by(IrrigationEvent.start_time)
                    .all()
                )

                irrigation_map = {}
                for event in irrigation_events:
                    ev_time = event.start_time
                    for i in range(120):
                        key = (ev_time + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M")
                        irrigation_map[key] = True

                rows = []
                for data in sensor_rows:
                    feat = FeatureEngineering.prepare_model_input(data, include_time=True)
                    ts_key = data.timestamp.strftime("%Y-%m-%d %H:%M")
                    recently_irrigated = irrigation_map.get(ts_key, False)
                    water_ok = feat.get("water_level", 70.0) >= 15.0
                    feat["irrigated"] = int(
                        water_ok and feat.get("soil_moisture", 50.0) < 30.0 and not recently_irrigated
                    )
                    rows.append(feat)
                return pd.DataFrame(rows)
        except Exception:
            return pd.DataFrame()

    @staticmethod
    def prepare_default_chatbot_data() -> pd.DataFrame:
        rows = []
        for item in INTENT_DATASET:
            for example in item["examples"]:
                rows.append({"text": example, "intent": item["intent"]})
        return pd.DataFrame(rows)

    @staticmethod
    def train_irrigation_model(version: str = "1.0.0") -> IrrigationModel:
        training_data = ModelTraining.prepare_irrigation_training_data()
        if len(training_data) < 20 or training_data["irrigated"].nunique() < 2:
            training_data = IrrigationModel.generate_baseline_dataset(n_samples=240)
        model = IrrigationModel(version=version)
        model.train(training_data)
        return model

    @staticmethod
    def train_chatbot_model(version: str = "1.0.0") -> ChatbotModel:
        df = ModelTraining.prepare_default_chatbot_data()
        model = ChatbotModel(version=version)
        model.train(df)
        return model
