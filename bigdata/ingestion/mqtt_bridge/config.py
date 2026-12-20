"""Cấu hình bridge, chỉ đọc từ biến môi trường. `repr` không chứa mật khẩu."""
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Mapping, Optional

_HERE = Path(__file__).resolve()

# Giá trị hợp lệ của `ingest_channel` trong raw_envelope.v1.
INGEST_CHANNELS = ("mqtt", "replay", "backfill")
# Event Hubs chỉ nhận gzip (gói Premium trở lên) hoặc none; các kiểu khác bị broker từ chối.
COMPRESSIONS = ("none", "gzip", "snappy", "lz4", "zstd")


def _catalog_candidates(env: Mapping[str, str]) -> List[Path]:
    paths = []
    if env.get("SENSOR_CATALOG_PATH"):
        paths.append(Path(env["SENSOR_CATALOG_PATH"]))
    paths.append(Path("/app/contracts/sensor_catalog.json"))  # vị trí trong image
    # Chạy từ repo: bigdata/ingestion/mqtt_bridge/config.py → repo root là parents[3].
    if len(_HERE.parents) > 3:
        paths.append(_HERE.parents[3] / "packages" / "contracts" / "sensor_catalog.json")
    return paths


def load_greenhouse_scope_key(env: Mapping[str, str] = os.environ) -> str:
    """Lấy scope key nhà kính (`_greenhouse`) từ catalog chuẩn, không chép tay."""
    candidates = _catalog_candidates(env)
    for path in candidates:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))["topology"]["greenhouse_scope_key"]
    raise FileNotFoundError("Không tìm thấy sensor_catalog.json; đặt SENSOR_CATALOG_PATH. Đã thử: "
                            + ", ".join(str(p) for p in candidates))


