"""Kiểm tra Redis đang cấu hình dùng được cho hệ thống (make cloud-check).

    python -m src.infrastructure.database.redis_check

Ngoài đăng nhập/TLS, kiểm thêm script Lua chạm nhiều khóa: lệnh bơm, phản hồi và lịch tưới dùng loại này. Redis dạng dịch vụ
chia shard (Azure Managed Redis với chính sách OSSCluster hoặc EnterpriseCluster) từ chối chúng bằng CROSSSLOT; phải tạo với
chính sách NoCluster.
"""
import sys

import redis

from .connections import init_redis_connection

# Hai khóa thuộc hai slot khác nhau của Redis Cluster. Script chỉ đọc.
_KEYS = ("cloud-check:a", "cloud-check:b")


def check(client) -> None:
    client.eval("return redis.call('EXISTS', KEYS[1]) + redis.call('EXISTS', KEYS[2])", 2, *_KEYS)


def main() -> int:
    try:
        check(init_redis_connection().redis)
    except (redis.RedisError, OSError, ValueError) as exc:
        print(f"Redis chưa dùng được: {exc}", file=sys.stderr)
        if "CROSSSLOT" in str(exc).upper():
            print("Redis đang chia shard; tạo lại với chính sách NoCluster", file=sys.stderr)
        return 1
    print("Redis: đăng nhập, TLS và script nhiều khóa đều được")
    return 0


if __name__ == "__main__":
    sys.exit(main())
