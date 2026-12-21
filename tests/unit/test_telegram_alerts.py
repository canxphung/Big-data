import json
import pathlib
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / "services" / "core-operations"
sys.path.insert(0, str(CORE_PATH))

from src.adapters.telegram_alerts import ALERT_RULES, TelegramAlertRunner  # noqa: E402
from src.adapters.telegram_client import TelegramError  # noqa: E402

NOW = datetime(2026, 12, 21, 8, 0, 0, tzinfo=timezone.utc)
EVENT_TIME = "2026-12-21T08:00:00.000Z"
ZONE_SENSORS = ("temperature", "humidity", "light", "soil_moisture", "co2", "soil_temperature",
                "soil_ph", "soil_ec", "water_flow")


def alert(number=1, **overrides):
    transition = overrides.get("transition", "opened")
    event_time = overrides.get("event_time", EVENT_TIME)
    value = {
        "schema_version": 1,
        "alert_id": f"{number:024x}",
        "transition": transition,
        "greenhouse_id": "gh01",
        "zone_id": "z1",
        "device_id": f"gh01-z1-sensor-{number}",
        "sensor_type": "temperature",
        "rule": "device_silent",
        "severity": "warning",
        "value": None,
        "threshold": None,
        "message": "Cảm biến mất tín hiệu",
        "started_at": EVENT_TIME,
        "event_time": event_time,
        "resolved": transition == "resolved",
        "resolved_at": event_time if transition == "resolved" else None,
    }
    value.update(overrides)
    return value


class FakeMessage:
    def __init__(self, value, offset=0, partition=0, topic="iot.alerts"):
        self._value = json.dumps(value, ensure_ascii=False).encode() if isinstance(value, dict) else value
        self._offset = offset
        self._partition = partition
        self._topic = topic

    def value(self):
        return self._value

    def offset(self):
        return self._offset

    def partition(self):
        return self._partition

    def topic(self):
        return self._topic

    def error(self):
        return None


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.writes = []

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value, ex=None, nx=False):
        if nx and key in self.values:
            return False
        self.values[key] = value
        self.writes.append((key, value, ex, nx))
        return True


class FakeConsumer:
    def __init__(self, messages=()):
        self.messages = list(messages)
        self.commits = []
        self.subscriptions = []
        self.closed = False
        self.polled = threading.Event()

    def subscribe(self, topics):
        self.subscriptions.append(list(topics))

    def poll(self, timeout=1.0):
        self.polled.set()
        if self.messages:
            return self.messages.pop(0)
        if timeout:
            time.sleep(min(timeout, 0.02))
        return None

    def commit(self, message=None, asynchronous=False):
        self.commits.append((message, asynchronous))

    def close(self):
        self.closed = True


class AlertRunnerHarness(unittest.TestCase):
    def make_runner(self, messages=(), client=None, redis=None, settings=None, monotonic=None, keyboard_for=None):
        consumer = FakeConsumer(messages)
        client = client or MagicMock()
        client.send_message.return_value = {"message_id": 1}
        redis = redis or FakeRedis()
        self.settings = settings or {
            "enabled": True,
            "chat_id": "-100123",
            "severities": ["warning", "critical"],
            "rules": list(ALERT_RULES or ()),
            "notify_resolved": True,
        }
        runner = TelegramAlertRunner(
            client=client, redis=redis, consumer_factory=lambda: consumer,
            settings=lambda: dict(self.settings), keyboard_for=keyboard_for,
            batch_window_s=4, stale_after_s=600, min_send_interval_s=0,
            error_backoff_s=0.02, poll_timeout_s=0.01, clock=lambda: NOW,
            monotonic=monotonic or time.monotonic,
        )
        return runner, consumer, client, redis

    def accept(self, runner, consumer, *messages):
        snapshot = runner._snapshot()
        for message in messages:
            runner._process_with_retry(consumer, message, snapshot)
        return snapshot

    def flush(self, runner, consumer, snapshot=None):
        for batch in runner._batches.values():
            batch.created_at -= runner.batch_window_s
        delay = runner._flush_ready(snapshot or runner._snapshot())
        runner._commit_ready(consumer)
        return delay


