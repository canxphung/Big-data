"""Bọc `alert_rules.DeviceAlerts` cho `applyInPandasWithState` của Q4.

Mỗi nhóm là một thiết bị `(greenhouse_id, zone_id, sensor_type)`; trạng thái là một chuỗi JSON. Khi có dữ liệu,
timeout processing-time được đặt lại bằng `stale_after_s` của cảm biến (Spark yêu cầu đặt lại mỗi lần gọi); khi hết
timeout mà không có bản ghi nào, Spark gọi lại nhóm với `hasTimedOut` và luật mở `device_silent`. Spark chạy
micro-batch không dữ liệu để xử lý timeout, nên phát hiện được cả khi thiết bị ngừng gửi hẳn.
"""
import math
from typing import Dict, Iterator

import pandas as pd

from common.transforms import ALERT_EVENT_FIELDS, ALERT_INPUT_COLUMNS
from streaming.alert_rules import DeviceAlerts


def _clean(value):
    """NaN/NaT của pandas → None, số numpy → số Python."""
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    if value is pd.NaT:
        return None
    return value.item() if hasattr(value, "item") else value


def make_alert_function(definitions: Dict[str, dict]):
    """`definitions`: sensor_type → mục trong sensor_catalog.json."""

    def handle(key, frames: Iterator[pd.DataFrame], state) -> Iterator[pd.DataFrame]:
        greenhouse_id, zone_id, sensor_type = key
        definition = definitions.get(sensor_type)
        if definition is None:
            return
        engine = DeviceAlerts(greenhouse_id, zone_id, sensor_type, definition, state.get[0] if state.exists else None)
        if state.hasTimedOut:
            events = engine.on_timeout()
        else:
            records = [{column: _clean(row.get(column)) for column in ALERT_INPUT_COLUMNS}
                       for frame in frames for row in frame.to_dict("records")]
            events = engine.process(records)
            if engine.s["last_ms"] is not None:
                state.setTimeoutDuration(int(definition["stale_after_s"]) * 1000)
        state.update((engine.state_json(),))
        if events:
            yield pd.DataFrame([[event[field] for field in ALERT_EVENT_FIELDS] for event in events],
                               columns=list(ALERT_EVENT_FIELDS))

    return handle
