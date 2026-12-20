"""Đăng nhập và TLS cho client Kafka của core, đọc từ env (cùng tên biến với cầu nối MQTT và Spark).

- `KAFKA_SECURITY_PROTOCOL`: `SASL_SSL` cho Kafka dạng dịch vụ (Azure Event Hubs, Confluent Cloud...).
- `KAFKA_SASL_MECHANISM`, `KAFKA_SASL_USERNAME`, `KAFKA_SASL_PASSWORD`.

Để trống tất cả (mặc định) thì không đổi gì so với Kafka local trong compose. Cấu hình thiếu hoặc mâu thuẫn thì
ValueError, không bao giờ âm thầm rơi về plaintext.
"""
import os
from typing import Any, Dict, Mapping, Optional


def client_security_options(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Tham số thêm cho `confluent_kafka.Producer/Consumer`."""
    env = os.environ if env is None else env
    protocol = (env.get("KAFKA_SECURITY_PROTOCOL") or "").strip().upper()
    mechanism = (env.get("KAFKA_SASL_MECHANISM") or "").strip().upper()
    username, password = env.get("KAFKA_SASL_USERNAME") or "", env.get("KAFKA_SASL_PASSWORD") or ""
    if protocol.startswith("SASL_"):
        if not (mechanism and username and password):
            raise ValueError("KAFKA_SECURITY_PROTOCOL=SASL_* cần đủ KAFKA_SASL_MECHANISM, _USERNAME và _PASSWORD")
    elif mechanism or username or password:
        raise ValueError("KAFKA_SASL_* chỉ dùng được khi KAFKA_SECURITY_PROTOCOL là SASL_SSL hoặc SASL_PLAINTEXT")
    if not protocol:
        return {}
    # Broker dạng dịch vụ đóng kết nối rảnh (Azure: sau 240 s): giữ kết nối sống, làm mới metadata sớm hơn.
    options: Dict[str, Any] = {"security.protocol": protocol, "socket.keepalive.enable": True,
                               "metadata.max.age.ms": 180_000}
    if mechanism:
        options.update({"sasl.mechanism": mechanism, "sasl.username": username, "sasl.password": password})
    return options
