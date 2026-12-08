"""
Điểm vào chính của ứng dụng Core Operations Service.
"""
import uvicorn
import os
import logging
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone
from dotenv import load_dotenv
from fastapi import FastAPI, Depends, HTTPException, status, Request
# IMPORTANT: Comment out or remove this import to avoid conflicts
# from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from contextlib import asynccontextmanager

# Import our custom CORS middleware
from src.infrastructure.middlewares.cors_middleware import GatewayAwareCORSMiddleware

from src.api.routes import register_routes
from src.infrastructure.logging import setup_logging
from src.infrastructure import get_service_factory
from src.core.data import DataManager
from src.core.control import IrrigationManager
from src.infrastructure.database.connections import init_database_connections
from fastapi import FastAPI
from src.infrastructure.middlewares.cors_middleware import GatewayAwareCORSMiddleware

# Tải biến môi trường từ .env
load_dotenv()

# Thiết lập logging
setup_logging()
logger = logging.getLogger(__name__)

# Đọc thông tin phiên bản từ biến môi trường
VERSION = os.getenv("API_VERSION", "0.1.0")
ENV = os.getenv("ENVIRONMENT", "development")

# Tạo lifespan context manager thay thế cho on_event
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Xử lý vòng đời của ứng dụng (startup và shutdown)."""
    # Startup
    logger.info("Application starting up")
    
    # Khởi tạo các kết nối database (đợi cho nó hoàn thành)
    await init_database_connections()
    
    # Khởi tạo tất cả các service
    factory = get_service_factory()
    factory.init_all_services()
    
    # Chuẩn bị nguồn dữ liệu: legacy tạo feed Adafruit, Big Data không chạm cloud.
    # Cài đặt do factory chọn theo DATA_SOURCE nên lifecycle không rẽ nhánh theo mode.
    factory.initialize_data_plane()
    
    # QUAN TRỌNG: Đăng ký routes sau khi các kết nối đã được khởi tạo
    register_routes(app)

    # Big Data + Kafka: luồng nền ghi trạng thái bơm và kết quả lệnh vào Redis (ADR-0002).
    factory.start_actuator_feedback()
    
    # Khởi tạo DataManager và bắt đầu thu thập dữ liệu ngầm
    data_manager = DataManager()
    # Lấy interval từ cấu hình mới
    collection_interval = factory.get_config_loader().get_interval('sensor_data', 180)
    data_manager.start_background_collection(interval=collection_interval)
    logger.info(f"Started optimized background collection (interval: {collection_interval}s)")
    
    # Log performance config
    logger.info("Performance optimizations enabled:")
    logger.info("- Cache-first strategy: ENABLED")
    logger.info("- Rate limiting: 30s minimum between Adafruit calls")
    logger.info("- Stale-while-revalidate: ENABLED")
    
    # yield
    
    # Khởi động hệ thống tưới
    try:
        irrigation_manager = IrrigationManager()
        result = irrigation_manager.start_system()
        
        if result["success"]:
            logger.info("Irrigation system started successfully")
        else:
            logger.warning(f"Irrigation system started with warnings: {result}")
    except Exception as e:
        logger.error(f"Error starting irrigation system: {str(e)}")
    
    # Tiếp tục xử lý request    
    yield
    
    # Shutdown
    logger.info("Application shutting down")
    get_service_factory().stop_actuator_feedback()
    
    # Dừng thu thập dữ liệu ngầm
    data_manager = DataManager()
    data_manager.stop_background_collection()
    logger.info("Stopped background data collection")
    
    # Dừng hệ thống tưới
    try:
        irrigation_manager = IrrigationManager()
        result = irrigation_manager.stop_system()
        
        if result["success"]:
            logger.info("Irrigation system stopped successfully")
        else:
            logger.warning(f"Irrigation system stopped with warnings: {result}")
    except Exception as e:
        logger.error(f"Error stopping irrigation system: {str(e)}")

# app = FastAPI()
# app.add_middleware(GatewayAwareCORSMiddleware)
# Tạo ứng dụng FastAPI với metadata chi tiết hơn
app = FastAPI(
    title="Core Operations Service",
    description="""
    Microservice để thu thập dữ liệu cảm biến và điều khiển hệ thống tưới tự động.
    
    ## Tính năng chính
    
    * Thu thập dữ liệu từ các cảm biến (ánh sáng, nhiệt độ, độ ẩm, độ ẩm đất)
    * Phân tích môi trường và đưa ra khuyến nghị tưới
    * Điều khiển máy bơm nước (thủ công, theo lịch, tự động)
    * Lập lịch tưới theo thời gian
    * Hệ thống ra quyết định tự động dựa trên phân tích dữ liệu
    
    ## Thiết bị hỗ trợ
    
    * Cảm biến ánh sáng
    * Cảm biến nhiệt độ-độ ẩm DHT20
    * Cảm biến độ ẩm đất
    * Máy bơm nước
    
    ## Lưu trữ dữ liệu
    
    * Redis (cache và dữ liệu tạm thời)
    * Firebase (lưu trữ dài hạn)
    
    ## Tích hợp
    
    * Dữ liệu từ cảm biến được lấy từ Adafruit IO
    * Điều khiển máy bơm qua Adafruit IO
    """,
    version=VERSION,
    contact={
        "name": "Your Name",
        "email": "your.email@example.com",
    },
    license_info={
        "name": "MIT",
    },
    docs_url=None,  # Tắt docs mặc định để tùy chỉnh
    redoc_url=None,  # Tắt redoc mặc định
    lifespan=lifespan,  # Thêm lifespan context manager
)

# REMOVED: Default CORS middleware

# ADDED: Custom CORS middleware that's aware of the API Gateway
app.add_middleware(
    GatewayAwareCORSMiddleware,
    allow_origins=["*"],  # Trong môi trường production, chỉ định rõ các origin được phép
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"],
    allow_headers=["Authorization", "Content-Type", "Accept", "X-CSRF-Token", "X-Requested-With", "Origin", "X-Request-ID"],
    expose_headers=["X-Request-ID", "X-Proxied-By"]
)

# Tùy chỉnh OpenAPI schema
def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    
    openapi_schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    
    # Thêm thông tin phiên bản
    openapi_schema["info"]["x-api-version"] = VERSION
    openapi_schema["info"]["x-environment"] = ENV
    
    # Thêm tags để nhóm các API
    openapi_schema["tags"] = [
        {
            "name": "sensors",
            "description": "Endpoints liên quan đến dữ liệu cảm biến và phân tích môi trường"
        },
        {
            "name": "control",
            "description": "Endpoints liên quan đến điều khiển hệ thống tưới"
        },
        {
            "name": "system",
            "description": "Endpoints liên quan đến trạng thái và quản lý hệ thống"
        }
    ]
    
    app.openapi_schema = openapi_schema
    return app.openapi_schema

app.openapi = custom_openapi

# Tùy chỉnh trang docs
@app.get("/docs", include_in_schema=False)
async def custom_swagger_ui_html():
    return get_swagger_ui_html(
        openapi_url=app.openapi_url,
        title=f"{app.title} - API Documentation",
        swagger_js_url="https://cdn.jsdelivr.net/npm/swagger-ui-dist@4/swagger-ui-bundle.js",
        swagger_css_url="https://cdn.jsdelivr.net/npm/swagger-ui-dist@4/swagger-ui.css",
    )

# NEW: Add debug endpoint for CORS testing
@app.get("/debug/headers", tags=["debug"])
async def debug_headers(request: Request):
    """Debug endpoint that returns all request headers."""
    return {
        "request_headers": dict(request.headers),
        "cors_handled_by_gateway": request.headers.get("X-Backend-CORS-Handled") == "true",
        "origin": request.headers.get("origin", "No origin header")
    }

# Tạo route thông tin phiên bản
@app.get("/version", tags=["system"])
async def get_version():
    """Lấy thông tin phiên bản của API."""
    return {
        "version": VERSION,
        "environment": ENV,
        "build_date": os.getenv("BUILD_DATE", "unknown"),
        "commit_hash": os.getenv("COMMIT_HASH", "unknown")
    }

# Tạo route chính
@app.get("/", tags=["system"])
async def root():
    """Route chính."""
    return {
        "service": "Core Operations Service",
        "status": "running",
        "version": VERSION,
        "docs": "/docs",
        "health": "/health"
    }

@app.get("/health/live", tags=["system"])
async def liveness():
    """Liveness: tiến trình còn phục vụ request. Không kiểm tra dependency."""
    return {"status": "alive", "timestamp": datetime.now(timezone.utc).isoformat(), "version": VERSION}


@app.get("/health", tags=["system"])
@app.get("/health/ready", tags=["system"])
def health_check():
    """Readiness theo mode: Big Data kiểm tra Redis, legacy kiểm tra thêm Adafruit.

    Hàm thường (không async): FastAPI chạy nó trong threadpool. Các lời gọi Redis bên dưới là đồng bộ; để trong
    `async def` thì lúc Redis tắt mỗi lần healthcheck của Docker (10 s) khóa event loop nhiều giây và mọi request
    khác treo theo (fault matrix F6).

    Trả 503 khi dependency bắt buộc lỗi; thiếu dữ liệu đo chỉ là cảnh báo ở Big Data
    (pipeline có thể chưa phát), nhưng bắt buộc có dữ liệu ở legacy như trước.
    """
    try:
        factory = get_service_factory()
        dependencies = factory.check_dependencies()
        data_source = dependencies["data_source"]

        data_manager = DataManager()
        latest_readings = data_manager.get_latest_readings()
        irrigation_manager = IrrigationManager()
        system_status = irrigation_manager.get_system_status()

        health_status = {
            "status": "healthy",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "version": VERSION,
            "data_source": data_source,
            "sensors": {
                "available": len(latest_readings),
                "status": "ok" if len(latest_readings) > 0 else "warning"
            },
            "irrigation": {
                "pump_status": system_status["pump"]["is_on"],
                "auto_irrigation": system_status["auto_irrigation"]["enabled"],
                "schedules_count": system_status["scheduler"]["schedules_count"]
            },
            "connections": {
                "data_source": data_source,
                **dependencies["connections"],
            },
        }

        needs_readings = data_source != "bigdata" and not latest_readings
        if not dependencies["ready"] or needs_readings:
            health_status["status"] = "unhealthy"
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content=health_status
            )
            
        return health_status
        
    except Exception as e:
        logger.error(f"Health check failed: {str(e)}")
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "status": "unhealthy",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "error": str(e)
            }
        )

if __name__ == "__main__":
    host = os.getenv("API_HOST", "0.0.0.0")
    port = int(os.getenv("API_PORT", 8000))
    
    logger.info(f"Starting server at http://{host}:{port}")
    uvicorn.run(
        "main:app",
        host=host,
        port=port,
        reload=True  # Bật tính năng tự động tải lại (development only)
    )
