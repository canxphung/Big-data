from contextlib import asynccontextmanager
import logging
import os
import sys
from fastapi import FastAPI
import uvicorn

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
from config.config import API_HOST, API_PORT, API_RELOAD
from src.api.analytics_routes import router as analytics_router
from src.api.chat_routes import router as chat_router
from src.api.dependencies import get_greenhouse_service
from src.api.error_handler import add_exception_handlers
from src.api.recommendation_routes import router as recommendation_router
from src.api.sensor_routes import router as sensor_router
from src.core.catalog import get_catalog_version
from src.database import init_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    service = get_greenhouse_service()
    service.start()
    logger.info("Greenhouse AI Service started")
    try:
        yield
    finally:
        await service.stop()
        logger.info("Greenhouse AI Service stopped")


app = FastAPI(
    title="Greenhouse AI Service API",
    description="AI Service synchronized with 12-zone / 10-sensor Big Data Greenhouse Pipeline",
    version="1.1.0",
    lifespan=lifespan,
)

add_exception_handlers(app)

app.include_router(chat_router, prefix="/api/chat", tags=["chat"])
app.include_router(recommendation_router, prefix="/api/recommendation", tags=["recommendation"])
app.include_router(sensor_router, prefix="/api/sensors", tags=["sensors"])
app.include_router(analytics_router, prefix="/api/analytics", tags=["analytics"])


@app.get("/", tags=["health"])
async def root():
    return {
        "status": "online",
        "service": "Greenhouse AI Service",
        "catalog_version": get_catalog_version(),
    }


@app.get("/health", tags=["health"])
async def health_check():
    service = get_greenhouse_service()
    return {
        "status": "healthy" if service.is_running else "not running",
        "service": "Greenhouse AI Service",
        "catalog_version": get_catalog_version(),
        "stats": service.get_service_stats(),
    }


def start():
    uvicorn.run(
        "src.api.app:app",
        host=API_HOST,
        port=API_PORT,
        reload=API_RELOAD,
    )


if __name__ == "__main__":
    start()
