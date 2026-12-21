"""Unit test cho Telegram mức 2: tự liên kết /link <code>, đa chat/DM, fan-out cảnh báo và cách ly lỗi chat bị chặn."""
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

from src.adapters.telegram_access import HttpAuthUserLookup, TelegramAccessChecker  # noqa: E402
from src.adapters.telegram_alerts import ALERT_RULES, TelegramAlertRunner  # noqa: E402
from src.adapters.telegram_bot import TelegramBotRunner  # noqa: E402
from src.adapters.telegram_client import TelegramError  # noqa: E402
from src.infrastructure.telegram_runtime import TelegramRuntime  # noqa: E402


NOW = datetime(2026, 12, 21, 9, 0, 0, tzinfo=timezone.utc)
EVENT_TIME = "2026-12-21T09:00:00.000Z"


def make_alert(number=1, **overrides):
    transition = overrides.get("transition", "opened")
    event_time = overrides.get("event_time", EVENT_TIME)
    doc = {
        "schema_version": 1,
        "alert_id": f"{number:024x}",
        "transition": transition,
        "greenhouse_id": "gh01",
        "zone_id": "z1",
        "device_id": f"gh01-z1-dev-{number}",
        "sensor_type": "temperature",
        "rule": "leak",
        "severity": "critical",
        "value": 12.5,
        "threshold": 5.0,
        "message": "Nghi rò rỉ",
        "started_at": EVENT_TIME,
        "event_time": event_time,
        "resolved": transition == "resolved",
        "resolved_at": event_time if transition == "resolved" else None,
    }
    doc.update(overrides)
    return doc


class FakeMessage:
    def __init__(self, value, offset=0, partition=0, topic="iot.alerts"):
        self._value = json.dumps(value, ensure_ascii=False).encode("utf-8")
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


class FakeRedisSimple:
    def __init__(self):
        self.values = {}
        self.hashes = {}

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value, nx=False, ex=None, px=None):
        if nx and key in self.values:
            return False
        self.values[key] = str(value)
        return True

    def incr(self, key):
        cur = int(self.values.get(key) or 0) + 1
        self.values[key] = str(cur)
        return cur

    def delete(self, key):
        self.values.pop(key, None)
        self.hashes.pop(key, None)
        return 1

    def hset(self, key, mapping=None):
        bucket = self.hashes.setdefault(key, {})
        for k, v in (mapping or {}).items():
            bucket[str(k)] = str(v)
        return 1

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def expire(self, _key, _seconds):
        return True

    def register_script(self, script):
        def _run(keys=(), args=()):
            key = keys[0]
            if "PEXPIRE" in script:
                return 1 if self.values.get(key) == args[0] else 0
            if "DEL" in script and "HGET" not in script:
                if self.values.get(key) == args[0]:
                    self.values.pop(key, None)
                    return 1
                return 0
            if "tonumber(ARGV[1]) > tonumber(cur)" in script:
                cur = self.values.get(key)
                if cur is None or int(args[0]) > int(cur):
                    self.values[key] = str(args[0])
                    return 1
                return 0
            rec = self.hashes.get(key)
            if not rec:
                return ["missing"]
            if "status', 'used" in script:
                if rec.get("telegram_user_id") != args[0] or rec.get("chat_id") != args[1]:
                    return ["mismatch"]
                if rec.get("status") != "pending":
                    return ["already_used"]
                rec["status"] = "used"
                return ["ok", rec.get("idempotency_key", "")]
            if rec.get("telegram_user_id") != args[0] or rec.get("chat_id") != args[1]:
                return ["mismatch"]
            self.hashes.pop(key, None)
            return ["ok"]
        return _run


class FakeConsumer:
    def __init__(self):
        self.commits = []

    def commit(self, message=None, asynchronous=False):
        self.commits.append((message.partition(), message.offset(), asynchronous))


class FakeHttpResponse:
    def __init__(self, status, body):
        self.status = status
        self._bytes = json.dumps(body).encode("utf-8")

    def read(self):
        return self._bytes

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self, responder):
        self.responder = responder
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append((req, timeout))
        return self.responder(req)


