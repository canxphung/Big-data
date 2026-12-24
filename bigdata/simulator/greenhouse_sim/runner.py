"""Vòng lặp realtime: mỗi giây tiến mô hình tới giờ thật và gửi các bản tin tới hạn."""
import logging
import queue
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Iterable, Optional

from .faults import TOPOLOGY_TOPIC
from .simulation import Node, Outgoing, Simulation

logger = logging.getLogger(__name__)

STATS_INTERVAL_S = 60


class StdoutPublisher:
    """In từng bản tin ra stdout: ``topic<TAB>payload`` (dùng để xem nhanh, không cần broker)."""

    def __init__(self, stream=sys.stdout):
        self.stream = stream
        self.published = 0
        self.dropped = 0

    def start(self, nodes: Iterable[Node], on_command: Callable[[str, bytes, Callable[[], None]], None],
              *, topology_topic: Optional[str] = None,
              on_topology: Optional[Callable[[bytes, Callable[[], None]], None]] = None) -> None:
        pass

    def ensure_nodes(self, nodes: Iterable[Node],
                     on_command: Callable[[str, bytes, Callable[[], None]], None]) -> None:
        pass

    def publish(self, out: Outgoing) -> None:
        suffix = "\t(retained)" if out.retain else ""
        self.stream.write(f"{out.topic}\t{out.payload.decode('utf-8')}{suffix}\n")
        self.stream.flush()
        self.published += 1

    def stop(self) -> None:
        pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def run_realtime(sim: Simulation, publisher, stop: threading.Event, duration_s: Optional[float] = None,
                 tick_s: float = 1.0, store=None) -> None:
    """`store` (CommandStateStore): lưu trạng thái lệnh trước khi phản hồi.

    Với mỗi lệnh: xử lý → lưu bền → publish kết quả → PUBACK. Chết ở bất kỳ bước nào thì broker gửi lại
    lệnh (session bền, chưa ACK); bản đã lưu khiến lệnh gửi lại chỉ nhận lại kết quả cũ, không chạy lại.
    Lưu lỗi thì exception lan ra: không phản hồi, không ACK điều chưa lưu được.
    """
    commands: "queue.Queue[tuple]" = queue.Queue()
    topology_updates: "queue.Queue[tuple]" = queue.Queue()
    on_command = lambda node, payload, ack: commands.put((node, payload, ack))
    if sim.topology_sync_enabled:
        publisher.start(
            sim.nodes.values(),
            on_command,
            topology_topic=TOPOLOGY_TOPIC,
            on_topology=lambda payload, ack: topology_updates.put((payload, ack)),
        )
    else:
        publisher.start(sim.nodes.values(), on_command)

    def persist() -> None:
        if store is not None and sim.take_command_state_dirty():
            store.save(sim.command_snapshot())

    try:
        for out in sim.initial_messages():
            publisher.publish(out)
        started = time.monotonic()
        next_tick = started
        next_stats = started + STATS_INTERVAL_S
        while not stop.is_set():
            now = utc_now()
            while True:  # cấu hình topology retained từ admin (`sim/topology/config`)
                try:
                    payload, ack = topology_updates.get_nowait()
                except queue.Empty:
                    break
                new_nodes, outs = sim.apply_topology_config(payload)
                if new_nodes and hasattr(publisher, "ensure_nodes"):
                    publisher.ensure_nodes(new_nodes, on_command)
                persist()
                for out in outs:
                    publisher.publish(out)
                ack()
            while True:  # lệnh đến từ luồng MQTT; xử lý trên luồng chính cùng mô hình
                try:
                    node, payload, ack = commands.get_nowait()
                except queue.Empty:
                    break
                outs = sim.handle_command(node, payload, now)
                persist()
                for out in outs:
                    publisher.publish(out)
                ack()
            outs = sim.advance(now)
            persist()
            for out in outs:
                publisher.publish(out)

            monotonic_now = time.monotonic()
            if monotonic_now >= next_stats:
                logger.info("stats %s published=%d dropped=%d", sim.stats, publisher.published, publisher.dropped)
                next_stats = monotonic_now + STATS_INTERVAL_S
            if duration_s is not None and monotonic_now - started >= duration_s:
                break
            next_tick += tick_s
            stop.wait(max(0.0, next_tick - time.monotonic()))
    finally:
        publisher.stop()
