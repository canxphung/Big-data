"""Theo dõi bản tin đã nhận và gửi PUBACK MQTT chỉ sau khi Kafka xác nhận đã ghi.

- PUBACK gửi theo đúng thứ tự nhận (MQTT 3.1.1/5 mục 4.6), nên tập đã ACK luôn là một
  tiền tố liên tục; tin giao Kafka xong sớm vẫn chờ tin đứng trước.
- Mỗi kết nối MQTT là một "thế hệ". Tin nhận ở kết nối cũ không bao giờ được ACK trên kết nối
  mới: packet id có thể đã được broker dùng lại cho tin khác, ACK nhầm sẽ làm mất tin đó.
  Broker sẽ gửi lại các tin này (persistent session), nên Kafka có thể nhận trùng; Spark loại
  trùng theo `message_id` (at-least-once).
"""
import threading
import time
from collections import deque
from typing import Callable, Deque, Optional, Tuple


class Entry:
    __slots__ = ("mid", "qos", "generation", "received_at", "delivered")

    def __init__(self, mid: int, qos: int, generation: int, received_at: float):
        self.mid = mid
        self.qos = qos
        self.generation = generation
        self.received_at = received_at
        self.delivered = False


class AckTracker:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._pending: Deque[Entry] = deque()
        self._generation = 0
        self.max_pending = 0

    def new_connection(self) -> None:
        """Gọi khi kết nối MQTT mất hoặc vừa nối lại: tin đang chờ thuộc kết nối cũ."""
        with self._lock:
            self._generation += 1

    def track(self, mid: int, qos: int) -> Entry:
        with self._lock:
            entry = Entry(mid, qos, self._generation, self._clock())
            self._pending.append(entry)
            if len(self._pending) > self.max_pending:
                self.max_pending = len(self._pending)
            return entry

    @staticmethod
    def mark_delivered(entry: Entry) -> None:
        entry.delivered = True

    def release(self, send_ack: Callable[[int, int], object]) -> Tuple[int, int]:
        """Bỏ khỏi hàng đợi các tin đầu hàng đã giao Kafka; ACK tin thuộc kết nối hiện tại.

        Giữ khóa trong lúc gửi ACK để một lần nối lại không chen vào giữa bước kiểm tra
        thế hệ và bước gửi. Trả (số ACK đã gửi, số tin của kết nối cũ bỏ qua không ACK).
        """
        acked = stale = 0
        with self._lock:
            while self._pending and self._pending[0].delivered:
                entry = self._pending.popleft()
                if entry.qos == 0:
                    continue
                if entry.generation == self._generation:
                    send_ack(entry.mid, entry.qos)
                    acked += 1
                else:
                    stale += 1
        return acked, stale

    def pending(self) -> int:
        with self._lock:
            return len(self._pending)

    def oldest_age(self) -> Optional[float]:
        with self._lock:
            if not self._pending:
                return None
            return self._clock() - self._pending[0].received_at