class FakeAuthLookup:
    def __init__(self):
        self.bindings = {}  # (chat_id, tg_user_id) -> {userId, isActive, role, userFound}
        self.codes = {}     # normalized code -> {userId, role, isActive}
        self.targets = []
        self.stats = {"linked_chats": 0, "linked_users": 0, "active_alert_targets": 0}

    def resolve_binding(self, chat_id, telegram_user_id):
        return self.bindings.get((str(chat_id), str(telegram_user_id)))

    def consume_link_code(self, code, telegram_user_id, chat_id, chat_type="private", chat_title="", telegram_username=""):
        norm = code.upper().replace("-", "")
        entry = self.codes.get(norm)
        if not entry:
            return {"ok": False, "error": "invalid_or_expired_code"}
        if not entry["isActive"]:
            return {"ok": False, "error": "account_inactive"}
        for (_c, tg), existing in self.bindings.items():
            if tg == str(telegram_user_id) and existing["userId"] != entry["userId"]:
                return {"ok": False, "error": "telegram_user_already_linked"}
        self.codes.pop(norm, None)
        self.bindings[(str(chat_id), str(telegram_user_id))] = {
            "userId": entry["userId"],
            "isActive": True,
            "role": entry["role"],
            "userFound": True,
        }
        return {"ok": True, "userId": entry["userId"], "role": entry["role"]}

    def unlink_binding(self, telegram_user_id, chat_id):
        return self.bindings.pop((str(chat_id), str(telegram_user_id)), None) is not None

    def list_alert_targets(self):
        return list(self.targets)

    def get_link_stats(self):
        return dict(self.stats)


class TelegramMultiChatHttpClientTest(unittest.TestCase):
    def test_http_lookup_endpoints_for_multichat(self):
        def respond(req):
            if req.full_url.endswith("/internal/telegram/resolve?chatId=-1001&telegramUserId=42"):
                return FakeHttpResponse(200, {"linked": True, "userId": "u1", "isActive": True, "role": "manager", "userFound": True})
            if req.full_url.endswith("/internal/telegram/link/consume"):
                return FakeHttpResponse(200, {"userId": "u1", "role": "user", "link": {"chatId": "42"}})
            if req.full_url.endswith("/internal/telegram/unlink"):
                return FakeHttpResponse(200, {"removed": True})
            if req.full_url.endswith("/internal/telegram/targets"):
                return FakeHttpResponse(200, {"targets": [{"chatId": "42", "severities": ["critical"]}]})
            if req.full_url.endswith("/internal/telegram/stats"):
                return FakeHttpResponse(200, {"linkedChats": 3, "linkedUsers": 2, "activeAlertTargets": 3})
            raise AssertionError(req.full_url)

        opener = FakeOpener(respond)
        client = HttpAuthUserLookup("http://user_auth_service:3001", "s2s-secret", opener=opener)
        self.assertEqual(client.resolve_binding("-1001", "42")["role"], "manager")
        self.assertTrue(client.consume_link_code("ABCD1234EF", "42", "42")["ok"])
        self.assertTrue(client.unlink_binding("42", "42"))
        self.assertEqual(len(client.list_alert_targets()), 1)
        self.assertEqual(client.get_link_stats(), {"linked_chats": 3, "linked_users": 2, "active_alert_targets": 3})


