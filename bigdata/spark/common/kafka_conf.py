"""Option kết nối Kafka của Spark (địa chỉ, SASL/TLS) từ env, dùng chung cho mọi source/sink và công cụ verify.

Cùng tên biến với cầu nối MQTT và core (để trống = Kafka local trong compose, PLAINTEXT):
- `KAFKA_SECURITY_PROTOCOL`: `SASL_SSL` cho Kafka dạng dịch vụ (Azure Event Hubs, Confluent Cloud...).
- `KAFKA_SASL_MECHANISM`: `PLAIN`, `SCRAM-SHA-256` hoặc `SCRAM-SHA-512`.
- `KAFKA_SASL_USERNAME`/`KAFKA_SASL_PASSWORD`. Event Hubs: username là chuỗi `$ConnectionString`, password là connection
  string của namespace.

Cấu hình thiếu hoặc mâu thuẫn thì ValueError, không bao giờ âm thầm rơi về plaintext. Python thuần, test không cần Spark.
"""
import os
from typing import Dict, Mapping, Optional

PROTOCOLS = ("PLAINTEXT", "SSL", "SASL_PLAINTEXT", "SASL_SSL")
_LOGIN_MODULES = {
    "PLAIN": "org.apache.kafka.common.security.plain.PlainLoginModule",
    "SCRAM-SHA-256": "org.apache.kafka.common.security.scram.ScramLoginModule",
    "SCRAM-SHA-512": "org.apache.kafka.common.security.scram.ScramLoginModule",
}
# Broker dạng dịch vụ đóng kết nối rảnh (Azure: sau 240 s), ngắn hơn mặc định 540 s của client Java: client phải tự đóng
# trước, nếu không request kế tiếp gửi vào kết nối đã chết. request.timeout 60 s theo khuyến nghị của Event Hubs.
# default.api.timeout (giới hạn của consumer.position, mặc định 60 s) phải dài hơn request.timeout: lỡ request đầu rơi
# vào kết nối đã chết, client còn thời gian nối lại và gửi lại thay vì ném TimeoutException làm dừng query.
_REMOTE_TUNING = {"kafka.connections.max.idle.ms": "180000", "kafka.metadata.max.age.ms": "180000",
                  "kafka.request.timeout.ms": "60000", "kafka.default.api.timeout.ms": "120000"}

# Spark giữ consumer Kafka của executor trong pool giữa các batch. Consumer nằm trong pool không được poll nên
# connections.max.idle.ms không có tác dụng: với trigger dài hơn 240 s (bronze trên cloud: 5 và 15 phút), batch sau
# nhận lại kết nối Azure đã cắt. Pool đóng consumer rảnh quá 120 s (evictor quét mỗi 30 s, nên chậm nhất khoảng 150 s),
# batch sau mở kết nối mới. Trigger ngắn hơn 120 s vẫn dùng lại consumer như cũ.
SPARK_CONF = {"spark.kafka.consumer.cache.timeout": "120s",
              "spark.kafka.consumer.cache.evictorThreadRunInterval": "30s"}


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def security_options(env: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """Các option `kafka.*` về bảo mật cho `spark.read/readStream/write.format("kafka")`; {} khi dùng Kafka local."""
    env = os.environ if env is None else env
    protocol = (env.get("KAFKA_SECURITY_PROTOCOL") or "").strip().upper()
    mechanism = (env.get("KAFKA_SASL_MECHANISM") or "").strip().upper()
    username, password = env.get("KAFKA_SASL_USERNAME") or "", env.get("KAFKA_SASL_PASSWORD") or ""
    if protocol and protocol not in PROTOCOLS:
        raise ValueError(f"KAFKA_SECURITY_PROTOCOL phải là một trong {', '.join(PROTOCOLS)}, nhận {protocol!r}")
    if not protocol.startswith("SASL_"):
        if mechanism or username or password:
            # Có thông tin đăng nhập mà quên đặt giao thức: client sẽ nối không đăng nhập, không mã hóa.
            raise ValueError("KAFKA_SASL_* chỉ dùng được khi KAFKA_SECURITY_PROTOCOL là SASL_SSL hoặc SASL_PLAINTEXT")
        return {"kafka.security.protocol": protocol, **_REMOTE_TUNING} if protocol == "SSL" else {}
    if mechanism not in _LOGIN_MODULES:
        raise ValueError(f"KAFKA_SASL_MECHANISM phải là một trong {', '.join(_LOGIN_MODULES)}, nhận {mechanism!r}")
    if not (username and password):
        raise ValueError("Cần đặt cả KAFKA_SASL_USERNAME lẫn KAFKA_SASL_PASSWORD")
    jaas = (f"{_LOGIN_MODULES[mechanism]} required username={_quote(username)} password={_quote(password)};")
    return {"kafka.security.protocol": protocol, "kafka.sasl.mechanism": mechanism, "kafka.sasl.jaas.config": jaas,
            **_REMOTE_TUNING}


def configure(builder):
    """Đặt `SPARK_CONF` lên một `SparkSession.Builder`, trả lại builder. Job có trigger Kafka dài phải gọi."""
    for key, value in SPARK_CONF.items():
        builder = builder.config(key, value)
    return builder


def options(bootstrap: str, env: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """Địa chỉ broker + bảo mật: `spark.readStream.format("kafka").options(**kafka_conf.options(bootstrap))`."""
    return {"kafka.bootstrap.servers": bootstrap, **security_options(env)}
