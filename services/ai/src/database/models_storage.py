from datetime import datetime, timezone
import uuid
from sqlalchemy import Boolean, Column, DateTime, Float, String
from .db_client import Base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ModelMetadata(Base):
    """Metadata about machine learning models stored on disk."""

    __tablename__ = "model_metadata"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    type = Column(String(64), nullable=False, index=True)
    version = Column(String(50), nullable=False)
    file_path = Column(String(512), nullable=False)
    created_at = Column(DateTime(timezone=True), default=_utc_now)
    accuracy = Column(Float, nullable=True, default=0.0)
    is_active = Column(Boolean, default=True)

    @classmethod
    def create(cls, db=None, type=None, version=None, file_path=None, accuracy=0.0, *, session=None):
        db_session = db or session
        if db_session is None:
            raise ValueError("Database session ('db' or 'session') is required")
        if type:
            db_session.query(cls).filter(
                cls.type == type,
                cls.is_active == True,  # noqa: E712
            ).update({cls.is_active: False})

        model_metadata = cls(
            type=type,
            version=version,
            file_path=file_path,
            accuracy=float(accuracy) if accuracy is not None else 0.0,
            is_active=True,
        )
        db_session.add(model_metadata)
        db_session.commit()
        db_session.refresh(model_metadata)
        return model_metadata

    @classmethod
    def get_active_model(cls, db=None, type=None, *, session=None):
        db_session = db or session
        return (
            db_session.query(cls)
            .filter(cls.type == type, cls.is_active == True)  # noqa: E712
            .order_by(cls.created_at.desc())
            .first()
        )
