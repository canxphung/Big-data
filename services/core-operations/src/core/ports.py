"""Interface (ports) giữa nghiệp vụ core và hạ tầng dữ liệu.

Nghiệp vụ tưới/thu thập chỉ phụ thuộc vào các Protocol này; cài đặt Big Data
(Redis/Cassandra/Kafka) do factory tạo, test inject bản giả.

Tên phương thức giữ nguyên với các client đang chạy để không phải viết lại
collector/bơm; ``runtime_checkable`` cho phép test xác nhận adapter đủ phương thức.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Protocol, runtime_checkable


class DependencyUnavailable(RuntimeError):
    """Dependency bắt buộc không dùng được. API phải lỗi rõ, không trả 0/random."""


@runtime_checkable
class SensorSource(Protocol):
    """Nguồn đọc cảm biến theo ``feed_key`` (tên feed được map sang loại cảm biến).

    ``get_last_data`` trả dict ``{"id", "value", "created_at", ...}`` (``value`` là chuỗi,
    ``created_at`` là ISO-8601) hoặc ``None`` khi chưa có dữ liệu hợp lệ. Không bao giờ
    bịa giá trị. ``get_data`` trả list các dict cùng shape, mới nhất trước.
    """

    def get_last_data(self, feed_key: str, *args: Any, **kwargs: Any) -> Optional[Any]: ...

    def get_data(self, feed_key: str, limit: int = 1, *args: Any, **kwargs: Any) -> List[Any]: ...

    def check_connection(self) -> bool:
        """Nguồn dữ liệu có sẵn sàng không (dùng cho readiness)."""
        ...


@runtime_checkable
class ActuatorGateway(Protocol):
    """Cổng điều khiển thiết bị. ``True`` nghĩa là lệnh đã được nhận/ghi nhận.

    Với Big Data, ``True`` chỉ có nghĩa là lệnh đã vào hàng đợi; trạng thái thực
    thi lấy từ ``get_actuator_state`` (do thiết bị xác nhận), không suy ra từ lệnh.
    """

    def turn_actuator_on(self, feed_key: str = ..., *args: Any, **kwargs: Any) -> bool: ...

    def turn_actuator_off(self, feed_key: str = ..., *args: Any, **kwargs: Any) -> bool: ...

    def get_actuator_state(self, feed_key: str = ..., *args: Any, **kwargs: Any) -> Optional[bool]:
        """``True``/``False`` theo thiết bị xác nhận; ``None`` khi chưa biết."""
        ...


@runtime_checkable
class DocumentStore(Protocol):
    """Kho tài liệu dạng cây (config, lịch tưới, lịch sử sự kiện)."""

    def get(self, path: str, default: Any = None) -> Any: ...

    def set(self, path: str, data: Any) -> None: ...

    def update(self, path: str, data: Dict[str, Any]) -> None: ...

    def push(self, path: str, data: Any) -> str: ...

    def delete(self, path: str) -> None: ...

    def store_sensor_data(self, sensor_type: str, data: Dict[str, Any]) -> str: ...

    def get_latest_sensor_data(self, sensor_type: str, limit: int = 10) -> List[Dict[str, Any]]: ...

    def store_irrigation_event(self, event_data: Dict[str, Any]) -> str: ...

    def get_irrigation_history(self, limit: int = 20) -> List[Dict[str, Any]]: ...


@dataclass(frozen=True)
class SensorPoint:
    """Một điểm đo theo scope gốc. Giữ ``None`` thay vì đổi thiếu dữ liệu thành 0."""

    greenhouse_id: str
    zone_id: Optional[str]          # None với scope=greenhouse (water_level)
    sensor_type: str
    value: Optional[float]
    unit: Optional[str]
    event_time: datetime            # UTC, có timezone
    status: str = "unknown"         # normal|warning|critical|unknown
    quality: str = "valid"          # valid|invalid
    source: Optional[str] = None
    message_id: Optional[str] = None
    served_at: Optional[datetime] = None


@runtime_checkable
class TimeSeriesRepository(Protocol):
    """Truy vấn dữ liệu đo theo zone/scope. Mọi truy vấn có giới hạn.

    ``query_readings`` yêu cầu range hữu hạn và ``limit``; cài đặt phải từ chối
    (``ValueError``) thay vì quét không giới hạn. Cài đặt chưa có nguồn dữ liệu
    phải ném ``DependencyUnavailable``.
    """

    def get_latest(self, greenhouse_id: str, zone_id: str, sensor_type: str) -> Optional[SensorPoint]: ...

    def get_latest_many(self, greenhouse_id: str, zone_id: str,
                        sensor_types: Iterable[str]) -> Dict[str, Optional[SensorPoint]]:
        """Như ``get_latest`` cho nhiều cảm biến của một zone, trong một lượt đi về với nguồn dữ liệu."""
        ...

    def query_readings(
        self,
        greenhouse_id: str,
        zone_id: Optional[str],
        sensor_type: str,
        start: datetime,
        end: datetime,
        limit: int = 500,
        cursor: Optional[str] = None,
    ) -> "ReadingsPage": ...


@dataclass(frozen=True)
class ReadingsPage:
    points: List[SensorPoint]
    next_cursor: Optional[str] = None
