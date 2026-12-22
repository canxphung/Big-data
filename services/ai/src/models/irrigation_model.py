import os
import pickle
import sys
from typing import Any, Dict, List
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import accuracy_score, f1_score, precision_score, recall_score
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
from src.core.catalog import get_all_sensor_types
from src.models.base_model import BaseModel
from src.models.feature_engineering import DEFAULT_SENSOR_VALUES, FeatureEngineering


class IrrigationModel(BaseModel):
    """RandomForest irrigation classifier trained on all 10 sensors + time features."""

    def __init__(self, version: str = "1.0.0"):
        super().__init__(model_type="irrigation", version=version)
        self.scaler = StandardScaler()
        self.feature_columns: List[str] = FeatureEngineering.get_model_feature_columns()

    def load_model(self, model_path=None):
        try:
            super().load_model(model_path)
            if self.model_path:
                scaler_path = self.model_path.replace(".pkl", "_scaler.pkl")
                if os.path.exists(scaler_path):
                    with open(scaler_path, "rb") as file:
                        self.scaler = pickle.load(file)
                else:
                    raise FileNotFoundError(f"Scaler file not found: {scaler_path}")
            return self
        except (ValueError, FileNotFoundError):
            if model_path is not None:
                raise
            # Auto-train lightweight baseline aligned with sensor_catalog.json on first run
            self._train_baseline()
            return self

    def save_model(self, accuracy=None, extra_metadata=None):
        model_path = super().save_model(accuracy, extra_metadata)
        scaler_path = model_path.replace(".pkl", "_scaler.pkl")
        with open(scaler_path, "wb") as f:
            pickle.dump(self.scaler, f)
        return model_path

    def _train_baseline(self) -> None:
        df = self.generate_baseline_dataset(n_samples=240)
        self.train(df)

    @staticmethod
    def generate_baseline_dataset(n_samples: int = 240, seed: int = 42) -> pd.DataFrame:
        """Generate synthetic training data aligned with sensor_catalog.json rules."""
        rng = np.random.default_rng(seed)
        rows = []
        for _ in range(n_samples):
            soil_moisture = float(rng.uniform(10.0, 92.0))
            temperature = float(rng.uniform(12.0, 42.0))
            humidity = float(rng.uniform(25.0, 92.0))
            light = float(rng.uniform(0.0, 15000.0))
            co2 = float(rng.uniform(300.0, 1800.0))
            soil_temperature = float(rng.uniform(12.0, 34.0))
            soil_ph = float(rng.uniform(4.8, 8.2))
            soil_ec = float(rng.uniform(0.4, 4.2))
            water_level = float(rng.uniform(5.0, 100.0))
            water_flow = float(rng.choice([0.0, 0.0, 0.0, 8.0]))
            hour = float(rng.integers(0, 24)) / 23.0
            day_of_week = float(rng.integers(0, 7)) / 6.0
            is_daytime = 1.0 if (7.0 / 23.0) <= hour < (17.0 / 23.0) else 0.0

            # Catalog-aligned irrigation target:
            # 1) Safety lock when tank < 15%
            # 2) Irrigate when soil_moisture < 30% (warning/critical low) or hot+dry with < 45%
            if water_level < 15.0:
                irrigated = 0
            elif soil_moisture < 32.0:
                irrigated = 1
            elif soil_moisture < 45.0 and temperature > 30.0 and humidity < 55.0:
                irrigated = 1
            else:
                irrigated = 0

            rows.append({
                "temperature": temperature,
                "humidity": humidity,
                "light": light,
                "soil_moisture": soil_moisture,
                "co2": co2,
                "soil_temperature": soil_temperature,
                "soil_ph": soil_ph,
                "soil_ec": soil_ec,
                "water_level": water_level,
                "water_flow": water_flow,
                "hour": hour,
                "day_of_week": day_of_week,
                "is_daytime": is_daytime,
                "irrigated": irrigated,
            })
        return pd.DataFrame(rows)

    def preprocess_input(self, data) -> np.ndarray:
        features = FeatureEngineering.prepare_model_input(data, include_time=True, normalize=False)
        cols = self.feature_columns or FeatureEngineering.get_model_feature_columns()
        row = [float(features.get(col, DEFAULT_SENSOR_VALUES.get(col, 0.0))) for col in cols]
        return np.array([row], dtype=float)

    def predict(self, data) -> Dict[str, Any]:
        if self.model is None:
            self.load_model()

        X = self.preprocess_input(data)
        X_scaled = self.scaler.transform(X)

        probabilities = self.model.predict_proba(X_scaled)[0]
        classes = list(self.model.classes_)
        prediction = int(self.model.predict(X_scaled)[0])

        if prediction in classes:
            confidence = float(probabilities[classes.index(prediction)])
        else:
            confidence = float(max(probabilities))

        return {
            "should_irrigate": bool(prediction),
            "confidence": round(confidence, 4),
        }

    def _prepare_training_frame(self, data: pd.DataFrame) -> pd.DataFrame:
        df = data.copy()
        if "light_level" in df.columns and "light" not in df.columns:
            df["light"] = df["light_level"]
        if "irrigated" not in df.columns:
            raise ValueError("Training data missing required 'irrigated' target column")

        expected_cols = FeatureEngineering.get_model_feature_columns()
        for col in expected_cols:
            if col not in df.columns:
                df[col] = DEFAULT_SENSOR_VALUES.get(col, 0.5)
            else:
                df[col] = pd.to_numeric(df[col], errors="coerce").fillna(DEFAULT_SENSOR_VALUES.get(col, 0.5))
        return df[expected_cols + ["irrigated"]]

    def train(self, data: pd.DataFrame):
        df = self._prepare_training_frame(data)
        X = df.drop("irrigated", axis=1)
        y = df["irrigated"].astype(int)

        self.feature_columns = list(X.columns)

        stratify = y if y.nunique() > 1 and min(y.value_counts()) >= 2 else None
        X_train, X_val, y_train, y_val = train_test_split(
            X.values, y.values, test_size=0.2, random_state=42, stratify=stratify
        )

        self.scaler = StandardScaler()
        X_train_scaled = self.scaler.fit_transform(X_train)
        X_val_scaled = self.scaler.transform(X_val)

        self.model = RandomForestClassifier(
            n_estimators=80,
            max_depth=10,
            min_samples_split=2,
            min_samples_leaf=1,
            random_state=42,
        )
        self.model.fit(X_train_scaled, y_train)

        y_pred = self.model.predict(X_val_scaled)
        accuracy = float(accuracy_score(y_val, y_pred))

        self.save_model(
            accuracy=accuracy,
            extra_metadata={
                "precision": float(precision_score(y_val, y_pred, zero_division=0)),
                "recall": float(recall_score(y_val, y_pred, zero_division=0)),
                "f1": float(f1_score(y_val, y_pred, zero_division=0)),
                "sensors": get_all_sensor_types(),
            },
        )
        return self

    def evaluate(self, test_data: pd.DataFrame) -> Dict[str, float]:
        if self.model is None:
            raise ValueError("Model not loaded. Call load() or train() first.")
        df = self._prepare_training_frame(test_data)
        X_test = df[self.feature_columns].values
        y_test = df["irrigated"].astype(int).values
        X_test_scaled = self.scaler.transform(X_test)
        y_pred = self.model.predict(X_test_scaled)
        return {
            "accuracy": float(accuracy_score(y_test, y_pred)),
            "precision": float(precision_score(y_test, y_pred, zero_division=0)),
            "recall": float(recall_score(y_test, y_pred, zero_division=0)),
            "f1": float(f1_score(y_test, y_pred, zero_division=0)),
        }

    def get_feature_importance(self) -> pd.DataFrame:
        if self.model is None or not hasattr(self.model, "feature_importances_"):
            raise ValueError("Model not trained or doesn't support feature importance.")
        return pd.DataFrame(
            {"feature": self.feature_columns, "importance": self.model.feature_importances_}
        ).sort_values("importance", ascending=False)
