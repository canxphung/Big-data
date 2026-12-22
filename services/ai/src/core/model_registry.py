from datetime import datetime
import logging
import os
import sys

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
from src.database import get_db_session
from src.database.models_storage import ModelMetadata
from src.models.chatbot_model import ChatbotModel
from src.models.irrigation_model import IrrigationModel
from src.models.training import ModelTraining

logger = logging.getLogger("model_registry")


class ModelRegistry:
    """Registry for managing model versions, training, and loading."""

    def __init__(self):
        self.models = {}

    def get_model(self, model_type: str, version: str = None, reload: bool = False):
        model_key = f"{model_type}_{version}" if version else model_type
        if model_key in self.models and not reload:
            return self.models[model_key]

        if model_type == "irrigation":
            model = IrrigationModel(version=version or "1.0.0")
        elif model_type == "chatbot":
            model = ChatbotModel(version=version or "1.0.0")
        else:
            raise ValueError(f"Unknown model type: {model_type}")

        model.load_model()
        self.models[model_key] = model
        self.models[model_type] = model
        return model

    def train_new_model(self, model_type: str, custom_training_data=None):
        logger.info(f"Training new {model_type} model")
        new_version = self._generate_version(model_type)

        if model_type == "irrigation":
            if custom_training_data is not None:
                model = IrrigationModel(version=new_version)
                model.train(custom_training_data)
            else:
                model = ModelTraining.train_irrigation_model(version=new_version)
        elif model_type == "chatbot":
            if custom_training_data is not None:
                model = ChatbotModel(version=new_version)
                model.train(custom_training_data)
            else:
                model = ModelTraining.train_chatbot_model(version=new_version)
        else:
            raise ValueError(f"Unknown model type: {model_type}")

        self.models[f"{model_type}_{model.version}"] = model
        self.models[model_type] = model
        return model

    def list_available_models(self):
        try:
            with get_db_session() as session:
                models = session.query(ModelMetadata).order_by(ModelMetadata.created_at.desc()).all()
                result = {}
                for model in models:
                    result.setdefault(model.type, []).append({
                        "version": model.version,
                        "created_at": model.created_at.isoformat() if model.created_at else None,
                        "accuracy": model.accuracy,
                        "is_active": model.is_active,
                        "file_path": model.file_path,
                    })
                return result
        except Exception as exc:
            logger.warning(f"Could not list available models from DB: {exc}")
            return {}

    def set_active_model(self, model_type: str, version: str) -> bool:
        with get_db_session() as session:
            model = (
                session.query(ModelMetadata)
                .filter(ModelMetadata.type == model_type, ModelMetadata.version == version)
                .first()
            )
            if not model:
                return False
            session.query(ModelMetadata).filter(ModelMetadata.type == model_type).update(
                {ModelMetadata.is_active: False}
            )
            model.is_active = True
            session.commit()
            self.get_model(model_type, reload=True)
            return True

    def _generate_version(self, model_type: str) -> str:
        try:
            with get_db_session() as session:
                latest = (
                    session.query(ModelMetadata)
                    .filter(ModelMetadata.type == model_type)
                    .order_by(ModelMetadata.created_at.desc())
                    .first()
                )
                if not latest:
                    return "1.0.0"
                parts = latest.version.split(".")
                if len(parts) == 3 and all(p.isdigit() for p in parts):
                    return f"{parts[0]}.{parts[1]}.{int(parts[2]) + 1}"
                return f"1.0.{datetime.now().strftime('%Y%m%d%H%M')}"
        except Exception:
            return "1.0.0"
