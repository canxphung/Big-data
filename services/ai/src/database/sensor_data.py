from datetime import datetime, timezone
import uuid
from sqlalchemy import Column, DateTime, Float, String
from .db_client import Base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class SensorData(Base):
    """ORM model storing 10-sensor readings scoped by greenhouse_id and zone_id."""

    __tablename__ = "sensor_data"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    greenhouse_id = Column(String(16), nullable=False, default="gh01", index=True)
    zone_id = Column(String(16), nullable=True, default="z1", index=True)
    timestamp = Column(DateTime(timezone=True), default=_utc_now, index=True)

    # 10 canonical sensors (nullable to support partial / greenhouse-scoped updates)
    temperature = Column(Float, nullable=True)
    humidity = Column(Float, nullable=True)
    light = Column(Float, nullable=True)
    soil_moisture = Column(Float, nullable=True)
    co2 = Column(Float, nullable=True)
    soil_temperature = Column(Float, nullable=True)
    soil_ph = Column(Float, nullable=True)
    soil_ec = Column(Float, nullable=True)
    water_level = Column(Float, nullable=True)
    water_flow = Column(Float, nullable=True)

    source = Column(String(32), nullable=True, default="api")

    @property
    def light_level(self):
        return self.light

    @classmethod
    def create(
        cls,
        db=None,
        *,
        session=None,
        greenhouse_id: str = "gh01",
        zone_id: str = "z1",
        timestamp=None,
        temperature=None,
        humidity=None,
        light=None,
        light_level=None,
        soil_moisture=None,
        co2=None,
        soil_temperature=None,
        soil_ph=None,
        soil_ec=None,
        water_level=None,
        water_flow=None,
        source: str = "api",
    ):
        db_session = db or session
        if db_session is None:
            raise ValueError("Database session ('db' or 'session') is required")
        resolved_light = light if light is not None else light_level
        record = cls(
            greenhouse_id=greenhouse_id or "gh01",
            zone_id=zone_id,
            timestamp=timestamp or _utc_now(),
            temperature=temperature,
            humidity=humidity,
            light=resolved_light,
            soil_moisture=soil_moisture,
            co2=co2,
            soil_temperature=soil_temperature,
            soil_ph=soil_ph,
            soil_ec=soil_ec,
            water_level=water_level,
            water_flow=water_flow,
            source=source,
        )
        db_session.add(record)
        db_session.commit()
        db_session.refresh(record)
        return record

    def to_sensor_dict(self):
        return {
            "greenhouse_id": self.greenhouse_id,
            "zone_id": self.zone_id,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "temperature": self.temperature,
            "humidity": self.humidity,
            "light": self.light,
            "soil_moisture": self.soil_moisture,
            "co2": self.co2,
            "soil_temperature": self.soil_temperature,
            "soil_ph": self.soil_ph,
            "soil_ec": self.soil_ec,
            "water_level": self.water_level,
            "water_flow": self.water_flow,
            "source": self.source,
        }

    @classmethod
    def get_latest(cls, db=None, *, session=None, greenhouse_id=None, zone_id=None):
        db_session = db or session
        query = db_session.query(cls)
        if greenhouse_id:
            query = query.filter(cls.greenhouse_id == greenhouse_id)
        if zone_id:
            query = query.filter(cls.zone_id == zone_id)
        return query.order_by(cls.timestamp.desc()).first()

    @classmethod
    def get_data_in_range(
        cls,
        db=None,
        start_time=None,
        end_time=None,
        *,
        session=None,
        greenhouse_id=None,
        zone_id=None,
    ):
        db_session = db or session
        query = db_session.query(cls).filter(cls.timestamp.between(start_time, end_time))
        if greenhouse_id:
            query = query.filter(cls.greenhouse_id == greenhouse_id)
        if zone_id:
            query = query.filter(cls.zone_id == zone_id)
        return query.order_by(cls.timestamp).all()
