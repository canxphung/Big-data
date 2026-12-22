"""Unit test cho telegram_runtime.py: startup thiếu cấu hình, bật/tắt không tạo luồng trùng, Kafka config và che bí mật."""
import pathlib
import sys
import unittest

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / "services" / "core-operations"
sys.path.insert(0, str(CORE_PATH))

from src.infrastructure.telegram_runtime import (  # noqa: E402
    TelegramRuntime,
    TelegramTestError,
    build_kafka_consumer_config,
    redact_secrets,
)


class FakeConfigManager:
    def __init__(self, initial=None):
        self.data = dict(
            initial
            or {
                "enabled": False,
                "severities": ["warning", "critical"],
                "rules": ["threshold", "out_of_range", "stuck_sensor", "device_silent", "pump_no_flow", "leak"],
                "notify_resolved": True,
            }
        )

    def get(self, path, default=None):
        if path == "notifications.telegram":
            return dict(self.data)
        return default


class FakeRedis:
    def __init__(self):
        self.store = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    def ttl(self, key):
        return 20 if key in self.store else -2


class FakeFactory:
    def __init__(self, kafka_bootstrap="kafka:9092", security=None):
        self.kafka_bootstrap = kafka_bootstrap
        self._security = security or {"security.protocol": "SASL_SSL", "sasl.mechanism": "PLAIN"}
        self.redis = FakeRedis()

    def _require_pipeline(self):
        if not self.kafka_bootstrap:
            raise RuntimeError("no kafka")

    def _kafka_security(self):
        return dict(self._security)

    def create_redis_client(self):
        return type("Wrap", (), {"redis": self.redis})()


class FakeRunner:
    def __init__(self, label, **kwargs):
        self.label = label
        self.kwargs = kwargs
        self.started = 0
        self.stopped = 0
        self.joined = 0
        self._alive = False

    def start(self):
        self.started += 1
        self._alive = True

    def stop(self):
        self.stopped += 1
        self._alive = False

    def join(self, timeout=None):
        self.joined += 1

    def is_alive(self):
        return self._alive


