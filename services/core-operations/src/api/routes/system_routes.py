"""
Routes API cho quản lý hệ thống.
"""
import logging
import os
from typing import Dict, Any, Optional, List
from src.core.data.data_manager import DataManager
from fastapi import APIRouter, HTTPException, Query, Body, Path, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from datetime import datetime, timezone

from src.api.audit_auth import extract_verified_identity
from src.infrastructure import get_service_factory
from src.infrastructure.config.system_config import SystemConfigManager
from src.infrastructure.dependencies import handle_exceptions
from src.infrastructure.exceptions import ValidationError, ConfigurationError
from src.infrastructure.monitoring.performance_monitor import PerformanceMonitor
from src.infrastructure.telegram_runtime import TelegramTestError
# Khởi tạo logger
logger = logging.getLogger(__name__)

# Tạo router
router = APIRouter()

# Models for request bodies
class ConfigUpdate(BaseModel):
    path: str = Field(..., description="Đường dẫn cấu hình (ví dụ: 'irrigation.auto.enabled')")
    value: Any = Field(..., description="Giá trị mới")

class BulkConfigUpdate(BaseModel):
    updates: List[ConfigUpdate] = Field(..., description="Danh sách các cập nhật cấu hình")


class TelegramTestRequest(BaseModel):
    """Không nhận token, URL, chat_id hay nội dung tùy ý từ request."""
    model_config = ConfigDict(extra="forbid")


def _touches_telegram(path: Optional[str]) -> bool:
    if path is None:
        return True
    return path == "notifications" or path.startswith("notifications.telegram")

@router.get("/config", summary="Lấy cấu hình hệ thống")
@handle_exceptions
async def get_system_config(
    path: Optional[str] = Query(None, description="Đường dẫn cấu hình cụ thể (nếu không cung cấp sẽ trả về toàn bộ)")
):
    """
    Lấy cấu hình hệ thống.
    
    Nếu không cung cấp đường dẫn, endpoint sẽ trả về toàn bộ cấu hình.
    Nếu cung cấp đường dẫn, chỉ trả về giá trị tại đường dẫn đó.
    """
    config_manager = SystemConfigManager()
    
    if path:
        value = config_manager.get(path)
        if value is None:
            raise ValidationError(
                message=f"Configuration path '{path}' not found",
                field="path"
            )
        return {
            "path": path,
            "value": value
        }
    else:
        return config_manager.get_config()

@router.put("/config", summary="Cập nhật cấu hình hệ thống")
@handle_exceptions
async def update_system_config(update: ConfigUpdate):
    """
    Cập nhật một giá trị cấu hình hệ thống.
    """
    config_manager = SystemConfigManager()
    
    try:
        success = config_manager.set(update.path, update.value)
        
        if not success:
            raise ConfigurationError(
                message=f"Failed to update configuration at '{update.path}'",
                details={"path": update.path, "value": update.value}
            )
        if _touches_telegram(update.path):
            get_service_factory().sync_telegram_runtime()
            
        return {
            "success": True,
            "message": f"Configuration updated at '{update.path}'",
            "path": update.path,
            "value": update.value
        }
    except (ConfigurationError, ValidationError) as e:
        raise e
    except Exception as e:
        raise ConfigurationError(
            message=str(e),
            details={"path": update.path, "value": update.value}
        )

@router.put("/config/bulk", summary="Cập nhật nhiều cấu hình hệ thống")
@handle_exceptions
async def bulk_update_system_config(updates: BulkConfigUpdate):
    """
    Cập nhật nhiều giá trị cấu hình hệ thống cùng một lúc.
    """
    config_manager = SystemConfigManager()
    
    try:
        # Chuyển đổi thành dict {path: value}
        updates_dict = {update.path: update.value for update in updates.updates}
        
        success = config_manager.update(updates_dict)
        
        if not success:
            raise ConfigurationError(
                message="Failed to update some configuration values",
                details={"updates": updates_dict}
            )
        if any(_touches_telegram(path) for path in updates_dict):
            get_service_factory().sync_telegram_runtime()
            
        return {
            "success": True,
            "message": f"Updated {len(updates.updates)} configuration values",
            "updated_paths": list(updates_dict.keys())
        }
    except (ConfigurationError, ValidationError) as e:
        raise e
    except Exception as e:
        raise ConfigurationError(
            message=str(e),
            details={"updates": updates.updates}
        )