class TelegramMultiChatBotTest(unittest.TestCase):
    def _make_bot(self, auth_lookup, client, factory=None, settings=None, bot_username="SmartWaterBot"):
        redis = FakeRedisSimple()
        access = TelegramAccessChecker(user_map={}, auth_lookup=auth_lookup, auth_configured=True)
        runner = TelegramBotRunner(
            client=client,
            redis=redis,
            factory=factory or MagicMock(),
            settings=settings or (lambda: {"enabled": True, "chat_id": ""}),
            access_checker=access,
            bot_username=bot_username,
            clock=lambda: NOW,
        )
        runner._has_lease = True
        redis.set("telegram:bot:lease", runner.worker_id)
        return runner, redis

    def test_self_link_in_dm_and_group_plus_unlink_and_conflict(self):
        auth = FakeAuthLookup()
        auth.codes["CODEAAAAAA"] = {"userId": "user-a", "role": "user", "isActive": True}
        auth.codes["CODEBBBBBB"] = {"userId": "user-b", "role": "manager", "isActive": True}
        auth.codes["CODEAAAAA2"] = {"userId": "user-a", "role": "user", "isActive": True}
        sent = []
        client = MagicMock()
        client.send_message.side_effect = lambda chat_id, text, reply_markup=None: sent.append((str(chat_id), text))
        client.answer_callback_query.return_value = True

        bot, _redis = self._make_bot(auth, client)
        # Bot phải sẵn sàng chạy ngay cả khi TELEGRAM_CHAT_ID trống.
        self.assertEqual(bot._snapshot(), (True, ""))

        # /start <CODE> hoạt động trong DM.
        bot._handle_message(
            {
                "text": "/start CODEAAAAAA",
                "date": NOW.timestamp(),
                "chat": {"id": 1001, "type": "private"},
                "from": {"id": 1001, "first_name": "Alice", "is_bot": False},
            },
            expected_chat_id="",
        )
        self.assertIn("Đã liên kết SmartWater", sent[-1][1])
        self.assertEqual(sent[-1][0], "1001")

        # Cùng user-a liên kết thêm 1 group bằng /link@SmartWaterBot <CODE>.
        bot._handle_message(
            {
                "text": "/link@SmartWaterBot CODEAAAAA2",
                "date": NOW.timestamp(),
                "chat": {"id": -100555, "type": "supergroup", "title": "GH01"},
                "from": {"id": 1001, "is_bot": False},
            },
            expected_chat_id="",
        )
        self.assertEqual(sent[-1][0], "-100555")
        self.assertIn("nhóm (GH01)", sent[-1][1])

        # Telegram ID 1001 không thể liên kết đè sang user-b.
        bot._handle_message(
            {
                "text": "/link CODEBBBBBB",
                "date": NOW.timestamp(),
                "chat": {"id": 1001, "type": "private"},
                "from": {"id": 1001, "is_bot": False},
            },
            expected_chat_id="",
        )
        self.assertIn("đã được liên kết với một tài khoản SmartWater khác", sent[-1][1])

        # Hủy liên kết ở group không làm mất liên kết DM.
        bot._handle_message(
            {
                "text": "/unlink",
                "date": NOW.timestamp(),
                "chat": {"id": -100555, "type": "supergroup"},
                "from": {"id": 1001, "is_bot": False},
            },
            expected_chat_id="",
        )
        self.assertIn("Đã hủy liên kết", sent[-1][1])
        self.assertIn(("1001", "1001"), auth.bindings)
        self.assertNotIn(("-100555", "1001"), auth.bindings)

    def test_pump_confirmation_is_bound_to_originating_chat_and_replies_to_actual_chat(self):
        auth = FakeAuthLookup()
        auth.bindings[("2001", "2001")] = {"userId": "mgr-1", "isActive": True, "role": "manager", "userFound": True}
        auth.bindings[("-100888", "2001")] = {"userId": "mgr-1", "isActive": True, "role": "manager", "userFound": True}

        sent = []
        client = MagicMock()
        client.send_message.side_effect = lambda chat_id, text, reply_markup=None: sent.append((str(chat_id), text, reply_markup))
        client.answer_callback_query.return_value = True
        pump_svc = MagicMock()
        pump_svc.send.return_value = {"command_id": "cmd-1", "status": "applied"}
        factory = MagicMock()
        factory.create_pump_command_service.return_value = pump_svc
        factory.command_status_reader.return_value.get.return_value = {"command_id": "cmd-1", "status": "applied"}

        bot, _redis = self._make_bot(auth, client, factory=factory)

        # Tạo yêu cầu tắt bơm trong DM 2001.
        bot._handle_callback(
            {
                "id": "cb-1",
                "data": "pmp:ask:gh01:z1:off:0",
                "message": {"chat": {"id": 2001, "type": "private"}},
                "from": {"id": 2001, "is_bot": False},
            },
            expected_chat_id="",
        )
        self.assertEqual(sent[-1][0], "2001")
        ok_data = sent[-1][2]["inline_keyboard"][0][0]["callback_data"]

        # Cố xác nhận từ group -100888 -> phải bị từ chối!
        bot._handle_callback(
            {
                "id": "cb-2",
                "data": ok_data,
                "message": {"chat": {"id": -100888, "type": "supergroup"}},
                "from": {"id": 2001, "is_bot": False},
            },
            expected_chat_id="",
        )
        pump_svc.send.assert_not_called()

        # Xác nhận đúng từ DM 2001 -> thành công và phản hồi về đúng DM 2001!
        bot._handle_callback(
            {
                "id": "cb-3",
                "data": ok_data,
                "message": {"chat": {"id": 2001, "type": "private"}},
                "from": {"id": 2001, "is_bot": False},
            },
            expected_chat_id="",
        )
        pump_svc.send.assert_called_once()
        self.assertEqual(sent[-1][0], "2001")