class TelegramRuntimeTest(unittest.TestCase):
    def test_settings_forces_disabled_when_env_missing(self):
        cfg = FakeConfigManager({"enabled": True, "severities": [], "rules": ["leak"], "notify_resolved": False})
        rt = TelegramRuntime(FakeFactory(), config_manager=cfg, env={})
        self.assertEqual(
            rt.settings(),
            {
                "enabled": False,
                "chat_id": "",
                "severities": [],
                "rules": ["leak"],
                "notify_resolved": False,
            },
        )

    def test_start_without_config_does_not_create_client_or_runners(self):
        created = []
        rt = TelegramRuntime(
            FakeFactory(),
            config_manager=FakeConfigManager({"enabled": True, "severities": [], "rules": [], "notify_resolved": True}),
            env={},
            client_factory=lambda token: created.append(token),
            alert_runner_factory=lambda **kw: created.append(("alert", kw)),
            bot_runner_factory=lambda **kw: created.append(("bot", kw)),
        )
        self.assertEqual(rt.start(), {"bot": False, "alerts": False})
        self.assertEqual(created, [])

    def test_start_toggle_does_not_duplicate_threads_and_shares_client_and_keyboard(self):
        cfg = FakeConfigManager({"enabled": True, "severities": ["critical"], "rules": ["leak"], "notify_resolved": True})
        env = {"TELEGRAM_BOT_TOKEN": "12345:FAKE_TOKEN", "TELEGRAM_CHAT_ID": "-1001"}
        clients = []
        bots = []
        alerts = []
        fake_keyboard = lambda gh, zone: {"gh": gh, "zone": zone}
        fake_consumer_factory = lambda: object()
        factory = FakeFactory()

        def make_client(token):
            c = object()
            clients.append((token, c))
            return c

        def make_bot(**kw):
            r = FakeRunner("bot", **kw)
            bots.append(r)
            return r

        def make_alert(**kw):
            r = FakeRunner("alert", **kw)
            alerts.append(r)
            return r

        rt = TelegramRuntime(
            factory,
            config_manager=cfg,
            env=env,
            client_factory=make_client,
            bot_runner_factory=make_bot,
            alert_runner_factory=make_alert,
            keyboard_for=fake_keyboard,
            consumer_factory=fake_consumer_factory,
        )

        # Khởi động lần 1 và gọi lặp start() -> vẫn chỉ 1 bot + 1 alert runner dùng chung client.
        self.assertEqual(rt.start(), {"bot": True, "alerts": True})
        self.assertEqual(rt.start(), {"bot": True, "alerts": True})
        self.assertEqual(len(clients), 1)
        self.assertEqual(len(bots), 1)
        self.assertEqual(len(alerts), 1)
        self.assertIs(bots[0].kwargs["client"], alerts[0].kwargs["client"])
        self.assertIs(bots[0].kwargs["redis"], factory.redis)
        self.assertIs(alerts[0].kwargs["redis"], factory.redis)
        self.assertIs(alerts[0].kwargs["keyboard_for"], fake_keyboard)
        self.assertIs(alerts[0].kwargs["consumer_factory"], fake_consumer_factory)

        # Tắt -> dừng cả hai; sync lặp khi tắt không khởi động lại.
        cfg.data["enabled"] = False
        self.assertEqual(rt.sync(), {"bot": False, "alerts": False})
        self.assertEqual(bots[0].stopped, 1)
        self.assertEqual(alerts[0].stopped, 1)

        # Bật lại -> khởi động đúng 1 cặp mới, gọi sync thêm không tạo trùng.
        cfg.data["enabled"] = True
        self.assertEqual(rt.sync(), {"bot": True, "alerts": True})
        self.assertEqual(rt.sync(), {"bot": True, "alerts": True})
        self.assertEqual(len(bots), 2)
        self.assertEqual(len(alerts), 2)

        rt.stop()
        self.assertEqual(bots[1].stopped, 1)
        self.assertEqual(alerts[1].stopped, 1)

    def test_kafka_missing_still_starts_bot_runner_and_consumer_config_matches_spec(self):
        cfg = FakeConfigManager({"enabled": True, "severities": ["warning"], "rules": ["leak"], "notify_resolved": True})
        env = {"TELEGRAM_BOT_TOKEN": "12345:FAKE_TOKEN", "TELEGRAM_CHAT_ID": "-1001"}
        factory_no_kafka = FakeFactory(kafka_bootstrap="")
        bots = []
        rt = TelegramRuntime(
            factory_no_kafka,
            config_manager=cfg,
            env=env,
            client_factory=lambda _t: object(),
            bot_runner_factory=lambda **kw: (bots.append(FakeRunner("bot", **kw)) or bots[-1]),
            alert_runner_factory=lambda **kw: self.fail("alert runner không được chạy khi thiếu Kafka"),
        )
        self.assertEqual(rt.start(), {"bot": True, "alerts": False})
        self.assertEqual(len(bots), 1)
        rt.stop()

        conf = build_kafka_consumer_config(FakeFactory("kafka:9092"), env={})
        self.assertEqual(conf["group.id"], "core-telegram-alerts")
        self.assertIs(conf["enable.auto.commit"], False)
        self.assertEqual(conf["auto.offset.reset"], "latest")
        self.assertEqual(conf["security.protocol"], "SASL_SSL")

    def test_missing_adapter_modules_do_not_crash_startup(self):
        def missing_import(*_a, **_kw):
            raise ImportError("module not merged yet")

        cfg = FakeConfigManager({"enabled": True, "severities": [], "rules": [], "notify_resolved": True})
        rt = TelegramRuntime(
            FakeFactory(),
            config_manager=cfg,
            env={"TELEGRAM_BOT_TOKEN": "12345:FAKE", "TELEGRAM_CHAT_ID": "-1001"},
            client_factory=missing_import,
        )
        self.assertEqual(rt.start(), {"bot": False, "alerts": False})

    def test_redact_secrets_and_rate_limit(self):
        token = "123456:AB_cdef-123"
        auth_secret = "internal-s2s-secret"
        raw = f"GET https://api.telegram.org/bot{token}/getUpdates?k=123456%3AAB_cdef-123 secret={auth_secret}"
        cleaned = redact_secrets(raw, token, auth_secret)
        self.assertNotIn(token, cleaned)
        self.assertNotIn("123456%3AAB_cdef-123", cleaned)
        self.assertNotIn(auth_secret, cleaned)
        self.assertIn("bot***", cleaned)

        sent = []
        now = [10.0]

        class StubClient:
            def send_message(self, chat_id, text, reply_markup=None):
                sent.append((chat_id, text))
                return {"message_id": 7}

        rt = TelegramRuntime(
            FakeFactory(),
            config_manager=FakeConfigManager({"enabled": False, "severities": [], "rules": [], "notify_resolved": True}),
            env={"TELEGRAM_BOT_TOKEN": token, "TELEGRAM_CHAT_ID": "-1001"},
            client_factory=lambda _t: StubClient(),
            test_cooldown_s=30.0,
            clock=lambda: now[0],
        )
        res = rt.send_test_message()
        self.assertTrue(res["success"])
        self.assertEqual(res["message_id"], 7)
        with self.assertRaises(TelegramTestError) as ctx:
            rt.send_test_message()
        self.assertEqual(ctx.exception.status_code, 429)
        self.assertGreaterEqual(ctx.exception.retry_after_s, 1)


