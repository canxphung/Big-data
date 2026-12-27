"""
Định nghĩa các dependency cho FastAPI.
"""
import inspect
import logging
import threading
from fastapi import Request, HTTPException, status
from typing import Dict, Any, Callable
import functools

from src.infrastructure.exceptions import BaseServiceException, service_exception_handler
from src.infrastructure import get_service_factory as factory_getter
from src.adapters.cloud.actuators.water_pump import WaterPumpController
from src.core.control import IrrigationManager

logger = logging.getLogger(__name__)

async def get_service_factory(request: Request) -> Any:
    """
    Dependency để lấy ServiceFactory.
    
    Args:
        request: FastAPI request
        
    Returns:
        ServiceFactory instance
    """
    return factory_getter()

async def get_irrigation_manager(request: Request) -> IrrigationManager:
    """
    Dependency để lấy IrrigationManager.
    
    Args:
        request: FastAPI request
        
    Returns:
        IrrigationManager instance
    """
    return IrrigationManager()

async def get_water_pump_controller(request: Request) -> WaterPumpController:
    """
    Dependency để lấy WaterPumpController.
    
    Args:
        request: FastAPI request
        
    Returns:
        WaterPumpController instance
    """
    return WaterPumpController()

_write_lock = threading.Lock()


def serialized(func: Callable) -> Callable:
    """Các route ghi (bơm, lịch tưới, tưới tự động) chạy lần lượt, mỗi lúc một yêu cầu.

    Route thường chạy trong threadpool nên hai yêu cầu có thể vào cùng lúc, trong khi danh sách lịch và các cờ
    "đang chạy" là object dùng chung, đọc rồi ghi không nguyên tử. Đặt dưới `handle_exceptions`.
    """
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        with _write_lock:
            return func(*args, **kwargs)
    return wrapper


def handle_exceptions(func: Callable) -> Callable:
    """
    Decorator để xử lý exception từ service.

    Chỉ nhận hàm thường: các service gọi Redis/Kafka kiểu đồng bộ, đặt trong `async def` thì một lời gọi chậm chặn
    event loop, tức chặn mọi API khác. Hàm thường được FastAPI chạy trong threadpool.
    
    Args:
        func: Function cần wrap
        
    Returns:
        Function đã được wrap
    """
    if inspect.iscoroutinefunction(func):
        raise TypeError(f"{func.__name__}: dùng def, không dùng async def (service bên dưới là I/O đồng bộ)")

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except BaseServiceException as exc:
            logger.error(f"Service exception: {exc.message}", exc_info=True)
            raise service_exception_handler(exc)
        except HTTPException:
            # Nếu đã là HTTP exception, chuyển tiếp
            raise
        except Exception as exc:
            logger.error(f"Unexpected error: {str(exc)}", exc_info=True)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "message": "An unexpected error occurred",
                    "error": str(exc)
                }
            )
            
    return wrapper