class TelegramMultiChatAlertsTest(unittest.TestCase):
    def test_fanout_per_chat_filters_group_dedupe_and_skips_blocked_chat(self):
        sent = []

        def send_msg(chat_id, text, reply_markup=None):
            if str(chat_id) == "blocked-user":
                raise TelegramError("Telegram HTTP 403: bot was blocked by the user", retryable=False, status=403)
            sent.append((str(chat_id), text))
            return {"message_id": len(sent)}

        client = MagicMock()
        client.send_message.side_effect = send_msg
        redis = FakeRedisSimple()
        consumer = FakeConsumer()
        targets = [
            {"chatId": "dm-gh01", "severities": ["critical"], "rules": ["leak"], "notifyResolved": True, "greenhouses": ["gh01"]},
            {"chatId": "dm-gh02", "severities": ["critical"], "rules": ["leak"], "notifyResolved": True, "greenhouses": ["gh02"]},
            # Hai user cùng liên kết group -100999 -> vẫn chỉ gửi 1 tin hợp nhất filter.
            {"chatId": "-100999", "severities": ["critical"], "rules": ["leak"], "notifyResolved": True, "greenhouses": []},
            {"chatId": "-100999", "severities": ["warning"], "rules": ["leak"], "notifyResolved": False, "greenhouses": []},
            {"chatId": "blocked-user", "severities": ["critical"], "rules": ["leak"], "notifyResolved": True, "greenhouses": []},
        ]
        runner = TelegramAlertRunner(
            client=client,
            redis=redis,
            consumer_factory=lambda: consumer,
            settings=lambda: {"enabled": True, "chat_id": "", "severities": [], "rules": [], "notify_resolved": False},
            targets_provider=lambda: targets,
            batch_window_s=0,
            min_send_interval_s=0,
            clock=lambda: NOW,
        )
        snapshot = runner._snapshot()
        runner._process_with_retry(consumer, FakeMessage(make_alert(1, greenhouse_id="gh01"), offset=0), snapshot)
        runner._flush_ready(snapshot)
        runner._commit_ready(consumer)

        # dm-gh01 và -100999 nhận đúng 1 tin mỗi chat; dm-gh02 bị lọc; blocked-user bị bỏ qua không làm kẹt offset!
        self.assertEqual([chat for chat, _ in sent], ["dm-gh01", "-100999"])
        self.assertEqual(consumer.commits, [(0, 0, False)])


class TelegramMultiChatRuntimeTest(unittest.TestCase):
    def test_runtime_supports_self_link_mode_without_static_chat_id(self):
        class FakeCfg:
            def get(self, path, default=None):
                return {"enabled": True, "severities": ["warning"], "rules": list(ALERT_RULES), "notify_resolved": True}

        factory = MagicMock()
        factory.kafka_bootstrap = "kafka:9092"
        rt = TelegramRuntime(
            factory,
            config_manager=FakeCfg(),
            env={"TELEGRAM_BOT_TOKEN": "12345:FAKE", "TELEGRAM_AUTH_SECRET": "sec", "TELEGRAM_BOT_USERNAME": "@SWBot"},
        )
        fake_access = FakeAuthLookup()
        fake_access.stats = {"linked_chats": 4, "linked_users": 2, "active_alert_targets": 3}
        rt._access_checker = fake_access
        rt._access_checker_sig = ("sec", "", "", "")

        self.assertTrue(rt.settings()["enabled"])
        self.assertEqual(rt.settings()["chat_id"], "")
        status = rt.status()
        self.assertTrue(status["configured"])
        self.assertTrue(status["self_link_configured"])
        self.assertFalse(status["ready_to_send_test"])
        self.assertEqual(status["linked_chats_count"], 4)
        self.assertEqual(status["linked_users_count"], 2)
        self.assertEqual(status["bot_username"], "SWBot")
        self.assertEqual(status["missing"], [])


if __name__ == "__main__":
    unittest.main()
