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

from src.adapters.telegram_access import AuthLookupError, HttpAuthUserLookup, TelegramAccessChecker  # noqa: E402
from src.adapters.telegram_alerts import ALERT_RULES, TelegramAlertRunner  # noqa: E402
from src.adapters.telegram_bot import TelegramBotRunner  # noqa: E402
from src.adapters.telegram_client import TelegramClient, TelegramError  # noqa: E402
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
        self.resolve_calls = []
        self.unlink_calls = []
        self.migrations = []
        self.fail_resolve = False
        self.fail_list_chats = False

    def resolve_binding(self, chat_id, telegram_user_id):
        self.resolve_calls.append((str(chat_id), str(telegram_user_id)))
        if self.fail_resolve:
            raise AuthLookupError("auth down")
        return self.bindings.get((str(chat_id), str(telegram_user_id)))

    def list_linked_chats(self):
        if self.fail_list_chats:
            raise AuthLookupError("auth down")
        return sorted({chat_id for (chat_id, _tg) in self.bindings.keys()})

    def migrate_chat(self, old_chat_id, new_chat_id):
        old_s, new_s = str(old_chat_id), str(new_chat_id)
        self.migrations.append((old_s, new_s))
        migrated = 0
        deduplicated = 0
        for (cid, tg), val in list(self.bindings.items()):
            if cid != old_s:
                continue
            self.bindings.pop((cid, tg), None)
            if (new_s, tg) in self.bindings:
                deduplicated += 1
            else:
                self.bindings[(new_s, tg)] = val
                migrated += 1
        return {"migrated": migrated, "deduplicated": deduplicated, "oldChatId": old_s, "newChatId": new_s}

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
        self.unlink_calls.append((str(telegram_user_id), str(chat_id)))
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
            if req.full_url.endswith("/internal/telegram/chats"):
                return FakeHttpResponse(200, {"chatIds": ["-1001", "42"]})
            if req.full_url.endswith("/internal/telegram/chat/migrate"):
                return FakeHttpResponse(200, {"migrated": 1, "deduplicated": 0, "oldChatId": "-123", "newChatId": "-100999"})
            if req.full_url.endswith("/internal/telegram/chat/delivery-error"):
                return FakeHttpResponse(200, {"chatId": "-100888", "errorCode": "bot_kicked", "updated": 1})
            if req.full_url.endswith("/internal/telegram/stats"):
                return FakeHttpResponse(200, {"linkedChats": 3, "linkedUsers": 2, "activeAlertTargets": 3})
            if req.full_url.endswith("/internal/telegram/users/u1/chats"):
                return FakeHttpResponse(200, {"chatIds": ["42", "-1001", "42", "bad id"]})
            if req.full_url.endswith("/internal/telegram/users/locked/chats"):
                return FakeHttpResponse(403, {"error": "Account is inactive"})
            raise AssertionError(req.full_url)

        opener = FakeOpener(respond)
        client = HttpAuthUserLookup("http://user_auth_service:3001", "s2s-secret", opener=opener)
        self.assertEqual(client.resolve_binding("-1001", "42")["role"], "manager")
        self.assertTrue(client.consume_link_code("ABCD1234EF", "42", "42")["ok"])
        self.assertTrue(client.unlink_binding("42", "42"))
        self.assertEqual(len(client.list_alert_targets()), 1)
        self.assertEqual(client.list_linked_chats(), ["-1001", "42"])
        self.assertEqual(client.migrate_chat("-123", "-100999")["migrated"], 1)
        self.assertEqual(client.report_chat_delivery_error("-100888", "bot_kicked", "removed")["updated"], 1)
        self.assertEqual(client.get_link_stats(), {"linked_chats": 3, "linked_users": 2, "active_alert_targets": 3})
        self.assertEqual(client.list_user_chats("u1"), ["42", "-1001"])
        self.assertEqual(client.list_user_chats("locked"), [])
        self.assertEqual(client.list_user_chats("../stats"), [])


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

    def test_unlinked_group_stays_silent_and_skips_auth_lookup_even_when_auth_fails(self):
        auth = FakeAuthLookup()
        auth.bindings[("-100555", "1001")] = {"userId": "user-a", "isActive": True, "role": "user", "userFound": True}
        sent = []
        client = MagicMock()
        client.send_message.side_effect = lambda chat_id, text, reply_markup=None: sent.append((str(chat_id), text))
        bot, _redis = self._make_bot(auth, client)

        # Warm chat index -> random unlinked group -999999 triggers 0 resolve_binding calls and no reply.
        bot._handle_message(
            {
                "text": "/status",
                "date": NOW.timestamp(),
                "chat": {"id": -999999, "type": "group"},
                "from": {"id": 555, "is_bot": False},
            },
            expected_chat_id="",
        )
        bot._handle_message(
            {
                "text": "/unlink",
                "date": NOW.timestamp(),
                "chat": {"id": -999999, "type": "group"},
                "from": {"id": 555, "is_bot": False},
            },
            expected_chat_id="",
        )
        self.assertEqual(auth.resolve_calls, [])
        self.assertEqual(auth.unlink_calls, [])
        self.assertEqual(sent, [])

        # Auth goes down: unlinked group STILL stays silent with 0 resolve_binding calls.
        auth.fail_resolve = True
        auth.fail_list_chats = True
        bot._handle_message(
            {
                "text": "/status",
                "date": NOW.timestamp(),
                "chat": {"id": -888888, "type": "group"},
                "from": {"id": 555, "is_bot": False},
            },
            expected_chat_id="",
        )
        self.assertEqual(auth.resolve_calls, [])
        self.assertEqual(sent, [])

        # Known linked group DOES attempt verification and reports auth failure.
        bot._handle_message(
            {
                "text": "/status",
                "date": NOW.timestamp(),
                "chat": {"id": -100555, "type": "supergroup"},
                "from": {"id": 1001, "is_bot": False},
            },
            expected_chat_id="",
        )
        self.assertEqual(auth.resolve_calls, [("-100555", "1001")])
        self.assertEqual(len(sent), 1)
        self.assertIn("Không thể xác minh quyền", sent[0][1])

        # Cold cache while auth is down: unlinked group stays silent.
        cold_auth = FakeAuthLookup()
        cold_auth.fail_list_chats = True
        cold_auth.fail_resolve = True
        cold_sent = []
        cold_client = MagicMock()
        cold_client.send_message.side_effect = lambda chat_id, text, reply_markup=None: cold_sent.append((str(chat_id), text))
        cold_bot, _ = self._make_bot(cold_auth, cold_client)
        cold_bot._handle_message(
            {
                "text": "/status",
                "date": NOW.timestamp(),
                "chat": {"id": -777777, "type": "group"},
                "from": {"id": 999, "is_bot": False},
            },
            expected_chat_id="",
        )
        self.assertEqual(cold_auth.resolve_calls, [])
        self.assertEqual(cold_sent, [])

        # Fallback lookup without list_linked_chats still suppresses auth_unavailable in unlinked chats.
        class NoIndexLookup:
            def resolve_binding(self, _chat_id, _tg_id):
                raise AuthLookupError("down")

        fallback_checker = TelegramAccessChecker(user_map={}, auth_lookup=NoIndexLookup(), auth_configured=True)
        self.assertEqual(fallback_checker.authorize(-777777, 999, "").reason, "wrong_chat")
        self.assertEqual(fallback_checker.authorize(-100123, 999, "-100123").reason, "auth_unavailable")

    def test_bot_handles_group_to_supergroup_migration_service_messages(self):
        auth = FakeAuthLookup()
        auth.bindings[("-12345", "1001")] = {"userId": "user-a", "isActive": True, "role": "manager", "userFound": True}
        client = MagicMock()
        bot, _redis = self._make_bot(auth, client)

        # Unlinked random group migration is ignored without calling migrate_chat.
        bot._handle_message(
            {
                "chat": {"id": -99999, "type": "group"},
                "migrate_to_chat_id": -10099999,
            },
            expected_chat_id="",
        )
        self.assertEqual(auth.migrations, [])

        # Linked group migration updates auth binding and local chat index.
        bot._handle_message(
            {
                "chat": {"id": -12345, "type": "group"},
                "migrate_to_chat_id": -10012345,
            },
            expected_chat_id="",
        )
        self.assertEqual(auth.migrations, [("-12345", "-10012345")])
        self.assertIn(("-10012345", "1001"), auth.bindings)
        self.assertNotIn(("-12345", "1001"), auth.bindings)
        self.assertTrue(bot.access.is_known_linked_chat("-10012345"))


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

    def test_401_retried_globally_and_payload_400_drops_only_that_batch(self):
        # 401 token sai/thu hồi: lỗi chung nên phải tạm dừng toàn cục, giữ cảnh báo và gửi lại khi token sửa.
        now = [10.0]
        sent = []
        state = {"error": TelegramError("Telegram HTTP 401: Unauthorized", retryable=False, status=401)}

        def send_401(chat_id, text, reply_markup=None):
            if state["error"] is not None:
                raise state["error"]
            sent.append((str(chat_id), text))
            return {"message_id": len(sent)}

        client = MagicMock()
        client.send_message.side_effect = send_401
        redis = FakeRedisSimple()
        consumer = FakeConsumer()
        targets = [
            {"chatId": "chat-1", "severities": ["critical"], "rules": ["leak"], "notifyResolved": True, "greenhouses": []},
            {"chatId": "chat-2", "severities": ["critical"], "rules": ["leak"], "notifyResolved": True, "greenhouses": []},
        ]
        runner = TelegramAlertRunner(
            client=client,
            redis=redis,
            consumer_factory=lambda: consumer,
            settings=lambda: {"enabled": True, "chat_id": "-100000", "severities": ["critical"], "rules": ["leak"], "notify_resolved": True},
            targets_provider=lambda: targets,
            batch_window_s=0,
            min_send_interval_s=0,
            error_backoff_s=5.0,
            clock=lambda: NOW,
            monotonic=lambda: now[0],
        )
        snapshot = runner._snapshot()
        runner._process_with_retry(consumer, FakeMessage(make_alert(1, greenhouse_id="gh01"), offset=0), snapshot)
        delay = runner._flush_ready(snapshot)
        runner._commit_ready(consumer)
        self.assertEqual(delay, 5.0)
        self.assertEqual(client.send_message.call_count, 1)  # global backoff prevented hammering other chats
        self.assertEqual(consumer.commits, [])
        self.assertTrue(runner._has_failed_batch())

        # Sửa token -> cả 3 chat (legacy + chat-1 + chat-2) đều nhận đủ cảnh báo.
        state["error"] = None
        now[0] += 5.0
        runner._flush_ready(snapshot)
        runner._commit_ready(consumer)
        self.assertEqual(sorted(c for c, _ in sent), ["-100000", "chat-1", "chat-2"])
        self.assertEqual(consumer.commits, [(0, 0, False)])

        # 400 lỗi nội dung tin (không phải lỗi chat): gửi lại vẫn lỗi y hệt, nên chỉ bỏ lô đó.
        # Không được tạm dừng toàn cục (sẽ kẹt mãi mọi chat) và không đánh dấu liên kết hỏng (chat vẫn tốt).
        c2 = MagicMock()
        c2.send_message.side_effect = TelegramError("Telegram HTTP 400: Bad Request: message is too long", retryable=False, status=400)
        reporter2 = MagicMock()
        cons2 = FakeConsumer()
        r2 = TelegramAlertRunner(
            client=c2,
            redis=FakeRedisSimple(),
            consumer_factory=lambda: cons2,
            settings=lambda: {"enabled": True, "chat_id": "-100000", "severities": ["critical"], "rules": ["leak"], "notify_resolved": True},
            chat_error_reporter=reporter2,
            batch_window_s=0,
            min_send_interval_s=0,
            error_backoff_s=2.0,
            clock=lambda: NOW,
        )
        snap2 = r2._snapshot()
        r2._process_with_retry(cons2, FakeMessage(make_alert(2, greenhouse_id="gh01"), offset=5), snap2)
        r2._flush_ready(snap2)
        r2._commit_ready(cons2)
        self.assertEqual(c2.send_message.call_count, 1)
        self.assertEqual(cons2.commits, [(0, 5, False)])
        self.assertFalse(r2._has_failed_batch())
        reporter2.assert_not_called()
        self.assertFalse(r2._is_chat_suppressed("-100000"))

    def test_two_chats_real_loop_broken_chat_does_not_block_healthy_chat(self):
        cases = (
            (
                "dynamic_kicked_group_403",
                "-100000",
                "-100999",
                "-100000",
                TelegramError("Telegram HTTP 403: Forbidden: bot was kicked from the supergroup chat", retryable=False, status=403),
                "bot_kicked",
            ),
            (
                "dynamic_chat_not_found_400",
                "-100000",
                "-100777",
                "-100000",
                TelegramError("Telegram HTTP 400: Bad Request: chat not found", retryable=False, status=400),
                "chat_not_found",
            ),
            (
                "legacy_kicked_does_not_block_dm",
                "-100000",
                "-100000",
                "dm-healthy",
                TelegramError("Telegram HTTP 403: Forbidden: bot was kicked from the group chat", retryable=False, status=403),
                "bot_kicked",
            ),
        )
        for name, legacy_chat, broken_chat, healthy_chat, broken_exc, expected_code in cases:
            with self.subTest(case=name):
                messages = [
                    FakeMessage(make_alert(1, greenhouse_id="gh01"), offset=0),
                    FakeMessage(make_alert(2, greenhouse_id="gh01"), offset=1),
                ]
                done_commits = threading.Event()
                reported_event = threading.Event()
                sent_healthy = []
                reported = []
                broken_send_attempts = []
                fail_report_once = [name == "dynamic_kicked_group_403"]

                class LoopConsumer:
                    def __init__(self):
                        self.commits = []
                        self.polls = 0

                    def subscribe(self, _topics):
                        return None

                    def poll(self, timeout=1.0):
                        self.polls += 1
                        if messages:
                            return messages.pop(0)
                        time.sleep(min(timeout, 0.01))
                        return None

                    def commit(self, message=None, asynchronous=False):
                        self.commits.append((message.partition(), message.offset(), asynchronous))
                        if message.offset() == 1:
                            done_commits.set()

                    def close(self):
                        return None

                dynamic_targets = []
                if broken_chat != legacy_chat:
                    dynamic_targets.append(
                        {"chatId": broken_chat, "severities": ["critical"], "rules": ["leak"], "notifyResolved": True, "greenhouses": []}
                    )
                if healthy_chat != legacy_chat:
                    dynamic_targets.append(
                        {"chatId": healthy_chat, "severities": ["critical"], "rules": ["leak"], "notifyResolved": True, "greenhouses": []}
                    )

                def targets_provider():
                    return list(dynamic_targets)

                def report_error(chat_id, code, message):
                    if fail_report_once[0]:
                        fail_report_once[0] = False
                        raise AuthLookupError("auth temporarily down")
                    reported.append((chat_id, code, message))
                    dynamic_targets[:] = [t for t in dynamic_targets if t["chatId"] != chat_id]
                    reported_event.set()

                def send_msg(chat_id, text, reply_markup=None):
                    if str(chat_id) == broken_chat:
                        broken_send_attempts.append(str(chat_id))
                        raise broken_exc
                    sent_healthy.append(str(chat_id))
                    return {"message_id": len(sent_healthy)}

                consumer = LoopConsumer()
                client = MagicMock()
                client.send_message.side_effect = send_msg
                runner = TelegramAlertRunner(
                    client=client,
                    redis=FakeRedisSimple(),
                    consumer_factory=lambda: consumer,
                    settings=lambda: {"enabled": True, "chat_id": legacy_chat, "severities": ["critical"], "rules": ["leak"], "notify_resolved": True},
                    targets_provider=targets_provider,
                    chat_error_reporter=report_error,
                    targets_ttl_s=0.0,
                    batch_window_s=0.0,
                    min_send_interval_s=0.0,
                    error_backoff_s=0.01,
                    poll_timeout_s=0.02,
                    clock=lambda: NOW,
                )
                runner.start()
                try:
                    self.assertTrue(done_commits.wait(timeout=2.0), f"commits={consumer.commits}, sent={sent_healthy}")
                    # Auth lỗi lần đầu thì vòng lặp của runner tự báo lại sau ít nhất 1 giây (nhịp backoff);
                    # chỉ chờ, không gọi chen từ luồng test để tránh báo trùng do hai luồng chạy song song.
                    self.assertTrue(reported_event.wait(timeout=3.0), f"reported={reported}")
                    time.sleep(0.05)
                finally:
                    runner.stop()
                    runner.join(timeout=2.0)

                self.assertEqual(sent_healthy, [healthy_chat, healthy_chat])
                self.assertEqual([off for (_, off, _) in consumer.commits], [0, 1])
                self.assertGreaterEqual(consumer.polls, 2)
                # Chat lỗi bị tạm bỏ qua ở máy trong broken_chat_cooldown_s (mặc định 60 giây): cảnh báo thứ hai
                # không gọi lại Telegram và chỉ báo auth đúng 1 lần, kể cả chat env cũ TELEGRAM_CHAT_ID.
                self.assertEqual(broken_send_attempts, [broken_chat])
                self.assertEqual(len(reported), 1)
                self.assertTrue(all(r[0] == broken_chat and r[1] == expected_code and r[2] for r in reported))

    def test_broken_legacy_chat_is_suppressed_only_until_cooldown_ends(self):
        # Nhóm vận hành TELEGRAM_CHAT_ID bị xóa bot: bỏ qua trong thời gian chờ, hết chờ thì thử lại
        # để tự phục hồi khi bot được thêm lại vào nhóm.
        now = [100.0]
        state = {"kicked": True}
        sent = []

        def send(chat_id, text, reply_markup=None):
            if state["kicked"]:
                raise TelegramError("Telegram HTTP 403: Forbidden: bot was kicked from the group chat", retryable=False, status=403)
            sent.append(str(chat_id))
            return {"message_id": len(sent)}

        client = MagicMock()
        client.send_message.side_effect = send
        reporter = MagicMock()
        consumer = FakeConsumer()
        runner = TelegramAlertRunner(
            client=client,
            redis=FakeRedisSimple(),
            consumer_factory=lambda: consumer,
            settings=lambda: {"enabled": True, "chat_id": "-100000", "severities": ["critical"], "rules": ["leak"], "notify_resolved": True},
            chat_error_reporter=reporter,
            broken_chat_cooldown_s=60.0,
            batch_window_s=0,
            min_send_interval_s=0,
            clock=lambda: NOW,
            monotonic=lambda: now[0],
        )
        snapshot = runner._snapshot()

        def deliver(number, offset):
            runner._process_with_retry(consumer, FakeMessage(make_alert(number, greenhouse_id="gh01"), offset=offset), snapshot)
            runner._flush_ready(snapshot)
            runner._commit_ready(consumer)

        deliver(1, 0)
        self.assertEqual(client.send_message.call_count, 1)
        self.assertEqual(reporter.call_count, 1)
        self.assertEqual(reporter.call_args[0][:2], ("-100000", "bot_kicked"))
        self.assertTrue(runner._is_chat_suppressed("-100000"))

        # Trong thời gian chờ: không gọi Telegram nhưng vẫn commit offset.
        now[0] += 30.0
        deliver(2, 1)
        self.assertEqual(client.send_message.call_count, 1)
        self.assertEqual([offset for (_, offset, _) in consumer.commits], [0, 1])

        # Hết chờ và bot đã được thêm lại: cảnh báo mới tới nhóm vận hành bình thường.
        now[0] += 31.0
        state["kicked"] = False
        deliver(3, 2)
        self.assertEqual(sent, ["-100000"])
        self.assertEqual(reporter.call_count, 1)
        self.assertEqual([offset for (_, offset, _) in consumer.commits], [0, 1, 2])
        self.assertFalse(runner._is_chat_suppressed("-100000"))

    def test_supergroup_migration_in_send_message_and_client_error_parsing(self):
        # TelegramClient trích xuất parameters.migrate_to_chat_id.
        url = "https://api.telegram.org/bot123:TOK/sendMessage"
        import io
        import urllib.error
        body = json.dumps({
            "ok": False,
            "error_code": 400,
            "description": "Bad Request: group chat was upgraded to a supergroup chat",
            "parameters": {"migrate_to_chat_id": -100999888},
        }).encode("utf-8")
        http_err = urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(body))
        tc = TelegramClient("123:TOK", opener=lambda _req, timeout=None: (_ for _ in ()).throw(http_err))
        with self.assertRaises(TelegramError) as caught:
            tc.send_message("-12345", "hello")
        self.assertEqual(caught.exception.migrate_to_chat_id, "-100999888")

        # TelegramAlertRunner chuyển hướng, gửi ngay tới ID mới, lưu DB (hoặc thử lại nếu auth lỗi).
        now = [20.0]
        sent = []
        migrations = []
        fail_migrator = [True]

        def migrator(old_id, new_id):
            if fail_migrator[0]:
                raise AuthLookupError("auth down")
            migrations.append((old_id, new_id))

        def send_msg(chat_id, text, reply_markup=None):
            if str(chat_id) == "-12345":
                raise TelegramError(
                    "Telegram HTTP 400: Bad Request: group chat was upgraded to a supergroup chat",
                    retryable=False,
                    status=400,
                    migrate_to_chat_id="-100999888",
                )
            sent.append((str(chat_id), text))
            return {"message_id": len(sent)}

        client = MagicMock()
        client.send_message.side_effect = send_msg
        redis = FakeRedisSimple()
        consumer = FakeConsumer()
        targets = [{"chatId": "-12345", "severities": ["critical"], "rules": ["leak"], "notifyResolved": True, "greenhouses": []}]
        runner = TelegramAlertRunner(
            client=client,
            redis=redis,
            consumer_factory=lambda: consumer,
            settings=lambda: {"enabled": True, "chat_id": "", "severities": [], "rules": [], "notify_resolved": True},
            targets_provider=lambda: targets,
            chat_migrator=migrator,
            batch_window_s=0,
            min_send_interval_s=0,
            error_backoff_s=2.0,
            clock=lambda: NOW,
            monotonic=lambda: now[0],
        )
        snapshot = runner._snapshot()
        runner._process_with_retry(consumer, FakeMessage(make_alert(1, greenhouse_id="gh01"), offset=0), snapshot)
        runner._flush_ready(snapshot)
        runner._commit_ready(consumer)
        self.assertEqual([c for c, _ in sent], ["-100999888"])
        self.assertEqual(consumer.commits, [(0, 0, False)])
        # Auth lỗi lúc migrate -> được xếp hàng thử lại, sau khi auth lên thì cập nhật DB thành công.
        self.assertEqual(migrations, [])
        fail_migrator[0] = False
        now[0] += 3.0
        runner._flush_ready(snapshot)
        self.assertEqual(migrations, [("-12345", "-100999888")])

        # Alert tiếp theo đi thẳng tới -100999888 (không gọi -12345 nữa).
        calls_before = client.send_message.call_count
        runner._process_with_retry(consumer, FakeMessage(make_alert(2, greenhouse_id="gh01"), offset=1), snapshot)
        runner._flush_ready(snapshot)
        self.assertEqual(client.send_message.call_count, calls_before + 1)
        self.assertEqual(client.send_message.call_args.args[0], "-100999888")

        # Legacy TELEGRAM_CHAT_ID nâng cấp lên supergroup vẫn tự chuyển hướng dù không có chat_migrator.
        legacy_sent = []

        def legacy_send(chat_id, text, reply_markup=None):
            if str(chat_id) == "-111":
                raise TelegramError(
                    "Telegram HTTP 400: Bad Request: group chat was upgraded to a supergroup chat",
                    retryable=False,
                    status=400,
                    migrate_to_chat_id="-100111222",
                )
            legacy_sent.append(str(chat_id))
            return {"message_id": len(legacy_sent)}

        legacy_client = MagicMock()
        legacy_client.send_message.side_effect = legacy_send
        legacy_consumer = FakeConsumer()
        legacy_runner = TelegramAlertRunner(
            client=legacy_client,
            redis=FakeRedisSimple(),
            consumer_factory=lambda: legacy_consumer,
            settings=lambda: {"enabled": True, "chat_id": "-111", "severities": ["critical"], "rules": ["leak"], "notify_resolved": True},
            batch_window_s=0,
            min_send_interval_s=0,
            clock=lambda: NOW,
        )
        lsnap = legacy_runner._snapshot()
        legacy_runner._process_with_retry(legacy_consumer, FakeMessage(make_alert(3, greenhouse_id="gh01"), offset=0), lsnap)
        legacy_runner._flush_ready(lsnap)
        legacy_runner._commit_ready(legacy_consumer)
        self.assertEqual(legacy_sent, ["-100111222"])
        self.assertEqual(legacy_consumer.commits, [(0, 0, False)])

    def test_redis_error_mid_accept_does_not_mark_record_done_while_batch_pending(self):
        alert_doc = make_alert(1, greenhouse_id="gh01")
        chat2_key = TelegramAlertRunner._dedupe_key(alert_doc, "chat-2")

        class FlakyRedis(FakeRedisSimple):
            def __init__(self):
                super().__init__()
                self.fail_once = True

            def get(self, key):
                if key == chat2_key and self.fail_once:
                    self.fail_once = False
                    raise RuntimeError("redis blip")
                return super().get(key)

        redis = FlakyRedis()
        # chat-2 đã được đánh dấu trước đó (sau khi Redis phục hồi).
        redis.values[chat2_key] = "1"
        client = MagicMock()
        client.send_message.return_value = {"message_id": 1}
        consumer = FakeConsumer()
        targets = [
            {"chatId": "chat-1", "severities": ["critical"], "rules": ["leak"], "notifyResolved": True, "greenhouses": []},
            {"chatId": "chat-2", "severities": ["critical"], "rules": ["leak"], "notifyResolved": True, "greenhouses": []},
        ]
        runner = TelegramAlertRunner(
            client=client,
            redis=redis,
            consumer_factory=lambda: consumer,
            settings=lambda: {"enabled": True, "chat_id": "", "severities": [], "rules": [], "notify_resolved": True},
            targets_provider=lambda: targets,
            batch_window_s=0,
            min_send_interval_s=0,
            clock=lambda: NOW,
        )
        snapshot = runner._snapshot()
        record = runner._record(FakeMessage(alert_doc, offset=0))
        with self.assertRaises(RuntimeError):
            runner._accept(record, snapshot)
        # Retry: chat-1 đã nằm trong _pending_dedupe, chat-2 đã có trong Redis -> accepted == 0 nhưng pending_count == 1!
        outcome = runner._accept(record, snapshot)
        self.assertEqual(outcome, "batched")
        self.assertEqual(record.pending_count, 1)
        runner._commit_ready(consumer)
        self.assertEqual(consumer.commits, [])

        # Sau khi batch của chat-1 gửi thành công mới commit offset.
        runner._flush_ready(snapshot)
        runner._commit_ready(consumer)
        self.assertEqual(client.send_message.call_count, 1)
        self.assertEqual(client.send_message.call_args.args[0], "chat-1")
        self.assertEqual(consumer.commits, [(0, 0, False)])

    def test_per_chat_rate_limit_does_not_throttle_distinct_chats_by_one_second(self):
        now = [100.0]
        sent = []
        client = MagicMock()
        client.send_message.side_effect = lambda chat_id, text, reply_markup=None: sent.append((now[0], str(chat_id)))
        redis = FakeRedisSimple()
        consumer = FakeConsumer()
        targets = [
            {"chatId": "chat-1", "severities": ["critical"], "rules": ["leak"], "notifyResolved": True, "greenhouses": []},
            {"chatId": "chat-2", "severities": ["critical"], "rules": ["leak"], "notifyResolved": True, "greenhouses": []},
            {"chatId": "chat-3", "severities": ["critical"], "rules": ["leak"], "notifyResolved": True, "greenhouses": []},
        ]
        runner = TelegramAlertRunner(
            client=client,
            redis=redis,
            consumer_factory=lambda: consumer,
            settings=lambda: {"enabled": True, "chat_id": "", "severities": [], "rules": [], "notify_resolved": True},
            targets_provider=lambda: targets,
            batch_window_s=0,
            min_send_interval_s=1.0,
            clock=lambda: NOW,
            monotonic=lambda: now[0],
        )
        snapshot = runner._snapshot()
        runner._process_with_retry(consumer, FakeMessage(make_alert(1, greenhouse_id="gh01"), offset=0), snapshot)
        # Global spacing mặc định 0.04s -> cả 3 chat gửi hết trong < 0.2s thay vì chờ 3s.
        while runner._batches:
            delay = runner._flush_ready(snapshot)
            if runner._batches:
                self.assertLess(delay, 0.2)
                now[0] += delay
        self.assertEqual([c for _, c in sent], ["chat-1", "chat-2", "chat-3"])
        self.assertLess(sent[-1][0] - sent[0][0], 0.2)

        # Tin thứ 2 cho chat-1 vẫn bị giữ đúng 1.0s theo giới hạn từng chat.
        t_first_chat1 = sent[0][0]
        runner._process_with_retry(consumer, FakeMessage(make_alert(2, greenhouse_id="gh01"), offset=1), snapshot)
        delay_chat1 = runner._flush_ready(snapshot)
        self.assertGreaterEqual(now[0] + delay_chat1 - t_first_chat1, 0.99)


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
        # Không có nhóm vận hành: gửi thử đi tới các chat mà chính người bấm đã liên kết.
        self.assertTrue(status["ready_to_send_test"])
        self.assertEqual(status["test_target"], "linked_chats")
        self.assertFalse(status["chat_id_configured"])
        self.assertEqual(status["linked_chats_count"], 4)
        self.assertEqual(status["linked_users_count"], 2)
        self.assertEqual(status["bot_username"], "SWBot")
        self.assertEqual(status["missing"], [])


if __name__ == "__main__":
    unittest.main()