@dataclass(frozen=True)
class BridgeConfig:
    greenhouse_scope_key: str
    mqtt_host: str = "localhost"
    mqtt_port: int = 1883
    mqtt_username: Optional[str] = None
    mqtt_password: Optional[str] = field(default=None, repr=False)
    mqtt_tls: bool = False
    client_id: str = "bridge-uplink-1"
    mqtt_topic: str = "greenhouse/+/+/sensor/+"
    share_group: str = ""
    receive_maximum: int = 1000
    session_expiry_s: int = 7 * 86400
    broker_sys_metrics: bool = True
    kafka_bootstrap: str = "localhost:9094"
    kafka_topic: str = "iot.sensor.raw"
    # Uplink trạng thái bơm và kết quả lệnh (ADR-0002); tắt bằng BRIDGE_ACTUATOR_UPLINK=false.
    actuator_uplink: bool = True
    actuator_state_topic: str = "greenhouse/+/+/actuator/pump/state"
    actuator_result_topic: str = "greenhouse/+/+/actuator/pump/result"
    kafka_state_topic: str = "iot.actuator.state"
    kafka_result_topic: str = "iot.actuator.results"
    # Ground truth của simulator (ground_truth.v1, ADR-0008); tắt bằng BRIDGE_GROUND_TRUTH_UPLINK=false.
    ground_truth_uplink: bool = True
    ground_truth_topic: str = "sim/ground_truth"
    kafka_ground_truth_topic: str = "iot.sim.ground_truth"
    # Downlink lệnh bơm Kafka → MQTT; tắt bằng BRIDGE_DOWNLINK=false.
    downlink: bool = True
    kafka_command_topic: str = "iot.actuator.commands"
    downlink_group: str = "bridge-downlink"
    kafka_security_protocol: str = ""
    kafka_sasl_mechanism: str = ""
    kafka_sasl_username: str = ""
    kafka_sasl_password: str = field(default="", repr=False)
    kafka_compression: str = "zstd"
    ingest_channel: str = "mqtt"
    max_payload_bytes: int = 64 * 1024
    metrics_port: int = 9108
    stats_interval_s: float = 30.0

    @property
    def subscription(self) -> str:
        # Shared subscription chỉ bật khi đã kiểm chứng broker giữ tin lúc mọi bridge offline
        # (kế hoạch mục 5.4); mặc định một subscriber bền vững.
        return self._shared(self.mqtt_topic)

    def _shared(self, topic_filter: str) -> str:
        return f"$share/{self.share_group}/{topic_filter}" if self.share_group else topic_filter

    @property
    def subscriptions(self) -> List[str]:
        """Mọi filter dữ liệu (QoS 1, bắt buộc): cảm biến, trạng thái bơm và kết quả lệnh, ground truth."""
        filters = [self.mqtt_topic]
        if self.actuator_uplink:
            filters += [self.actuator_state_topic, self.actuator_result_topic]
        if self.ground_truth_uplink:
            filters.append(self.ground_truth_topic)
        return [self._shared(f) for f in filters]

    @property
    def kafka_topics(self) -> List[str]:
        topics = [self.kafka_topic]
        if self.actuator_uplink:
            topics += [self.kafka_state_topic, self.kafka_result_topic]
        if self.ground_truth_uplink:
            topics.append(self.kafka_ground_truth_topic)
        return topics

    def consumer_config(self) -> Dict[str, object]:
        """Commit sau PUBACK; group chưa có offset đọc lại lệnh còn retention để không mất lệnh sau crash."""
        conf: Dict[str, object] = {
            "bootstrap.servers": self.kafka_bootstrap,
            "group.id": self.downlink_group,
            "client.id": f"{self.client_id}-downlink",
            "enable.auto.commit": False,
            "auto.offset.reset": "earliest",
        }
        conf.update(self.security_config())
        return conf

    def kafka_topic_for(self, mqtt_topic: str) -> str:
        if self.actuator_uplink and mqtt_topic.endswith("/actuator/pump/state"):
            return self.kafka_state_topic
        if self.actuator_uplink and mqtt_topic.endswith("/actuator/pump/result"):
            return self.kafka_result_topic
        if self.ground_truth_uplink and mqtt_topic == self.ground_truth_topic:
            return self.kafka_ground_truth_topic
        return self.kafka_topic

    def producer_config(self) -> Dict[str, object]:
        conf: Dict[str, object] = {
            "bootstrap.servers": self.kafka_bootstrap,
            "client.id": self.client_id,
            "acks": "all",
            "enable.idempotence": True,
            "linger.ms": 20,
            "compression.type": self.kafka_compression,
            # 0 = không bao giờ hết hạn cục bộ: Kafka ngừng thì tin nằm chờ trong producer, MQTT
            # chưa được ACK, broker giữ phần còn lại. Không có đường nào tự bỏ tin.
            "message.timeout.ms": 0,
        }
        conf.update(self.security_config())
        return conf

    def security_config(self) -> Dict[str, object]:
        """Phần chung của producer và consumer khi Kafka là dịch vụ có đăng nhập; {} với Kafka local."""
        conf: Dict[str, object] = {}
        if self.kafka_security_protocol:
            conf["security.protocol"] = self.kafka_security_protocol
            # Broker dạng dịch vụ đóng kết nối rảnh (Azure: sau 240 s): giữ kết nối sống, làm mới metadata sớm hơn.
            conf["socket.keepalive.enable"] = True
            conf["metadata.max.age.ms"] = 180_000
        if self.kafka_sasl_mechanism:
            conf["sasl.mechanism"] = self.kafka_sasl_mechanism
            conf["sasl.username"] = self.kafka_sasl_username
            conf["sasl.password"] = self.kafka_sasl_password
        return conf


