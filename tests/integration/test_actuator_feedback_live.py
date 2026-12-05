"""ActuatorFeedback trên Redis THẬT: Lua cập nhật lệnh/trạng thái bơm và quét lệnh quá hạn. Mặc định skip.

    docker run -d --rm --name core-ops-redis-test -p 127.0.0.1:16379:6379 redis:7.2.4
    REDIS_TEST_URL=redis://127.0.0.1:16379/15 python3 -m unittest discover -s tests/integration -v

Không trỏ vào Redis đang dùng: test ghi và xóa `cmd:itest-*` và `gh:gh99:*`.
"""
import json
import os
import pathlib
import sys
import unittest
from datetime import datetime, timedelta, timezone

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations'
sys.path.insert(0, str(CORE_PATH))

REDIS_URL = os.getenv('REDIS_TEST_URL')
NOW = datetime(2026, 12, 5, 8, 0, 0, tzinfo=timezone.utc)

if REDIS_URL:
    import redis
    from src.adapters.bigdata.actuator_feedback import ActuatorFeedback
    from src.adapters.bigdata.pump_commands import PumpCommandService


class OkProducer:
    def produce(self, topic, key, value, on_delivery):
        self._cb = on_delivery

    def flush(self, _timeout):
        self._cb(None, None)
        return 0


def envelope(kind, payload, zone="z1"):
    return json.dumps({"envelope_version": 1, "mqtt_topic": f"greenhouse/gh99/{zone}/actuator/pump/{kind}",
                       "key": f"gh99-{zone}", "key_source": "topic", "parse_error": None,
                       "payload_encoding": "text", "payload": json.dumps(payload)}).encode()


def state(state_value, seq, event_time, command_id=None):
    return envelope("state", {"command_id": command_id, "state": state_value, "event_time": event_time,
                              "boot_id": "b1", "seq": seq})


def result(command_id, value, reason=None):
    return envelope("result", {"command_id": command_id, "result": value, "reason": reason,
                               "event_time": "2026-12-05T08:00:01Z", "boot_id": "b1", "seq": 1})


@unittest.skipUnless(REDIS_URL, 'Đặt REDIS_TEST_URL để chạy test live (xem docstring)')
class ActuatorFeedbackLiveTest(unittest.TestCase):
    def setUp(self):
        self.raw = redis.Redis.from_url(REDIS_URL, decode_responses=True)
        self.raw.ping()
        self.cleanup()
        self.clock = [NOW]
        self.feedback = ActuatorFeedback(self.raw, clock=lambda: self.clock[0], no_result_grace_s=10)
        ids = iter(f"itest-{i}" for i in range(100))
        self.commands = PumpCommandService(self.raw, OkProducer(), clock=lambda: self.clock[0], new_id=lambda: next(ids))

    def tearDown(self):
        self.cleanup()

    def cleanup(self):
        for key in list(self.raw.scan_iter("cmd:itest-*")) + list(self.raw.scan_iter("gh:gh99:*")):
            self.raw.delete(key)

    def test_result_moves_pending_once(self):
        cmd = self.commands.send("gh99", "z1", "on", 30)["command_id"]
        self.assertEqual(self.feedback.handle(result(cmd, "applied")), "result_applied")
        self.assertEqual(self.feedback.handle(result(cmd, "rejected", "invalid_duration")), "result_already_final")
        got = self.commands.get(cmd)
        self.assertEqual((got["status"], got["reason"]), ("applied", None))

    def test_rejected_keeps_reason_and_unknown_command_is_ignored(self):
        cmd = self.commands.send("gh99", "z1", "on", 30)["command_id"]
        self.feedback.handle(result(cmd, "rejected", "local_controller"))
        self.assertEqual(self.commands.get(cmd)["reason"], "local_controller")
        self.assertEqual(self.feedback.handle(result("itest-not-ours", "applied")), "result_unknown_command")
        self.assertFalse(self.raw.exists("cmd:itest-not-ours"))

    def test_sweep_marks_no_result_and_late_result_still_wins(self):
        cmd = self.commands.send("gh99", "z1", "on", 30)["command_id"]  # expires_at = NOW + 60 s
        self.clock[0] = NOW + timedelta(seconds=65)
        self.assertEqual(self.feedback.sweep(), 0)  # còn trong grace 10 s
        self.clock[0] = NOW + timedelta(seconds=71)
        self.assertEqual(self.feedback.sweep(), 1)
        got = self.commands.get(cmd)
        self.assertEqual((got["status"], got["reason"]), ("failed", "no_result"))
        self.assertEqual(self.feedback.sweep(), 0)
        self.assertEqual(self.feedback.handle(result(cmd, "applied")), "result_applied")  # thiết bị trả lời muộn
        self.assertEqual(self.commands.get(cmd)["status"], "applied")

    def test_state_is_monotonic(self):
        key = "gh:gh99:z:z1:actuator:pump:state"
        self.assertEqual(self.feedback.handle(state("on", 2, "2026-12-05T08:00:02+00:00", "c-1")), "state_updated")
        self.assertEqual(self.feedback.handle(state("off", 1, "2026-12-05T08:00:01Z")), "state_stale")  # retained cũ
        self.assertEqual(self.feedback.handle(state("off", 2, "2026-12-05T08:00:02Z")), "state_stale")  # trùng
        stored = self.raw.hgetall(key)
        self.assertEqual((stored["state"], stored["command_id"], stored["event_time"], stored["seq"]),
                         ("on", "c-1", "2026-12-05T08:00:02.000Z", "2"))
        self.assertEqual(self.feedback.handle(state("off", 3, "2026-12-05T08:00:20Z")), "state_updated")
        self.assertEqual(self.raw.hget(key, "state"), "off")
        self.assertEqual(self.raw.hget(key, "command_id"), "")

    def test_core_adapter_reads_confirmed_state(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from src.adapters.cloud.adafruit.bigdata_adapter import BigDataAdafruitAdapter
        from src.infrastructure.database import connections

        self.feedback.handle(state("on", 5, "2026-12-05T08:00:05Z"))
        with patch.object(connections, 'get_redis_client', return_value=SimpleNamespace(redis=self.raw)):
            adapter = BigDataAdafruitAdapter(greenhouse_id="gh99", zone_id="z1")
            self.assertTrue(adapter.get_actuator_state())


if __name__ == '__main__':
    unittest.main()
