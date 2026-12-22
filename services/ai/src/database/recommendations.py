from datetime import datetime, timedelta, timezone
import json
import uuid
from sqlalchemy import Boolean, Column, DateTime, Float, String, Text
from .db_client import Base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(value) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return _utc_now()


class RecommendationRecord(Base):
    """Persistent storage for AI irrigation recommendations across restarts."""

    __tablename__ = "ai_recommendations"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    timestamp = Column(DateTime(timezone=True), default=_utc_now, index=True)
    greenhouse_id = Column(String(16), nullable=False, default="gh01", index=True)
    zone_id = Column(String(16), nullable=True, index=True)
    plant_types_json = Column(Text, nullable=False, default="[]")
    should_irrigate = Column(Boolean, nullable=False, default=False)
    blocked_reason = Column(String(128), nullable=True)
    confidence = Column(Float, nullable=False, default=0.0)
    duration_minutes = Column(Float, nullable=False, default=0.0)
    irrigation_time = Column(String(32), nullable=True)
    irrigation_datetime = Column(String(64), nullable=True)
    soil_moisture = Column(Float, nullable=True)
    water_level = Column(Float, nullable=True)
    reason = Column(Text, nullable=False, default="")
    status = Column(String(32), nullable=False, default="created", index=True)
    sent_to_core = Column(Boolean, nullable=False, default=False)
    core_command_id = Column(String(128), nullable=True)
    payload_json = Column(Text, nullable=False, default="{}")
    result_json = Column(Text, nullable=True)

    def to_recommendation_dict(self) -> dict:
        try:
            payload = json.loads(self.payload_json) if self.payload_json else {}
        except ValueError:
            payload = {}
        payload.setdefault("id", self.id)
        payload.setdefault("timestamp", self.timestamp.isoformat() if self.timestamp else _utc_now().isoformat())
        payload.setdefault("greenhouse_id", self.greenhouse_id)
        payload.setdefault("zone_id", self.zone_id)
        payload.setdefault("plant_types", json.loads(self.plant_types_json or "[]"))
        payload["should_irrigate"] = self.should_irrigate
        payload["blocked_reason"] = self.blocked_reason
        payload["confidence"] = self.confidence
        payload["duration_minutes"] = self.duration_minutes
        payload["irrigation_time"] = self.irrigation_time
        payload["irrigation_datetime"] = self.irrigation_datetime
        payload["soil_moisture"] = self.soil_moisture
        payload["water_level"] = self.water_level
        payload["reason"] = self.reason
        payload["status"] = self.status
        payload["sent_to_core"] = self.sent_to_core
        payload["core_command_id"] = self.core_command_id
        return payload

    def to_history_dict(self) -> dict:
        rec = self.to_recommendation_dict()
        result = None
        if self.result_json:
            try:
                result = json.loads(self.result_json)
            except ValueError:
                result = None
        return {
            "id": self.id,
            "timestamp": rec["timestamp"],
            "greenhouse_id": self.greenhouse_id,
            "zone_id": self.zone_id,
            "status": self.status,
            "sent_to_core": self.sent_to_core,
            "core_command_id": self.core_command_id,
            "recommendation": rec,
            "water_savings": rec.get("water_savings"),
            "result": result,
        }

    @classmethod
    def upsert_from_recommendation(cls, db=None, recommendation: dict = None, *, session=None):
        db_session = db or session
        if db_session is None or not recommendation:
            return None
        rec_id = recommendation["id"]
        existing = db_session.query(cls).filter(cls.id == rec_id).first()
        payload_str = json.dumps(recommendation, ensure_ascii=False)
        plants_str = json.dumps(recommendation.get("plant_types") or [], ensure_ascii=False)
        if existing:
            existing.status = recommendation.get("status", existing.status)
            existing.sent_to_core = bool(recommendation.get("sent_to_core", existing.sent_to_core))
            existing.core_command_id = recommendation.get("core_command_id", existing.core_command_id)
            existing.payload_json = payload_str
            db_session.commit()
            db_session.refresh(existing)
            return existing

        row = cls(
            id=rec_id,
            timestamp=_parse_dt(recommendation.get("timestamp")),
            greenhouse_id=recommendation.get("greenhouse_id") or "gh01",
            zone_id=recommendation.get("zone_id"),
            plant_types_json=plants_str,
            should_irrigate=bool(recommendation.get("should_irrigate", False)),
            blocked_reason=recommendation.get("blocked_reason"),
            confidence=float(recommendation.get("confidence") or 0.0),
            duration_minutes=float(recommendation.get("duration_minutes") or 0.0),
            irrigation_time=recommendation.get("irrigation_time"),
            irrigation_datetime=recommendation.get("irrigation_datetime"),
            soil_moisture=recommendation.get("soil_moisture"),
            water_level=recommendation.get("water_level"),
            reason=recommendation.get("reason") or "",
            status=recommendation.get("status") or "created",
            sent_to_core=bool(recommendation.get("sent_to_core", False)),
            core_command_id=recommendation.get("core_command_id"),
            payload_json=payload_str,
            result_json=json.dumps(recommendation["result"], ensure_ascii=False)
            if recommendation.get("result") is not None
            else None,
        )
        db_session.add(row)
        db_session.commit()
        db_session.refresh(row)
        return row

    @classmethod
    def get_by_id(cls, db=None, rec_id: str = "", *, session=None):
        db_session = db or session
        return db_session.query(cls).filter(cls.id == rec_id).first()

    @classmethod
    def list_history(
        cls,
        db=None,
        greenhouse_id: str = None,
        zone_id: str = None,
        days: int = 30,
        limit: int = 20,
        *,
        session=None,
    ):
        db_session = db or session
        cutoff = _utc_now() - timedelta(days=days)
        query = db_session.query(cls).filter(cls.timestamp >= cutoff)
        if greenhouse_id:
            query = query.filter(cls.greenhouse_id == greenhouse_id)
        if zone_id and zone_id != "all":
            query = query.filter(cls.zone_id == zone_id)
        return query.order_by(cls.timestamp.desc()).limit(limit).all()

    @classmethod
    def update_delivery(
        cls,
        db=None,
        rec_id: str = "",
        status: str = "sent",
        sent_to_core: bool = True,
        core_command_id: str = None,
        result: dict = None,
        *,
        session=None,
    ):
        db_session = db or session
        row = db_session.query(cls).filter(cls.id == rec_id).first()
        if not row:
            return None
        row.status = status
        row.sent_to_core = sent_to_core
        if core_command_id is not None:
            row.core_command_id = core_command_id
        if result is not None:
            row.result_json = json.dumps(result, ensure_ascii=False)
        try:
            payload = json.loads(row.payload_json or "{}")
        except ValueError:
            payload = {}
        payload["status"] = status
        payload["sent_to_core"] = sent_to_core
        if core_command_id is not None:
            payload["core_command_id"] = core_command_id
        row.payload_json = json.dumps(payload, ensure_ascii=False)
        db_session.commit()
        db_session.refresh(row)
        return row
