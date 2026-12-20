"""Kết nối Redis của các ứng dụng Spark: địa chỉ từ Config, TLS từ env `REDIS_SSL` (cùng tên biến với core).

`REDIS_SSL=true` dùng cho Redis dạng dịch vụ (Azure Managed Redis, Redis Cloud...): kiểm chứng chỉ bằng kho CA của hệ điều
hành và kiểm cả tên host. Để trống = Redis local trong compose, không TLS.
"""
import os
from typing import Any, Dict, Mapping, Optional

from common.cassandra_conf import env_flag


def connection_kwargs(cfg, env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Tham số cho `redis.Redis(...)`; `cfg` có redis_host, redis_port, redis_db, redis_password."""
    env = os.environ if env is None else env
    kwargs: Dict[str, Any] = {"host": cfg.redis_host, "port": cfg.redis_port, "db": cfg.redis_db,
                              "password": cfg.redis_password or None, "socket_timeout": 10}
    if env_flag(env, "REDIS_SSL", False):
        kwargs.update(ssl=True, ssl_cert_reqs="required", ssl_check_hostname=True)
    return kwargs


def connect(cfg, env: Optional[Mapping[str, str]] = None):
    import redis

    return redis.Redis(**connection_kwargs(cfg, env))