@router.post("/config/reset", summary="Đặt lại cấu hình hệ thống")
@handle_exceptions
async def reset_system_config(
    path: Optional[str] = Query(None, description="Đường dẫn cấu hình cụ thể cần đặt lại (nếu không cung cấp sẽ đặt lại toàn bộ)")
):
    """
    Đặt lại cấu hình hệ thống về giá trị mặc định.
    
    Nếu không cung cấp đường dẫn, sẽ đặt lại toàn bộ cấu hình.
    Nếu cung cấp đường dẫn, chỉ đặt lại giá trị tại đường dẫn đó.
    """
    config_manager = SystemConfigManager()
    
    success = config_manager.reset(path)
    
    if not success:
        message = f"Failed to reset configuration at '{path}'" if path else "Failed to reset configuration"
        raise ConfigurationError(message=message)
    if _touches_telegram(path):
        get_service_factory().sync_telegram_runtime()
        
    message = f"Configuration reset at '{path}'" if path else "Configuration reset to defaults"
    return {
        "success": True,
        "message": message
    }

@router.get("/info", summary="Lấy thông tin hệ thống")
async def get_system_info():
    """
    Lấy thông tin chung về hệ thống, gồm phiên bản, môi trường, và các thống kê khác.
    """
    config_manager = SystemConfigManager()
    system_config = config_manager.get("system", {})
    
    return {
        "name": system_config.get("name", "Core Operations Service"),
        "version": system_config.get("version", "0.1.0"),
        "environment": system_config.get("environment", "development"),
        "uptime": "Unknown",  # Sẽ triển khai sau
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "build_date": os.getenv("BUILD_DATE", "unknown"),
        "commit_hash": os.getenv("COMMIT_HASH", "unknown")
    }
@router.get("/metrics", summary="Lấy metrics hiệu suất")
async def get_performance_metrics():
    """Lấy metrics về hiệu suất hệ thống."""
    
    monitor = PerformanceMonitor()
    metrics = monitor.get_metrics()
    
    # Thêm thông tin từ DataManager
    data_manager = DataManager()
    if hasattr(data_manager, 'get_collection_stats'):
        metrics["data_collection"] = data_manager.get_collection_stats()
    
    return metrics


@router.get("/notifications/telegram/status", summary="Trạng thái sẵn sàng của thông báo Telegram")
def get_telegram_notification_status():
    """Chỉ trả cờ sẵn sàng và danh sách enum; không trả token, chat_id, ánh xạ hay secret."""
    return get_service_factory().get_telegram_runtime().status()


@router.post("/notifications/telegram/test", summary="Gửi tin nhắn kiểm thử Telegram")
def send_telegram_test_notification(request: Request, body: Optional[TelegramTestRequest] = Body(None)):
    """Gửi nội dung kiểm thử cố định (kể cả khi thông báo tự động đang tắt).

    Đích: nhóm vận hành `TELEGRAM_CHAT_ID` nếu có; nếu không, các chat mà chính người bấm đã liên kết
    (danh tính lấy từ JWT/gateway đã xác minh, không nhận chat_id từ request).
    Qua gateway, method POST yêu cầu quyền ghi (CORE_WRITE_ROLES: mặc định admin,manager).
    """
    _ = body
    identity = extract_verified_identity(request.headers)
    user_id = identity.user_id if identity is not None else None
    try:
        return get_service_factory().get_telegram_runtime().send_test_message(user_id=user_id)
    except TelegramTestError as exc:
        headers = {"Retry-After": str(exc.retry_after_s)} if exc.retry_after_s is not None else None
        content = {
            "success": False,
            "error_code": exc.code,
            "message": exc.message,
            "detail": exc.message,
        }
        if exc.retry_after_s is not None:
            content["retry_after_s"] = exc.retry_after_s
        return JSONResponse(status_code=exc.status_code, content=content, headers=headers)