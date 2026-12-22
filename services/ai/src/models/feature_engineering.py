from datetime import datetime, timezone
import os
import sys
from typing import Any, Dict, Union
import numpy as np
import pandas as pd

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
from src.core.catalog import get_all_sensor_types, get_sensors_by_type, normalize_sensor_dict
from src.database.sensor_data import SensorData

DEFAULT_SENSOR_VALUES: Dict[str, float] = {
    "temperature": 25.0,
    "humidity": 60.0,
    "light": 2500.0,
    "soil_moisture": 50.0,
    "co2": 600.0,
    "soil_temperature": 22.0,
    "soil_ph": 6.5,
    "soil_ec": 1.8,
    "water_level": 70.0,
    "water_flow": 0.0,
}

TIME_FEATURE_COLUMNS = ["hour", "day_of_week", "is_daytime"]


class FeatureEngineering:
    """Feature processing & normalization across all 10 canonical greenhouse sensors."""

    @staticmethod
    def get_model_feature_columns():
        return get_all_sensor_types() + list(TIME_FEATURE_COLUMNS)

    @staticmethod
    def normalize_data(data: Union[Dict[str, Any], pd.DataFrame]) -> Union[Dict[str, float], pd.DataFrame]:
        """Normalize sensor values to [0, 1] using valid_range from sensor_catalog.json.
        Supports both dict and pd.DataFrame.
        """
        sensors_meta = get_sensors_by_type()

        if isinstance(data, pd.DataFrame):
            df = data.copy()
            # Map legacy aliases if present
            if "light_level" in df.columns and "light" not in df.columns:
                df["light"] = df["light_level"]
            result = pd.DataFrame(index=df.index)
            for sensor, meta in sensors_meta.items():
                if sensor not in df.columns:
                    continue
                vr = meta.get("valid_range") or {}
                vmin = float(vr.get("min", 0.0))
                vmax = float(vr.get("max", 100.0))
                span = vmax - vmin if vmax > vmin else 1.0
                series = pd.to_numeric(df[sensor], errors="coerce")
                result[sensor] = ((series - vmin) / span).clip(0.0, 1.0)
            return result

        norm_input = normalize_sensor_dict(data)
        normalized: Dict[str, float] = {}
        for sensor, meta in sensors_meta.items():
            val = norm_input.get(sensor)
            if val is None:
                continue
            try:
                num = float(val)
            except (TypeError, ValueError):
                continue
            vr = meta.get("valid_range") or {}
            vmin = float(vr.get("min", 0.0))
            vmax = float(vr.get("max", 100.0))
            span = vmax - vmin if vmax > vmin else 1.0
            normalized[sensor] = float(np.clip((num - vmin) / span, 0.0, 1.0))
        return normalized

    @staticmethod
    def get_time_features(timestamp=None) -> Dict[str, float]:
        if isinstance(timestamp, str):
            try:
                timestamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            except ValueError:
                timestamp = datetime.now(timezone.utc)
        if timestamp is None:
            timestamp = datetime.now(timezone.utc)
        return {
            "hour": round(timestamp.hour / 23.0, 4),
            "day_of_week": round(timestamp.weekday() / 6.0, 4),
            "is_daytime": 1.0 if 7 <= timestamp.hour < 17 else 0.0,
        }

    @staticmethod
    def prepare_model_input(current_data, include_time: bool = True, normalize: bool = False) -> Dict[str, float]:
        """Extract all 10 sensor values + time features from dict or SensorData."""
        if isinstance(current_data, SensorData):
            raw = current_data.to_sensor_dict()
            ts = current_data.timestamp
        elif isinstance(current_data, dict):
            raw = normalize_sensor_dict(current_data)
            ts = current_data.get("timestamp")
        else:
            raw = {}
            ts = None

        features: Dict[str, Any] = {}
        for sensor in get_all_sensor_types():
            features[sensor] = raw.get(sensor)

        if include_time:
            features.update(FeatureEngineering.get_time_features(ts))

        if normalize:
            norm_vals = FeatureEngineering.normalize_data(features)
            for k, v in norm_vals.items():
                features[k] = v

        return FeatureEngineering.handle_missing_values(features)

    @staticmethod
    def handle_missing_values(feature_dict: Dict[str, Any]) -> Dict[str, float]:
        """Fill None / NaN values with neutral catalog defaults."""
        defaults = {
            **DEFAULT_SENSOR_VALUES,
            "hour": 0.5,
            "day_of_week": 0.5,
            "month": 0.5,
            "is_daytime": 1.0,
        }
        result: Dict[str, float] = {}
        for key, value in feature_dict.items():
            if value is None or (isinstance(value, float) and np.isnan(value)):
                if key.startswith("h") and "_" in key:
                    base = key.split("_", 1)[1]
                    fallback = feature_dict.get(base)
                    result[key] = float(fallback) if fallback is not None else defaults.get(base, 0.0)
                else:
                    result[key] = float(defaults.get(key, 0.0))
            else:
                try:
                    result[key] = float(value)
                except (TypeError, ValueError):
                    result[key] = float(defaults.get(key, 0.0))
        return result

    @staticmethod
    def handle_missing_value(feature_dict: Dict[str, Any]) -> Dict[str, float]:
        """Backward-compatible singular alias."""
        return FeatureEngineering.handle_missing_values(feature_dict)
