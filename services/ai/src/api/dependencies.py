# src/api/dependencies.py
"""
Module quản lý dependencies chung cho API.
Giải quyết vấn đề circular import bằng cách tập trung dependencies.
"""
from src.core.greenhouse_ai_service import GreenhouseAIService

_greenhouse_service = None


def get_greenhouse_service() -> GreenhouseAIService:
    """Lấy instance singleton của GreenhouseAIService."""
    global _greenhouse_service
    if _greenhouse_service is None:
        import config.config as app_config
        _greenhouse_service = GreenhouseAIService(config=app_config)
    return _greenhouse_service


def reset_greenhouse_service() -> None:
    """Reset singleton instance (dùng cho test)."""
    global _greenhouse_service
    _greenhouse_service = None


def get_service() -> GreenhouseAIService:
    """Dependency function cho FastAPI."""
    return get_greenhouse_service()
