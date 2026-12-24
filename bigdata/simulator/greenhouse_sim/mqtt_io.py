"""Publisher MQTT: mỗi Node là một kết nối riêng (như một vi điều khiển), có Last Will `offline`.

paho giữ tin QoS 1 trong hàng đợi khi mất kết nối và gửi lại khi nối lại; hàng đợi có
giới hạn, tin bị từ chối vì đầy được đếm vào ``dropped`` (không rơi im lặng).
"""
import logging
import threading
from typing import Callable, Dict, Iterable, Optional

import paho.mqtt.client as mqtt

from .faults import CONTROL_NODE
from .simulation import Node, Outgoing

logger = logging.getLogger(__name__)


class MqttPublisher:
    def __init__(self, host: str, port: int = 1883, username: Optional[str] = None,
                 password: Optional[str] = None, tls: bool = False, client_prefix: str = "sim",
                 max_queued_messages: int = 10000):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.tls = tls
        self.client_prefix = client_prefix
        self.max_queued_messages = max_queued_messages
        self.clients: Dict[str, mqtt.Client] = {}
        self.nodes: Dict[str, Node] = {}
        self._lock = threading.Lock()
        self.published = 0
        self.dropped = 0

    def start(
        self,
        nodes: Iterable[Node],
        on_command: Callable[[str, bytes, Callable[[], None]], None],
        *,
        topology_topic: Optional[str] = None,
        on_topology: Optional[Callable[[bytes, Callable[[], None]], None]] = None,
    ) -> None:
        self._open_nodes(nodes, on_command, topology_topic=topology_topic, on_topology=on_topology)
        logger.info("Opened %d MQTT connections to %s:%s", len(self.clients), self.host, self.port)

    def ensure_nodes(
        self,
        nodes: Iterable[Node],
        on_command: Callable[[str, bytes, Callable[[], None]], None],
    ) -> None:
        """Mở kết nối MQTT cho các node vừa được thêm động (bỏ qua node đã kết nối)."""
        fresh = [node for node in nodes if node.key not in self.clients]
        if not fresh:
            return
        self._open_nodes(fresh, on_command)
        logger.info("Opened %d dynamic MQTT connections", len(fresh))

    def _open_nodes(
        self,
        nodes: Iterable[Node],
        on_command: Callable[[str, bytes, Callable[[], None]], None],
        *,
        topology_topic: Optional[str] = None,
        on_topology: Optional[Callable[[bytes, Callable[[], None]], None]] = None,
    ) -> None:
        for node in nodes:
            if node.key in self.clients:
                continue
            extra_topic = topology_topic if node.key == CONTROL_NODE and topology_topic and on_topology else None
            client_id = f"{self.client_prefix}-{node.key.replace('/', '-')}"
            # Session bền: lệnh QoS 1 gửi lúc simulator khởi động lại vẫn được broker giữ. Node nhận lệnh
            # dùng manual ACK: chỉ PUBACK sau khi lệnh đã được xử lý và lưu bền (runner), nên lệnh không mất
            # khi simulator chết giữa chừng; broker gửi lại và chống trùng giữ cho lệnh không chạy hai lần.
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id, clean_session=False,
                                 manual_ack=bool(node.command_topic or extra_topic))
            client.will_set(node.status_topic, "offline", qos=1, retain=True)
            if self.username:
                client.username_pw_set(self.username, self.password)
            if self.tls:
                client.tls_set()
            client.max_queued_messages_set(self.max_queued_messages)
            client.reconnect_delay_set(min_delay=1, max_delay=30)
            client.on_connect = self._make_on_connect(node, extra_topic)
            client.on_disconnect = self._make_on_disconnect(node)
            if node.command_topic or extra_topic:
                def on_message(c, _u, msg, key=node.key, topo_topic=extra_topic):
                    ack = lambda mid=msg.mid, qos=msg.qos, c=c: c.ack(mid, qos)
                    if topo_topic and msg.topic == topo_topic and on_topology is not None:
                        on_topology(msg.payload, ack)
                    else:
                        on_command(key, msg.payload, ack)
                client.on_message = on_message
            client.connect_async(self.host, self.port, keepalive=30)
            client.loop_start()
            with self._lock:
                self.clients[node.key] = client
                self.nodes[node.key] = node

    @staticmethod
    def _make_on_connect(node: Node, extra_topic: Optional[str] = None):
        def on_connect(client, _userdata, _flags, reason_code, _properties):
            if reason_code.is_failure:
                logger.error("MQTT connect failed for %s: %s", node.key, reason_code)
                return
            client.publish(node.status_topic, "online", qos=1, retain=True)
            if node.command_topic:
                client.subscribe(node.command_topic, qos=1)
                logger.info("%s subscribed to %s", node.key, node.command_topic)
            if extra_topic:
                client.subscribe(extra_topic, qos=1)
                logger.info("%s subscribed to %s", node.key, extra_topic)
        return on_connect

    @staticmethod
    def _make_on_disconnect(node: Node):
        def on_disconnect(_client, _userdata, _flags, reason_code, _properties):
            if reason_code.is_failure:
                logger.warning("MQTT disconnected for %s: %s (paho sẽ tự nối lại)", node.key, reason_code)
        return on_disconnect

    def publish(self, out: Outgoing) -> None:
        client = self.clients.get(out.node)
        if client is None:
            with self._lock:
                self.dropped += 1
            logger.error("MQTT client missing for node %s; dropped=%d", out.node, self.dropped)
            return
        info = client.publish(out.topic, out.payload, qos=out.qos, retain=out.retain)
        with self._lock:
            # NO_CONN với QoS ≥ 1 nghĩa là đã xếp hàng chờ nối lại; QUEUE_SIZE là bị từ chối.
            if info.rc in (mqtt.MQTT_ERR_SUCCESS, mqtt.MQTT_ERR_NO_CONN):
                self.published += 1
            else:
                self.dropped += 1
                if self.dropped == 1 or self.dropped % 1000 == 0:
                    logger.error("MQTT publish rejected (%s); dropped=%d", mqtt.error_string(info.rc), self.dropped)

    def stop(self) -> None:
        for key, client in self.clients.items():
            try:
                client.publish(self.nodes[key].status_topic, "offline", qos=1, retain=True).wait_for_publish(2)
            except (RuntimeError, ValueError):
                pass  # chưa kết nối: Last Will hoặc trạng thái cũ sẽ được giữ
            client.disconnect()
            client.loop_stop()
        logger.info("Closed MQTT connections (published=%d, dropped=%d)", self.published, self.dropped)