def _bool(value: Optional[str], default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def from_env(env: Mapping[str, str] = os.environ) -> BridgeConfig:
    def get(name: str, default: str = "") -> str:
        value = env.get(name)
        return default if value is None or value == "" else value

    receive_maximum = int(get("BRIDGE_RECEIVE_MAXIMUM", "1000"))
    if not 1 <= receive_maximum <= 65535:
        raise ValueError("BRIDGE_RECEIVE_MAXIMUM phải trong 1..65535")
    # Tên biến giữ là BRIDGE_SOURCE để không đổi compose/.env; giá trị ghi vào `ingest_channel`.
    ingest_channel = get("BRIDGE_SOURCE", "mqtt")
    if ingest_channel not in INGEST_CHANNELS:
        raise ValueError(f"BRIDGE_SOURCE phải là một trong {', '.join(INGEST_CHANNELS)}")
    compression = get("KAFKA_COMPRESSION", "zstd").lower()
    if compression not in COMPRESSIONS:
        raise ValueError(f"KAFKA_COMPRESSION phải là một trong {', '.join(COMPRESSIONS)}")
    protocol, mechanism = get("KAFKA_SECURITY_PROTOCOL").upper(), get("KAFKA_SASL_MECHANISM").upper()
    username, password = get("KAFKA_SASL_USERNAME"), get("KAFKA_SASL_PASSWORD")
    if protocol.startswith("SASL_"):
        if not (mechanism and username and password):
            raise ValueError("KAFKA_SECURITY_PROTOCOL=SASL_* cần đủ KAFKA_SASL_MECHANISM, _USERNAME và _PASSWORD")
    elif mechanism or username or password:
        # Có thông tin đăng nhập mà quên đặt giao thức: client sẽ nối không đăng nhập, không mã hóa.
        raise ValueError("KAFKA_SASL_* chỉ dùng được khi KAFKA_SECURITY_PROTOCOL là SASL_SSL hoặc SASL_PLAINTEXT")
    return BridgeConfig(
        greenhouse_scope_key=load_greenhouse_scope_key(env),
        mqtt_host=get("MQTT_HOST", "localhost"),
        mqtt_port=int(get("MQTT_PORT", "1883")),
        mqtt_username=get("MQTT_USERNAME") or None,
        mqtt_password=get("MQTT_PASSWORD") or None,
        mqtt_tls=_bool(env.get("MQTT_TLS"), False),
        client_id=get("BRIDGE_CLIENT_ID", "bridge-uplink-1"),
        mqtt_topic=get("BRIDGE_MQTT_TOPIC", "greenhouse/+/+/sensor/+"),
        share_group=get("BRIDGE_SHARE_GROUP"),
        receive_maximum=receive_maximum,
        session_expiry_s=int(get("BRIDGE_SESSION_EXPIRY_S", str(7 * 86400))),
        broker_sys_metrics=_bool(env.get("BRIDGE_BROKER_SYS_METRICS"), True),
        kafka_bootstrap=get("KAFKA_BOOTSTRAP_SERVERS", "localhost:9094"),
        kafka_topic=get("BRIDGE_KAFKA_TOPIC", "iot.sensor.raw"),
        actuator_uplink=_bool(env.get("BRIDGE_ACTUATOR_UPLINK"), True),
        kafka_state_topic=get("BRIDGE_KAFKA_STATE_TOPIC", "iot.actuator.state"),
        kafka_result_topic=get("BRIDGE_KAFKA_RESULT_TOPIC", "iot.actuator.results"),
        ground_truth_uplink=_bool(env.get("BRIDGE_GROUND_TRUTH_UPLINK"), True),
        ground_truth_topic=get("BRIDGE_GROUND_TRUTH_TOPIC", "sim/ground_truth"),
        kafka_ground_truth_topic=get("BRIDGE_KAFKA_GROUND_TRUTH_TOPIC", "iot.sim.ground_truth"),
        downlink=_bool(env.get("BRIDGE_DOWNLINK"), True),
        kafka_command_topic=get("BRIDGE_KAFKA_COMMAND_TOPIC", "iot.actuator.commands"),
        downlink_group=get("BRIDGE_DOWNLINK_GROUP", "bridge-downlink"),
        kafka_security_protocol=protocol,
        kafka_sasl_mechanism=mechanism,
        kafka_sasl_username=username,
        kafka_sasl_password=password,
        kafka_compression=compression,
        ingest_channel=ingest_channel,
        max_payload_bytes=int(get("BRIDGE_MAX_PAYLOAD_BYTES", str(64 * 1024))),
        metrics_port=int(get("BRIDGE_METRICS_PORT", "9108")),
        stats_interval_s=float(get("BRIDGE_STATS_INTERVAL_S", "30")),
    )