class GroupingAndFormattingTest(AlertRunnerHarness):
    def test_nine_silent_sensors_make_one_summary_and_recovery_is_sent(self):
        keyboard = {"inline_keyboard": [[{"text": "Bật bơm", "callback_data": "pump:on"}]]}
        keyboard_for = MagicMock(return_value=keyboard)
        runner, consumer, client, redis = self.make_runner(keyboard_for=keyboard_for)
        opened = [alert(i + 1, sensor_type=sensor, device_id=f"gh01-z1-{sensor}")
                  for i, sensor in enumerate(ZONE_SENSORS)]
        messages = [FakeMessage(value, offset=i) for i, value in enumerate(opened)]
        snapshot = self.accept(runner, consumer, *messages)
        client.send_message.assert_not_called()
        self.assertEqual(consumer.commits, [])

        self.flush(runner, consumer, snapshot)
        self.assertEqual(client.send_message.call_count, 1)
        args, kwargs = client.send_message.call_args
        self.assertEqual(args[0], "-100123")
        self.assertIn("Tóm tắt: 9 cảm biến", args[1])
        self.assertIn("Nhà kính: gh01 · Zone: z1", args[1])
        self.assertIn("Giá trị: không có dữ liệu", args[1])
        self.assertNotIn("Giá trị: 0", args[1])
        self.assertIn("… và 4 cảm biến khác", args[1])
        self.assertEqual(kwargs["reply_markup"], keyboard)
        keyboard_for.assert_called_once_with("gh01", "z1")
        self.assertEqual(len(redis.writes), 9)
        self.assertTrue(all(write[2] == 7 * 86400 and write[3] for write in redis.writes))
        self.assertEqual(consumer.commits[-1][0].offset(), 8)
        self.assertFalse(consumer.commits[-1][1])

        resolved_time = "2026-12-21T08:00:05.000Z"
        resolved = [alert(i + 1, transition="resolved", event_time=resolved_time, resolved_at=resolved_time,
                          sensor_type=sensor, device_id=f"gh01-z1-{sensor}")
                    for i, sensor in enumerate(ZONE_SENSORS)]
        snapshot = self.accept(runner, consumer,
                               *[FakeMessage(value, offset=i + 9) for i, value in enumerate(resolved)])
        self.flush(runner, consumer, snapshot)
        self.assertEqual(client.send_message.call_count, 2)
        self.assertIn("ĐÃ PHỤC HỒI", client.send_message.call_args.args[1])
        self.assertIn("Tóm tắt: 9 cảm biến", client.send_message.call_args.args[1])
        self.assertEqual(consumer.commits[-1][0].offset(), 17)

    def test_group_keeps_highest_severity_and_formats_real_measurements(self):
        runner, consumer, client, _redis = self.make_runner()
        warning = alert(1, rule="threshold", value=39.5, threshold=35, sensor_type="temperature")
        critical = alert(2, rule="threshold", severity="critical", value=42, threshold=40,
                         sensor_type="temperature")
        snapshot = self.accept(runner, consumer, FakeMessage(warning), FakeMessage(critical, offset=1))
        self.flush(runner, consumer, snapshot)
        text = client.send_message.call_args.args[1]
        self.assertIn("CẢNH BÁO MỚI · Nguy hiểm", text)
        self.assertIn("Giá trị: 42 °C", text)
        self.assertIn("Ngưỡng: 40 °C", text)
        self.assertIn("Nhiệt độ không khí", text)

    def test_greenhouse_scope_has_no_control_keyboard(self):
        keyboard_for = MagicMock()
        runner, consumer, client, _redis = self.make_runner(keyboard_for=keyboard_for)
        value = alert(1, zone_id=None, greenhouse_id="gh01", sensor_type="water_level", value=None)
        snapshot = self.accept(runner, consumer, FakeMessage(value))
        self.flush(runner, consumer, snapshot)
        keyboard_for.assert_not_called()
        self.assertIsNone(client.send_message.call_args.kwargs["reply_markup"])
        self.assertNotIn("Zone:", client.send_message.call_args.args[1])


