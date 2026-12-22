import json
import os
import pickle
import sys
from datetime import datetime, timezone

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
from config.config import MODEL_STORAGE_PATH
from src.database import get_db_session
from src.database.models_storage import ModelMetadata


class BaseModel:
    """Base class for all local ML models with consistent save/load and DB registration."""

    def __init__(self, model_type: str, version: str = "0.2.0"):
        self.model_type = model_type
        self.version = version
        self.model = None
        self.model_path = None
        self.feature_columns = []
        self.metrics = {}

    def save_model(self, accuracy=None, extra_metadata=None):
        if self.model is None:
            raise ValueError("Model is not trained yet. Cannot save.")

        storage_dir = os.getenv("MODEL_STORAGE_PATH") or MODEL_STORAGE_PATH or "./data/models"
        os.makedirs(storage_dir, exist_ok=True)

        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        filename = f"{self.model_type}_{self.version}_{timestamp}.pkl"
        filepath = os.path.join(storage_dir, filename)

        acc_val = float(accuracy) if accuracy is not None else 0.0
        metadata = {
            "model_type": self.model_type,
            "version": self.version,
            "feature_columns": self.feature_columns,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "accuracy": acc_val,
        }
        if extra_metadata:
            metadata.update(extra_metadata)
        self.metrics = dict(metadata)

        metadata_path = filepath.replace(".pkl", ".json")
        with open(filepath, "wb") as file:
            pickle.dump(self.model, file)

        with open(metadata_path, "w", encoding="utf-8") as file:
            json.dump(metadata, file, ensure_ascii=False, indent=2)

        try:
            with get_db_session() as session:
                ModelMetadata.create(
                    db=session,
                    type=self.model_type,
                    version=self.version,
                    file_path=filepath,
                    accuracy=acc_val,
                )
        except Exception:
            # Allow saving to disk even if DB isn't initialized yet
            pass

        self.model_path = filepath
        return filepath

    def save(self, accuracy=None, extra_metadata=None):
        return self.save_model(accuracy=accuracy, extra_metadata=extra_metadata)

    def load_model(self, model_path=None):
        if model_path:
            if not os.path.exists(model_path):
                raise FileNotFoundError(f"Model file not found: {model_path}")
            with open(model_path, "rb") as file:
                self.model = pickle.load(file)
            self.model_path = model_path
            self._load_metadata_sidecar(model_path)
            return self

        with get_db_session() as session:
            model_metadata = ModelMetadata.get_active_model(session, self.model_type)
            if not model_metadata or not model_metadata.file_path or not os.path.exists(model_metadata.file_path):
                raise ValueError(f"No active model found for type {self.model_type}")
            self.model_path = model_metadata.file_path
            self.version = model_metadata.version
            with open(self.model_path, "rb") as file:
                self.model = pickle.load(file)
            self._load_metadata_sidecar(self.model_path)
        return self

    def load(self, model_path=None):
        return self.load_model(model_path=model_path)

    def _load_metadata_sidecar(self, model_path: str) -> None:
        metadata_path = model_path.replace(".pkl", ".json")
        if os.path.exists(metadata_path):
            with open(metadata_path, "r", encoding="utf-8") as file:
                metadata = json.load(file)
            self.metrics = metadata
            if "feature_columns" in metadata:
                self.feature_columns = metadata["feature_columns"]

    def preprocess_input(self, data):
        raise NotImplementedError("Subclasses must implement preprocess_input method")

    def predict(self, data):
        raise NotImplementedError("Subclasses must implement predict method")

    def train(self, data):
        raise NotImplementedError("Subclasses must implement train method")

    def evaluate(self, test_data):
        raise NotImplementedError("Subclasses must implement evaluate method")
