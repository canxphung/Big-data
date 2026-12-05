"""Nối paho-mqtt 2.x vào UplinkBridge: MQTT v5, session bền, manual ACK, Receive Maximum.

- `clean_start=False` + `SessionExpiryInterval`: broker giữ subscription và tin QoS 1 chưa ACK
  khi bridge tắt/crash. Với MQTT v5, thiếu SessionExpiryInterval thì session mất ngay khi ngắt.
  Lưu ý: paho mặc định `clean_start=MQTT_CLEAN_START_FIRST_ONLY` (lần đầu luôn xóa session).
- `manual_ack=True`: paho không tự gửi PUBACK; bridge chỉ ACK sau khi Kafka xác nhận.
- `ReceiveMaximum`: số tin QoS 1 chưa ACK tối đa broker được gửi tới bridge. Đây là giới hạn
  backpressure: khi Kafka ngừng, broker dừng gửi và xếp phần còn lại vào hàng đợi session
  (giới hạn bởi `max_queued_messages` của Mosquitto).
"""
import logging

import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties
from paho.mqtt.subscribeoptions import SubscribeOptions

from .config import BridgeConfig
from .metrics import SYS_TOPICS
from .uplink import UplinkBridge

logger = logging.getLogger(__name__)


def create_client(config: BridgeConfig, bridge: UplinkBridge) -> mqtt.Client:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=config.client_id,
                         protocol=mqtt.MQTTv5, manual_ack=True)
    client.enable_logger(logging.getLogger("paho"))
    if config.mqtt_username:
        client.username_pw_set(config.mqtt_username, config.mqtt_password)
    if config.mqtt_tls:
        client.tls_set()
    client.reconnect_delay_set(min_delay=1, max_delay=30)

    data_filters = set(config.subscriptions)
    subscriptions = [(topic, SubscribeOptions(qos=1)) for topic in config.subscriptions]
    if config.broker_sys_metrics:
        subscriptions += [(topic, SubscribeOptions(qos=0)) for topic in SYS_TOPICS]

    def on_connect(c, _userdata, flags, reason_code, _properties):
        if reason_code.is_failure:
            logger.error("Broker từ chối kết nối MQTT: %s", reason_code)
            return
        bridge.on_connect(bool(flags.session_present))
        # Subscribe lại mỗi lần kết nối: idempotent, phòng khi session trên broker đã mất.
        c.subscribe(subscriptions)

    def on_subscribe(_c, _userdata, _mid, reason_codes, _properties):
        for (topic, _options), code in zip(subscriptions, reason_codes):
            if topic in data_filters:
                if code.is_failure:
                    bridge.fail(f"Broker từ chối subscribe '{topic}': {code}")
                elif code.value < 1:
                    logger.warning("Broker hạ QoS của '%s' xuống 0: mất bảo đảm at-least-once", topic)
                else:
                    logger.info("Đã subscribe '%s' (QoS %d)", topic, code.value)
            elif code.is_failure:
                logger.info("Không đọc được %s (broker không hỗ trợ $SYS?): %s", topic, code)

    def on_disconnect(_c, _userdata, _flags, reason_code, _properties):
        bridge.on_disconnect()
        if reason_code.is_failure:
            logger.warning("Mất kết nối MQTT (%s); paho sẽ tự nối lại, tin chưa ACK sẽ được gửi lại", reason_code)

    def on_message(_c, _userdata, message):
        try:
            bridge.on_message(message.topic, message.payload, message.qos, message.retain,
                              bool(message.dup), message.mid)
        except Exception as exc:  # noqa: BLE001 - exception lọt ra sẽ làm chết luồng paho trong im lặng
            bridge.fail(f"Lỗi xử lý bản tin MQTT ({message.topic}): {exc!r}")

    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_disconnect = on_disconnect
    client.on_message = on_message

    properties = Properties(PacketTypes.CONNECT)
    properties.SessionExpiryInterval = config.session_expiry_s
    properties.ReceiveMaximum = config.receive_maximum
    client.connect_async(config.mqtt_host, config.mqtt_port, keepalive=30, clean_start=False,
                         properties=properties)
    return client
