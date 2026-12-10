"""Đăng nhập và TLS cho session Cassandra của core, đọc từ env (cùng tên biến với phía Spark).

- `CASSANDRA_USERNAME`/`CASSANDRA_PASSWORD`: PasswordAuthenticator; phải đặt cả hai hoặc bỏ trống cả hai.
- `CASSANDRA_SSL`: `true` để mã hóa kết nối và kiểm chứng chỉ của server (luôn CERT_REQUIRED, không có chế độ bỏ kiểm).
- `CASSANDRA_SSL_CA_FILE`: file PEM chứa CA của cluster; trống thì dùng kho CA của hệ điều hành.
- `CASSANDRA_SSL_CHECK_HOSTNAME` (mặc định `true`): kiểm chứng chỉ khớp địa chỉ đang kết nối. Driver phân giải
  `CASSANDRA_HOST` thành IP và nối các node khác bằng IP lấy từ system.peers, nên thứ được kiểm luôn là IP: chứng chỉ
  phải có IP của mọi node trong SAN. Nhà cung cấp chỉ cấp chứng chỉ theo tên thì đặt `false` (vẫn kiểm CA).

Để trống tất cả (mặc định) thì không đổi gì so với Cassandra local trong compose.
"""
import os
import ssl
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

_TRUE = ("1", "true", "yes", "on")
_FALSE = ("0", "false", "no", "off")


def env_flag(env: Mapping[str, str], name: str, default: bool) -> bool:
    """Cờ true/false. Giá trị lạ là lỗi cấu hình: không đoán, để TLS không bị tắt vì gõ nhầm."""
    raw = (env.get(name) or "").strip().lower()
    if not raw:
        return default
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise ValueError(f"{name} phải là true hoặc false, nhận {env.get(name)!r}")


def cluster_security_options(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Tham số thêm cho `cassandra.cluster.Cluster(...)`: `auth_provider`, `ssl_context` (chỉ khi được bật).

    Cấu hình sai thì ValueError/FileNotFoundError, không bao giờ âm thầm rơi về plaintext.
    """
    env = os.environ if env is None else env
    username, password = env.get("CASSANDRA_USERNAME") or "", env.get("CASSANDRA_PASSWORD") or ""
    if bool(username) != bool(password):
        raise ValueError("Cần đặt cả CASSANDRA_USERNAME lẫn CASSANDRA_PASSWORD, hoặc bỏ trống cả hai")
    use_ssl = env_flag(env, "CASSANDRA_SSL", False)
    ca_file = env.get("CASSANDRA_SSL_CA_FILE") or ""
    check_hostname = env_flag(env, "CASSANDRA_SSL_CHECK_HOSTNAME", True)
    if ca_file and not use_ssl:
        # Có CA mà quên bật TLS thì mật khẩu sẽ đi bằng plaintext: báo lỗi thay vì chạy tiếp.
        raise ValueError("CASSANDRA_SSL_CA_FILE chỉ dùng được khi CASSANDRA_SSL=true")
    if ca_file and not Path(ca_file).is_file():
        raise FileNotFoundError(f"CASSANDRA_SSL_CA_FILE={ca_file} không tồn tại")

    options: Dict[str, Any] = {}
    if username:
        from cassandra.auth import PlainTextAuthProvider  # import muộn: test không cần driver này

        options["auth_provider"] = PlainTextAuthProvider(username=username, password=password)
    if use_ssl:
        context = ssl.create_default_context(cafile=ca_file or None)  # CERT_REQUIRED, TLS ≥ 1.2
        context.check_hostname = check_hostname
        options["ssl_context"] = context
    return options


def describe(options: Mapping[str, Any]) -> str:
    """Mô tả ngắn để log, không chứa thông tin đăng nhập."""
    parts = ["auth" if "auth_provider" in options else "không auth"]
    context = options.get("ssl_context")
    if context is None:
        parts.append("không TLS")
    else:
        parts.append("TLS" + (" + kiểm hostname" if context.check_hostname else ""))
    return ", ".join(parts)
