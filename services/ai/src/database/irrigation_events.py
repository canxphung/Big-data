from datetime import datetime, timezone
import uuid
from sqlalchemy import Column, DateTime, Float, String
from .db_client import Base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class IrrigationEvent(Base):
    """ORM model storing irrigation events scoped by greenhouse_id and zone_id."""

    __tablename__ = "irrigation_events"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    greenhouse_id = Column(String(16), nullable=False, default="gh01", index=True)
    zone_id = Column(String(16), nullable=True, default="z1", index=True)
    start_time = Column(DateTime(timezone=True), default=_utc_now, index=True)
    duration_minutes = Column(Float, nullable=False)
    water_liters = Column(Float, nullable=True)
    trigger_type = Column(String(64), nullable=False)
    soil_moisture_before = Column(Float, nullable=True)
    soil_moisture_after = Column(Float, nullable=True)
    recommendation_source = Column(String(64), nullable=True)

    @classmethod
    def create(
        cls,
        db=None,
        duration_minutes=0.0,
        trigger_type="automatic",
        soil_moisture_before=None,
        soil_moisture_after=None,
        recommendation_source=None,
        *,
        session=None,
        greenhouse_id: str = "gh01",
        zone_id: str = "z1",
        water_liters=None,
        start_time=None,
    ):
        db_session = db or session
        if db_session is None:
            raise ValueError("Database session ('db' or 'session') is required")
        irrigation_event = cls(
            greenhouse_id=greenhouse_id or "gh01",
            zone_id=zone_id,
            start_time=start_time or _utc_now(),
            duration_minutes=float(duration_minutes),
            water_liters=float(water_liters) if water_liters is not None else None,
            trigger_type=trigger_type,
            soil_moisture_before=float(soil_moisture_before) if soil_moisture_before is not None else None,
            soil_moisture_after=float(soil_moisture_after) if soil_moisture_after is not None else None,
            recommendation_source=recommendation_source,
        )
        db_session.add(irrigation_event)
        db_session.commit()
        db_session.refresh(irrigation_event)
        return irrigation_event

    @classmethod
    def update_moisture(cls, db=None, event_id=None, soil_moisture_after=None, *, session=None):
        db_session = db or session
        event = db_session.query(cls).filter(cls.id == event_id).first()
        if event:
            if soil_moisture_after is not None:
                event.soil_moisture_after = float(soil_moisture_after)
            db_session.commit()
            db_session.refresh(event)
        return event

    @classmethod
    def get_recent_events(cls, db=None, limit=10, *, session=None, greenhouse_id=None, zone_id=None):
        db_session = db or session
        query = db_session.query(cls)
        if greenhouse_id:
            query = query.filter(cls.greenhouse_id == greenhouse_id)
        if zone_id:
            query = query.filter(cls.zone_id == zone_id)
        return query.order_by(cls.start_time.desc()).limit(limit).all()