class FilteringAndDedupeTest(AlertRunnerHarness):
    def test_replay_stale_and_web_filtered_events_are_committed_without_sending(self):
        settings = {
            "enabled": True, "chat_id": "chat", "severities": ["warning"],
            "rules": ["device_silent"], "notify_resolved": False,
        }
        runner, consumer, client, _redis = self.make_runner(settings=settings)
        old = (NOW - timedelta(seconds=601)).isoformat().replace("+00:00", "Z")
        values = [
            alert(1, greenhouse_id="gh11"),
            alert(2, greenhouse_id="gh21"),
            alert(3, event_time=old),
            alert(4, severity="critical"),
            alert(5, rule="leak"),
            alert(6, transition="resolved"),
        ]
        snapshot = self.accept(runner, consumer, *[FakeMessage(value, offset=i) for i, value in enumerate(values)])
        self.flush(runner, consumer, snapshot)
        client.send_message.assert_not_called()
        self.assertEqual(consumer.commits[-1][0].offset(), 5)

    def test_empty_rule_filter_disables_matching_notifications(self):
        settings = {"enabled": True, "chat_id": "chat", "severities": [], "rules": [], "notify_resolved": True}
        runner, consumer, client, _redis = self.make_runner(settings=settings)
        snapshot = self.accept(runner, consumer, FakeMessage(alert()))
        self.flush(runner, consumer, snapshot)
        client.send_message.assert_not_called()
        self.assertEqual(consumer.commits[-1][0].offset(), 0)

    def test_redis_duplicate_and_pending_duplicate_do_not_send_again(self):
        runner, consumer, client, redis = self.make_runner()
        snapshot = self.accept(runner, consumer, FakeMessage(alert(), offset=0), FakeMessage(alert(), offset=1))
        self.flush(runner, consumer, snapshot)
        self.assertEqual(client.send_message.call_count, 1)
        self.assertNotIn("Tóm tắt:", client.send_message.call_args.args[1])
        self.assertEqual(consumer.commits[-1][0].offset(), 1)

        second_consumer = FakeConsumer()
        second = TelegramAlertRunner(client=client, redis=redis, consumer_factory=lambda: second_consumer,
                                     settings=lambda: dict(self.settings), batch_window_s=0,
                                     min_send_interval_s=0, clock=lambda: NOW)
        snapshot = second._snapshot()
        second._process_with_retry(second_consumer, FakeMessage(alert(), offset=9), snapshot)
        second._flush_ready(snapshot)
        second._commit_ready(second_consumer)
        self.assertEqual(client.send_message.call_count, 1)
        self.assertEqual(second_consumer.commits[-1][0].offset(), 9)

    def test_invalid_records_are_skipped_and_committed(self):
        runner, consumer, client, _redis = self.make_runner()
        snapshot = self.accept(runner, consumer, FakeMessage(b"not-json"), FakeMessage(alert(1, alert_id="bad"), 1))
        self.flush(runner, consumer, snapshot)
        client.send_message.assert_not_called()
        self.assertEqual(consumer.commits[-1][0].offset(), 1)


