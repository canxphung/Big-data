"""Downlink Kafka → MQTT: lệnh bơm từ core xuống thiết bị.

Đọc `iot.actuator.commands` (value là `pump_command.v1` nguyên văn, key `{gh}-{zone}`), publish
`greenhouse/{gh}/{zone}/cmd/pump` QoS 1, không retained, và chỉ commit offset Kafka sau khi broker
PUBACK (kế hoạch mục 5.4). Crash giữa PUBACK và commit thì lần sau gửi lại cùng `command_id`; thiết bị
chống trùng theo `command_id` và gửi lại kết quả cũ. Lệnh đã hết hạn vẫn được chuyển: thiết bị trả
`expired`, nên core biết kết quả thay vì chờ tới `no_result`.

Bản tin không dựng được topic (không phải JSON object, thiếu `command_id`, `greenhouse_id`/`zone_id`
sai mẫu) bị bỏ qua và đếm `invalid`: kiểm tra mẫu ID chặn ký tự `+`, `#`, `/` lọt vào topic MQTT.
Xử lý tuần tự từng lệnh: lưu lượng lệnh nhỏ, thứ tự lệnh trong một zone được giữ.

Không import paho hay confluent-kafka: consumer và hàm publish được truyền vào để test.
"""
import json
import logging
import re
import time
from typing import Callable, Dict, Optional

logger = logging.getLogger(__name__)

KAFKA_POLL_TIMEOUT_S = 0.1
GREENHOUSE_ID_RE = re.compile(r"^gh[0-9]{2}$")
ZONE_ID_RE = re.compile(r"^z[0-9]+$")


def command_topic(raw: Optional[bytes]) -> Optional[str]:
    """Topic MQTT của lệnh, hoặc None nếu bản tin không dùng được."""
    try:
        command = json.loads(raw) if raw is not None else None
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(command, dict):
        return None
    command_id, gh, zone = command.get("command_id"), command.get("greenhouse_id"), command.get("zone_id")
    if not (isinstance(command_id, str) and command_id and isinstance(gh, str) and isinstance(zone, str)):
        return None
    if not (GREENHOUSE_ID_RE.match(gh) and ZONE_ID_RE.match(zone)):
        return None
    return f"greenhouse/{gh}/{zone}/cmd/pump"


class DownlinkBridge:
    """Gọi `step()` thường xuyên từ luồng chính; poll Kafka chặn tối đa 100 ms.

    `publish(topic, payload)` trả đối tượng có `is_published()` (paho `MQTTMessageInfo`).
    `is_connected()` cho biết MQTT đang kết nối.
    """

    def __init__(self, consumer, publish: Callable[[str, bytes], object], is_connected: Callable[[], bool],
                 monotonic: Callable[[], float] = time.monotonic, republish_after_s: float = 15.0):
        self.consumer = consumer
        self.publish = publish
        self.is_connected = is_connected
        self._monotonic = monotonic
        self.republish_after_s = republish_after_s
        self._held = None  # [message, topic, publish_info | None, sent_at]
        self.forwarded = 0
        self.invalid = 0
        self.republished = 0

    def step(self) -> None:
        if self._held is None:
            message = self.consumer.poll(KAFKA_POLL_TIMEOUT_S)
            if message is None:
                return
            if message.error():
                logger.warning("Downlink Kafka: %s", message.error())
                return
            topic = command_topic(message.value())
            if topic is None:
                self.invalid += 1
                logger.warning("Bỏ lệnh không hợp lệ ở %s[%d]@%d", message.topic(), message.partition(),
                               message.offset())
                self.consumer.commit(message=message, asynchronous=False)
                return
            self._held = [message, topic, None, 0.0]

        message, topic, info, sent_at = self._held
        if info is None:
            if not self.is_connected():
                return  # giữ lệnh, chưa commit; gửi khi MQTT nối lại
            self._held[2] = self.publish(topic, message.value())
            self._held[3] = self._monotonic()
            return
        try:
            published = info.is_published()
        except (RuntimeError, ValueError) as exc:  # paho: không xếp được vào hàng đợi
            logger.warning("Publish lệnh lên %s lỗi (%s); thử lại", topic, exc)
            published = False
            self._held[3] = float("-inf")
        if published:
            self.consumer.commit(message=message, asynchronous=False)
            self.forwarded += 1
            self._held = None
        elif self._monotonic() - sent_at >= self.republish_after_s:
            # Chưa có PUBACK quá lâu: gửi lại. Trùng không sao, thiết bị chống trùng theo command_id.
            self.republished += 1
            self._held[2] = None

    def gauges(self) -> Dict[str, float]:
        return {"downlink_commands_forwarded": self.forwarded, "downlink_commands_invalid": self.invalid,
                "downlink_commands_republished": self.republished,
                "downlink_commands_pending": 0 if self._held is None else 1}
