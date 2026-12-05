"""Lệnh bơm trên Redis THẬT: Lua của ActuatorFeedback (lệnh, trạng thái, quá hạn) và của PumpCommandService
(quyền điều khiển theo ưu tiên, idempotency, hoàn tác khi Kafka lỗi). Mặc định skip.

    docker run -d --rm --name core-ops-redis-test -p 127.0.0.1:16379:6379 redis:7.2.4
    REDIS_TEST_URL=redis://127.0.0.1:16379/15 python3 -m unittest discover -s tests/integration -v

Không trỏ vào Redis đang dùng: test ghi và xóa `cmd:itest-*` và `gh:gh99:*`.
"""
import json
import os
import pathlib
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations'
sys.path.insert(0, str(CORE_PATH))

REDIS_URL = os.getenv('REDIS_TEST_URL')
NOW = datetime(2026, 12, 5, 8, 0, 0, tzinfo=timezone.utc)

if REDIS_URL:
    import redis
    from src.adapters.bigdata.actuator_feedback import ActuatorFeedback
    from src.adapters.bigdata.pump_commands import PumpCommandConflict, PumpCommandService
    from src.core.ports import DependencyUnavailable


class OkProducer:
    def produce(self, topic, key, value, on_delivery):
        self._cb = on_delivery

    def flush(self, _timeout):
        self._cb(None, None)
        return 0


class FailingProducer:
    def produce(self, topic, key, value, on_delivery):
        self._cb = on_delivery

    def flush(self, _timeout):
        self._cb("broker down", None)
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


@unittest.skipUnless(REDIS_URL, 'Đặt REDIS_TEST_URL để chạy test live (xem docstring)')
class PumpControlLiveTest(unittest.TestCase):
    """Quyền điều khiển zone (ADR-0003). Dùng đồng hồ thật vì quyền hết hạn bằng PEXPIREAT của Redis."""

    def setUp(self):
        self.raw = redis.Redis.from_url(REDIS_URL, decode_responses=True)
        self.cleanup()
        self.ids = iter(f"itest-c{i}" for i in range(1000))

    def tearDown(self):
        self.cleanup()

    def cleanup(self):
        for key in list(self.raw.scan_iter("cmd:itest-*")) + list(self.raw.scan_iter("gh:gh99:*")):
            self.raw.delete(key)
        for key in self.raw.scan_iter("cmd:*"):  # lệnh có id uuid5 từ Idempotency-Key
            if self.raw.hget(key, "greenhouse_id") == "gh99":
                self.raw.delete(key)

    def svc(self, producer=None, **kw):
        return PumpCommandService(self.raw, producer or OkProducer(), new_id=lambda: next(self.ids), **kw)

    def holder(self, zone="z1"):
        return self.raw.hget(f"gh:gh99:z:{zone}:pump:control", "actor")

    def test_priority_user_over_schedule_over_auto(self):
        svc = self.svc()
        svc.send("gh99", "z1", "on", 60, actor="auto")
        self.assertEqual(self.holder(), "auto")
        svc.send("gh99", "z1", "on", 60, actor="schedule")  # lịch giành quyền của auto
        self.assertEqual(self.holder(), "schedule")
        with self.assertRaises(PumpCommandConflict) as ctx:
            svc.send("gh99", "z1", "off", actor="auto")
        self.assertEqual(ctx.exception.holder, "schedule")
        svc.send("gh99", "z1", "on", 120, actor="user")
        with self.assertRaises(PumpCommandConflict):
            svc.send("gh99", "z1", "off", actor="schedule")  # lịch không tắt được lần tưới thủ công
        svc.send("gh99", "z1", "off", actor="user")  # OFF thủ công luôn chạy
        control = svc.control("gh99", "z1")
        self.assertEqual((control["actor"], control["action"]), ("user", "off"))
        self.assertGreater(self.raw.pttl("gh:gh99:z:z1:pump:control"), 850_000)  # giữ quyền ~900 s sau OFF

    def test_lower_actor_off_releases_and_hold_expires(self):
        svc = self.svc(expires_s=1, manual_hold_s=1)
        svc.send("gh99", "z1", "on", 30, actor="schedule")
        svc.send("gh99", "z1", "off", actor="schedule")  # lịch/auto tắt thì trả quyền
        self.assertIsNone(self.holder())
        svc.send("gh99", "z1", "off", actor="user")
        with self.assertRaises(PumpCommandConflict):
            svc.send("gh99", "z1", "on", 30, actor="auto")
        time.sleep(1.2)  # hết thời gian giữ quyền
        svc.send("gh99", "z1", "on", 30, actor="auto")
        self.assertEqual(self.holder(), "auto")

    def test_kafka_failure_restores_previous_holder(self):
        first = self.svc().send("gh99", "z1", "on", 60, actor="auto")["command_id"]
        failing = self.svc(FailingProducer())
        for args in (("on", 60, "user"), ("off", None, "schedule")):
            with self.assertRaises(DependencyUnavailable):
                failing.send("gh99", "z1", args[0], args[1], actor=args[2])
            control = failing.control("gh99", "z1")
            self.assertEqual((control["actor"], control["command_id"]), ("auto", first))
        self.assertEqual([k for k in self.raw.scan_iter("cmd:itest-*")], [f"cmd:{first}"])
        with self.assertRaises(DependencyUnavailable):
            self.svc(FailingProducer()).send("gh99", "z2", "on", 60, actor="user")
        self.assertIsNone(self.holder("z2"))  # zone trống vẫn trống sau khi hoàn tác

    def test_idempotency_key_returns_same_command(self):
        svc, feedback = self.svc(), ActuatorFeedback(self.raw)
        first = svc.send("gh99", "z1", "on", 60, idempotency_key="req-42")
        again = svc.send("gh99", "z1", "on", 60, idempotency_key="req-42")
        self.assertEqual((again["command_id"], again["status"], again.get("replayed")), (first["command_id"], "pending", True))
        feedback.handle(result(first["command_id"], "applied"))
        self.assertEqual(svc.send("gh99", "z1", "on", 60, idempotency_key="req-42")["status"], "applied")
        for args in (("on", 90), ("off", None)):
            with self.assertRaises(PumpCommandConflict):
                svc.send("gh99", "z1", args[0], args[1], idempotency_key="req-42")
        other_zone = svc.send("gh99", "z2", "on", 60, idempotency_key="req-42")
        self.assertNotEqual(other_zone["command_id"], first["command_id"])

    def test_commands_that_did_not_apply_give_control_back(self):
        svc, feedback = self.svc(), ActuatorFeedback(self.raw, no_result_grace_s=0)
        rejected = svc.send("gh99", "z1", "on", 60, actor="user")["command_id"]
        feedback.handle(result(rejected, "rejected", "local_controller"))
        self.assertIsNone(self.holder())
        applied = svc.send("gh99", "z1", "on", 60, actor="user")["command_id"]
        feedback.handle(result(applied, "applied"))
        self.assertEqual(self.holder(), "user")
        silent = self.svc(expires_s=0).send("gh99", "z2", "on", 60, actor="user")["command_id"]
        time.sleep(0.05)
        self.assertEqual(feedback.sweep(), 1)
        self.assertEqual(self.raw.hget(f"cmd:{silent}", "rejection_reason"), "no_result")
        self.assertIsNone(self.holder("z2"))


if __name__ == '__main__':
    unittest.main()
