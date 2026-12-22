"""SQLAlchemy database client supporting both PostgreSQL and SQLite."""
from contextlib import contextmanager
import logging
import os
from pathlib import Path
import sys
from sqlalchemy import create_engine, text
from sqlalchemy.orm import declarative_base, sessionmaker

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
from config.config import DATABASE_URL, SQL_ECHO

logger = logging.getLogger(__name__)

Base = declarative_base()


def _build_engine(database_url: str, echo: bool = False):
    url = database_url or "sqlite:///./data/ai_service.db"
    if url.startswith("sqlite"):
        # Ensure directory exists for file-backed SQLite
        if url.startswith("sqlite:///") and not url.endswith(":memory:"):
            db_file = Path(url.replace("sqlite:///", "", 1))
            if db_file.parent:
                db_file.parent.mkdir(parents=True, exist_ok=True)
        return create_engine(url, echo=echo, connect_args={"check_same_thread": False})
    return create_engine(url, echo=echo, pool_pre_ping=True)


engine = _build_engine(DATABASE_URL, echo=SQL_ECHO)
Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def reconfigure_engine(database_url: str, echo: bool = False):
    """Reconfigure engine and Session (primarily for isolated tests)."""
    global engine, Session
    engine.dispose()
    engine = _build_engine(database_url, echo=echo)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    return engine


def init_db() -> bool:
    """Create all database tables safely if they do not exist."""
    try:
        # Import ORM models so they register on Base.metadata
        from .sensor_data import SensorData  # noqa: F401
        from .irrigation_events import IrrigationEvent  # noqa: F401
        from .models_storage import ModelMetadata  # noqa: F401
        from .recommendations import RecommendationRecord  # noqa: F401

        Base.metadata.create_all(bind=engine)
        return True
    except Exception as exc:
        logger.warning(f"Database initialization skipped/failed: {exc}")
        return False


def check_db_connection() -> bool:
    """Check whether the configured database responds."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@contextmanager
def get_db_session():
    session = Session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
