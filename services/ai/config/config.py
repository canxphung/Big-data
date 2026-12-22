import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
env_path = BASE_DIR / ".env"
load_dotenv(env_path)

# Database configuration (fallback to SQLite for local/test runs)
DATABASE_URL = os.getenv("DATABASE_URL") or f"sqlite:///{(BASE_DIR / 'data' / 'ai_service.db').as_posix()}"
SQL_ECHO = os.getenv("SQL_ECHO", "false").lower() == "true"

# AI api configuration
AI_API_URL = os.getenv("AI_API_URL", "http://localhost:8080")

# Model and cache storage
MODEL_STORAGE_PATH = os.getenv("MODEL_STORAGE_PATH") or str(BASE_DIR / "data" / "models")
CACHE_STORAGE_PATH = os.getenv("CACHE_STORAGE_PATH") or str(BASE_DIR / "data" / "cache")

# Sensor catalog & plant profiles
SENSOR_CATALOG_PATH = os.getenv("SENSOR_CATALOG_PATH", "")
PLANT_PROFILES_PATH = os.getenv("PLANT_PROFILES_PATH") or str(BASE_DIR / "config" / "plant_profiles.json")

# API configuration
API_HOST = os.getenv("API_HOST", "0.0.0.0")
API_PORT = int(os.getenv("API_PORT", "8080"))
API_RELOAD = os.getenv("API_RELOAD", "false").lower() == "true"

# Core Operations integration
CORE_OPS_API_URL = os.getenv("CORE_OPS_API_URL") or "http://localhost:8001"
CORE_OPS_API_KEY = os.getenv("CORE_OPS_API_KEY", "")

# Core Operations Redis
CORE_OPS_REDIS_HOST = os.getenv("CORE_OPS_REDIS_HOST") or "localhost"
CORE_OPS_REDIS_PORT = int(os.getenv("CORE_OPS_REDIS_PORT") or "6379")
CORE_OPS_REDIS_DB = int(os.getenv("CORE_OPS_REDIS_DB") or "0")
CORE_OPS_REDIS_PASSWORD = os.getenv("CORE_OPS_REDIS_PASSWORD", "")

# Topology & hydraulic defaults
DEFAULT_GREENHOUSE_ID = os.getenv("DEFAULT_GREENHOUSE_ID", "gh01")
DEFAULT_ZONE_ID = os.getenv("DEFAULT_ZONE_ID", "z1")
NOMINAL_FLOW_L_MIN = float(os.getenv("NOMINAL_FLOW_L_MIN", "8.0"))

# Resource optimization
RESOURCE_OPTIMIZATION = {
    "min_water_saving_percent": float(os.getenv("MIN_WATER_SAVING_PERCENT", "10")),
    "preferred_times": [t.strip() for t in os.getenv("PREFERRED_IRRIGATION_TIMES", "06:00,18:00").split(",") if t.strip()],
    "avoid_times": [t.strip() for t in os.getenv("AVOID_IRRIGATION_TIMES", "12:00,13:00").split(",") if t.strip()],
}

# Gemini / LLM configuration (disabled automatically when empty)
GOOGLE_API_KEY = (os.getenv("GOOGLE_API_KEY") or "").strip()
CONFIDENCE_THRESHOLD = float(os.getenv("CONFIDENCE_THRESHOLD", "0.7"))

# Default irrigation duration (minutes)
DEFAULT_IRRIGATION_DURATION = int(os.getenv("DEFAULT_IRRIGATION_DURATION", "10"))