class FakeLinkedChats:
    """Thay TelegramAccessChecker: chỉ trả chat đã liên kết theo user."""

    def __init__(self, chats_by_user=None, fail=False):
        self.chats_by_user = chats_by_user or {}
        self.fail = fail
        self.calls = []

    def list_user_chats(self, user_id):
        self.calls.append(user_id)
        if self.fail:
            from src.adapters.telegram_access import AuthLookupError
            raise AuthLookupError("Không kết nối được dịch vụ auth (URLError)")
        return list(self.chats_by_user.get(user_id, []))


class TelegramTestTargetTest(unittest.TestCase):
    TOKEN = "123456:AB_cdef-123"
    SECRET = "internal-s2s-secret"

    def _runtime(self, env, access, client):
        rt = TelegramRuntime(
            FakeFactory(),
            config_manager=FakeConfigManager(),
            env=env,
            client_factory=lambda _t: client,
            test_cooldown_s=30.0,
            clock=lambda: 10.0,
        )
        rt._get_access_checker = lambda: access
        return rt

    @staticmethod
    def _client(sent, fail_for=()):
        class StubClient:
            def send_message(self, chat_id, text, reply_markup=None):
                if chat_id in fail_for:
                    raise RuntimeError(f"Forbidden: bot was kicked (chat {chat_id})")
                sent.append(chat_id)
                return {"message_id": 100 + len(sent)}

        return StubClient()

    def test_ops_chat_wins_over_linked_chats(self):
        sent = []
        access = FakeLinkedChats({"u1": ["555"]})
        env = {"TELEGRAM_BOT_TOKEN": self.TOKEN, "TELEGRAM_CHAT_ID": "-1001", "TELEGRAM_AUTH_SECRET": self.SECRET}
        rt = self._runtime(env, access, self._client(sent))
        self.assertEqual(rt.status()["test_target"], "ops_chat")
        res = rt.send_test_message(user_id="u1")
        self.assertEqual(sent, ["-1001"])
        self.assertEqual(res["target"], "ops_chat")
        self.assertEqual(access.calls, [])

    def test_without_ops_chat_sends_to_callers_linked_chats(self):
        sent = []
        access = FakeLinkedChats({"u1": ["555", "-100777"], "u2": ["999"]})
        env = {"TELEGRAM_BOT_TOKEN": self.TOKEN, "TELEGRAM_AUTH_SECRET": self.SECRET}
        rt = self._runtime(env, access, self._client(sent))
        status = rt.status()
        self.assertTrue(status["ready_to_send_test"])
        self.assertEqual(status["test_target"], "linked_chats")

        res = rt.send_test_message(user_id="u1")
        self.assertEqual(sent, ["555", "-100777"])
        self.assertEqual((res["target"], res["sent"], res["failed"], res["total"]), ("linked_chats", 2, 0, 2))
        self.assertEqual(res["message_id"], 101)
        self.assertIn("2 chat", res["message"])

    def test_partial_failure_still_succeeds_and_reports_count(self):
        sent = []
        access = FakeLinkedChats({"u1": ["555", "-100777"]})
        env = {"TELEGRAM_BOT_TOKEN": self.TOKEN, "TELEGRAM_AUTH_SECRET": self.SECRET}
        rt = self._runtime(env, access, self._client(sent, fail_for=("555",)))
        res = rt.send_test_message(user_id="u1")
        self.assertEqual(sent, ["-100777"])
        self.assertEqual((res["sent"], res["failed"]), (1, 1))
        self.assertIn("1/2", res["message"])

    def test_all_failed_is_502_and_redacted(self):
        access = FakeLinkedChats({"u1": ["555", "666"]})
        env = {"TELEGRAM_BOT_TOKEN": self.TOKEN, "TELEGRAM_AUTH_SECRET": self.SECRET}

        class LeakyClient:
            def send_message(_self, chat_id, text, reply_markup=None):
                raise RuntimeError(f"POST https://api.telegram.org/bot{self.TOKEN}/sendMessage failed")

        rt = self._runtime(env, access, LeakyClient())
        with self.assertRaises(TelegramTestError) as ctx:
            rt.send_test_message(user_id="u1")
        self.assertEqual(ctx.exception.status_code, 502)
        self.assertIn("2 chat", ctx.exception.message)
        self.assertNotIn(self.TOKEN, ctx.exception.message)

    def test_no_linked_chats_is_409_and_does_not_start_cooldown(self):
        sent = []
        access = FakeLinkedChats({"u1": []})
        env = {"TELEGRAM_BOT_TOKEN": self.TOKEN, "TELEGRAM_AUTH_SECRET": self.SECRET}
        rt = self._runtime(env, access, self._client(sent))
        with self.assertRaises(TelegramTestError) as ctx:
            rt.send_test_message(user_id="u1")
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.code, "telegram_no_linked_chats")

        # Sau khi liên kết xong, bấm lại ngay vẫn gửi được (lần trước không tính vào giới hạn tần suất).
        access.chats_by_user["u1"] = ["555"]
        self.assertTrue(rt.send_test_message(user_id="u1")["success"])
        self.assertEqual(sent, ["555"])

    def test_missing_identity_auth_down_and_nothing_configured(self):
        sent = []
        env = {"TELEGRAM_BOT_TOKEN": self.TOKEN, "TELEGRAM_AUTH_SECRET": self.SECRET}
        rt = self._runtime(env, FakeLinkedChats({"u1": ["555"]}), self._client(sent))
        with self.assertRaises(TelegramTestError) as ctx:
            rt.send_test_message(user_id=None)
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(ctx.exception.code, "telegram_test_identity_unavailable")

        rt = self._runtime(env, FakeLinkedChats(fail=True), self._client(sent))
        with self.assertRaises(TelegramTestError) as ctx:
            rt.send_test_message(user_id="u1")
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(ctx.exception.code, "telegram_auth_unavailable")

        rt = self._runtime({"TELEGRAM_BOT_TOKEN": self.TOKEN}, FakeLinkedChats(), self._client(sent))
        status = rt.status()
        self.assertFalse(status["ready_to_send_test"])
        self.assertIsNone(status["test_target"])
        with self.assertRaises(TelegramTestError) as ctx:
            rt.send_test_message(user_id="u1")
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