class RetryAndOffsetTest(AlertRunnerHarness):
    def test_429_honors_retry_after_and_does_not_mark_or_commit_early(self):
        now = [100.0]
        client = MagicMock()
        client.send_message.side_effect = [
            TelegramError("rate limited", retry_after_s=3, retryable=True, status=429),
            {"message_id": 2},
        ]
        runner, consumer, client, redis = self.make_runner(client=client, monotonic=lambda: now[0])
        snapshot = self.accept(runner, consumer, FakeMessage(alert(), offset=0),
                               FakeMessage(alert(2, event_time="2026-12-20T07:00:00Z"), offset=1),
                               FakeMessage(alert(3, event_time="2026-12-20T07:00:00Z"), partition=1, offset=4))
        for batch in runner._batches.values():
            batch.created_at -= runner.batch_window_s

        self.assertEqual(runner._flush_ready(snapshot), 3)
        runner._commit_ready(consumer)
        self.assertEqual(client.send_message.call_count, 1)
        self.assertEqual(redis.writes, [])
        self.assertEqual([(item[0].partition(), item[0].offset()) for item in consumer.commits], [(1, 4)])

        now[0] += 2
        self.assertEqual(runner._flush_ready(snapshot), 1)
        self.assertEqual(client.send_message.call_count, 1)
        now[0] += 1
        runner._flush_ready(snapshot)
        runner._commit_ready(consumer)
        self.assertEqual(client.send_message.call_count, 2)
        self.assertEqual(len(redis.writes), 1)
        self.assertIn((0, 1), [(item[0].partition(), item[0].offset()) for item in consumer.commits])

    def test_timeout_failure_leaves_offset_uncommitted_until_success(self):
        client = MagicMock()
        client.send_message.side_effect = [TelegramError("timeout", retryable=True), {"message_id": 3}]
        runner, consumer, client, redis = self.make_runner(client=client)
        snapshot = self.accept(runner, consumer, FakeMessage(alert()))
        self.flush(runner, consumer, snapshot)
        self.assertEqual(consumer.commits, [])
        self.assertEqual(redis.writes, [])

        for batch in runner._batches.values():
            batch.next_attempt = 0
        runner._next_send_at = 0
        self.flush(runner, consumer, snapshot)
        self.assertEqual(client.send_message.call_count, 2)
        self.assertEqual(consumer.commits[-1][0].offset(), 0)
        self.assertEqual(len(redis.writes), 1)

    def test_settings_are_applied_again_before_delayed_send(self):
        runner, consumer, client, redis = self.make_runner()
        snapshot = self.accept(runner, consumer, FakeMessage(alert()))
        self.settings["rules"] = []
        changed = runner._snapshot()
        self.flush(runner, consumer, changed)
        client.send_message.assert_not_called()
        self.assertEqual(redis.writes, [])
        self.assertEqual(consumer.commits[-1][0].offset(), 0)


class RunnerLifecycleTest(AlertRunnerHarness):
    def test_disabled_runner_does_not_create_or_poll_consumer_and_stops(self):
        settings = {"enabled": False, "chat_id": "", "severities": ["warning"], "rules": [], "notify_resolved": True}
        runner, consumer, client, _redis = self.make_runner(settings=settings)
        runner.start()
        time.sleep(0.05)
        self.assertFalse(consumer.polled.is_set())
        runner.stop()
        runner.join(timeout=1)
        self.assertFalse(runner.is_alive())
        client.send_message.assert_not_called()

    def test_active_runner_subscribes_and_stops_cleanly(self):
        runner, consumer, _client, _redis = self.make_runner()
        runner.start()
        self.assertTrue(consumer.polled.wait(1))
        self.assertEqual(consumer.subscriptions, [["iot.alerts"]])
        runner.stop()
        runner.join(timeout=1)
        self.assertFalse(runner.is_alive())
        self.assertTrue(consumer.closed)

    def test_stop_interrupts_retry_wait(self):
        client = MagicMock()
        client.send_message.side_effect = TelegramError("rate limited", retry_after_s=100, retryable=True)
        message = FakeMessage(alert())
        runner, consumer, client, _redis = self.make_runner(messages=[message], client=client)
        runner.batch_window_s = 0
        runner.start()
        deadline = time.monotonic() + 1
        while client.send_message.call_count == 0 and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual(client.send_message.call_count, 1)
        runner.stop()
        runner.join(timeout=1)
        self.assertFalse(runner.is_alive())
        self.assertTrue(consumer.closed)
        self.assertEqual(consumer.commits, [])


if __name__ == "__main__":
    unittest.main()
