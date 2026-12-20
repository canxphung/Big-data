"""
Thiết lập kết nối Redis (kho tài liệu và dữ liệu mới nhất của Big Data).
"""
import os
import logging

from src.adapters.bigdata.cassandra_security import env_flag

from .redis_client import RedisClient

# Khởi tạo logger
logger = logging.getLogger(__name__)

# Biến toàn cục lưu trữ kết nối
redis_client = None

async def init_database_connections():
    """Khởi tạo tất cả các kết nối database."""
    global redis_client

    # Khởi tạo kết nối Redis
    redis_client = init_redis_connection()

    logger.info("Database initialization completed")

def init_redis_connection():
    """Khởi tạo kết nối Redis."""
    try:
        host = os.getenv("REDIS_HOST", "localhost")
        port = int(os.getenv("REDIS_PORT", 6379))
        db = int(os.getenv("REDIS_DB", 0))
        password = os.getenv("REDIS_PASSWORD", None)
        use_ssl = env_flag(os.environ, "REDIS_SSL", False)

        client = RedisClient(
            host=host,
            port=port,
            db=db,
            password=password,
            use_ssl=use_ssl
        )

        logger.info(f"Redis connection established: {host}:{port}")
        return client

    except Exception as e:
        logger.error(f"Failed to connect to Redis: {str(e)}")
        raise

def get_redis_client():
    """Trả về instance Redis client đã được khởi tạo."""
    global redis_client
    if redis_client is None:
        # Nếu chưa được khởi tạo, thử khởi tạo
        redis_client = init_redis_connection()
    return redis_client
