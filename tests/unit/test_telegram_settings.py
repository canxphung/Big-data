"""Unit test cho SystemConfigManager (notifications.telegram) và route /api/system/notifications/telegram/*."""
import copy
import json
import pathlib
import sys
import unittest

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / "services" / "core-operations"
ROOT_PATH = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CORE_PATH))

from src.adapters.bigdata.cassandra_history import RULES as FALLBACK_RULES  # noqa: E402
from src.adapters.bigdata.cassandra_history import SEVERITIES as FALLBACK_SEVERITIES  # noqa: E402
from src.infrastructure.config.system_config import (  # noqa: E402
    ALERT_RULES,
    ALERT_SEVERITIES,
    SystemConfigManager,
)
from src.infrastructure.exceptions import ValidationError  # noqa: E402
from src.infrastructure.telegram_runtime import TelegramRuntime, TelegramTestError  # noqa: E402


class FakeRedisWrapper:
    """Giống RedisClient wrapper: JSON encode/decode khi set/get, kèm .redis thô cho rate limit."""

    def __init__(self, shared_store=None):
        self.store = shared_store if shared_store is not None else {}
        self.redis = self

    def get(self, key, default=None):
        raw = self.store.get(key)
        if raw is None:
            return default
        if isinstance(raw, str):
            try:
                return json.loads(raw)
            except ValueError:
                return raw
        return copy.deepcopy(raw)

    def set(self, key, value, nx=False, ex=None, expire=None):
        if nx and key in self.store:
            return False
        if isinstance(value, (dict, list)):
            self.store[key] = json.dumps(value)
        else:
            self.store[key] = value
        return True

    def ttl(self, key):
        return 25 if key in self.store else -2


class FakeDocumentStore:
    def __init__(self, shared_docs=None):
        self.docs = shared_docs if shared_docs is not None else {}

    def get(self, path, default=None):
        val = self.docs.get(path)
        return default if val is None else copy.deepcopy(val)

    def set(self, path, data):
        self.docs[path] = copy.deepcopy(data)


def make_manager(shared_redis=None, shared_docs=None):
    """Tạo instance SystemConfigManager độc lập (mô phỏng nhiều worker)."""
    SystemConfigManager._instance = None
    return SystemConfigManager(
        document_store=FakeDocumentStore(shared_docs),
        redis_client=FakeRedisWrapper(shared_redis),
        config_loader=object(),
    )


class TelegramSystemConfigTest(unittest.TestCase):
    def tearDown(self):
        SystemConfigManager._instance = None

    def test_defaults_match_alert_schema_and_fallback_constants(self):
        schema_path = ROOT_PATH / "packages" / "contracts" / "schemas" / "alert.v1.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        props = schema["properties"]
        self.assertEqual(ALERT_SEVERITIES, tuple(props["severity"]["enum"]))
        self.assertEqual(ALERT_RULES, tuple(props["rule"]["enum"]))
        self.assertEqual(tuple(FALLBACK_SEVERITIES), ALERT_SEVERITIES)
        self.assertEqual(tuple(FALLBACK_RULES), ALERT_RULES)

        mgr = make_manager()
        tg = mgr.get("notifications.telegram")
        self.assertEqual(
            tg,
            {
                "enabled": False,
                "severities": ["warning", "critical"],
                "rules": ["threshold", "out_of_range", "stuck_sensor", "device_silent", "pump_no_flow", "leak"],
                "notify_resolved": True,
            },
        )

    def test_validates_single_bulk_and_reset_paths(self):
        mgr = make_manager()

        # Cho phép danh sách rỗng.
        self.assertTrue(mgr.set("notifications.telegram.severities", []))
        self.assertTrue(mgr.set("notifications.telegram.rules", []))
        self.assertEqual(mgr.get("notifications.telegram.severities"), [])
        self.assertEqual(mgr.get("notifications.telegram.rules"), [])

        # Từ chối trường bí mật / trường lạ / sai kiểu / trùng lặp.
        bad_single = [
            ("notifications.telegram.token", "fake-token"),
            ("notifications.telegram.chat_id", "-1001"),
            ("notifications.telegram.user_map", {"1": "u1"}),
            ("notifications.telegram.auth_secret", "fake-secret"),
            ("notifications.telegram.enabled", "true"),
            ("notifications.telegram.notify_resolved", 1),
            ("notifications.telegram.severities", ["info"]),
            ("notifications.telegram.severities", ["critical", "critical"]),
            ("notifications.telegram.rules", ["unknown_rule"]),
            ("notifications.telegram", {"enabled": True, "token": "bad"}),
            ("notifications.slack", {"enabled": True}),
            ("notifications", {"telegram": {"enabled": True}, "webhook": "http://x"}),
            ("notifications.telegram.enabled.extra", True),
        ]
        for path, val in bad_single:
            with self.assertRaises(ValidationError, msg=(path, val)):
                mgr.set(path, val)

        # Bulk update phải nguyên tử: mục 2 lỗi thì mục 1 không được ghi.
        self.assertFalse(mgr.get("notifications.telegram.enabled"))
        with self.assertRaises(ValidationError):
            mgr.update({
                "notifications.telegram.enabled": True,
                "notifications.telegram.chat_id": "-100999",
            })
        self.assertFalse(mgr.get("notifications.telegram.enabled"))

        # Reset đường cấm phải lỗi; reset đường hợp lệ đưa về mặc định (deepcopy).
        with self.assertRaises(ValidationError):
            mgr.reset("notifications.telegram.token")
        with self.assertRaises(ValidationError):
            mgr.reset("notifications.other")
        self.assertTrue(mgr.set("notifications.telegram.enabled", True))
        self.assertTrue(mgr.reset("notifications.telegram"))
        self.assertFalse(mgr.get("notifications.telegram.enabled"))
        self.assertEqual(mgr.get("notifications.telegram.severities"), list(ALERT_SEVERITIES))

    def test_cross_worker_refresh_and_secret_sanitization(self):
        shared_redis = {}
        shared_docs = {}
        worker_a = make_manager(shared_redis, shared_docs)
        worker_b = make_manager(shared_redis, shared_docs)

        # Worker A cập nhật cấu hình.
        self.assertTrue(worker_a.update({
            "notifications.telegram.enabled": True,
            "notifications.telegram.severities": ["critical"],
            "notifications.telegram.rules": ["leak"],
            "notifications.telegram.notify_resolved": False,
        }))

        # Worker B dù giữ singleton cache cũ vẫn đọc được thay đổi ngay.
        self.assertEqual(
            worker_b.get("notifications.telegram"),
            {
                "enabled": True,
                "severities": ["critical"],
                "rules": ["leak"],
                "notify_resolved": False,
            },
        )

        # Giả lập dữ liệu Redis bị chèn bí mật -> trả về Web tuyệt đối không chứa.
        shared_redis["system:config"] = json.dumps({
            "notifications": {
                "telegram": {
                    "enabled": True,
                    "severities": ["warning"],
                    "rules": ["leak"],
                    "notify_resolved": True,
                    "token": "leak-token",
                    "chat_id": "-100123",
                    "user_map": {"1": "u1"},
                    "auth_secret": "leak-secret",
                }
            }
        })
        sanitized = worker_b.get_config()["notifications"]["telegram"]
        self.assertEqual(sorted(sanitized.keys()), ["enabled", "notify_resolved", "rules", "severities"])


class FakeFactory:
    def __init__(self, runtime, redis_wrapper=None):
        self.runtime = runtime
        self._redis = redis_wrapper or FakeRedisWrapper()
        self.sync_calls = 0

    def get_telegram_runtime(self):
        return self.runtime

    def sync_telegram_runtime(self):
        self.sync_calls += 1
        return {"bot": False, "alerts": False}

    def create_redis_client(self):
        return self._redis


class TelegramSystemRoutesTest(unittest.TestCase):
    def setUp(self):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi chưa cài")
        from src.api.routes import system_routes

        self.shared_redis = {}
        self.shared_docs = {}
        self.mgr = make_manager(self.shared_redis, self.shared_docs)
        self.system_routes = system_routes
        self.sent_calls = []

        class StubClient:
            def __init__(self, token):
                self.token = token

            def send_message(self_inner, chat_id, text, reply_markup=None):
                self.sent_calls.append((chat_id, text))
                return {"message_id": 42}

        self.now = [100.0]
        self.env = {
            "TELEGRAM_BOT_TOKEN": "123456:TEST_FAKE_TOKEN_ABC",
            "TELEGRAM_CHAT_ID": "-100555",
            "TELEGRAM_USER_MAP": '{"101":"user-1"}',
            "TELEGRAM_AUTH_SECRET": "fake-internal-secret",
        }
        self.fake_factory = FakeFactory(None, FakeRedisWrapper())
        self.runtime = TelegramRuntime(
            self.fake_factory,
            config_manager=self.mgr,
            env=self.env,
            client_factory=StubClient,
            test_cooldown_s=30.0,
            clock=lambda: self.now[0],
        )
        self.fake_factory.runtime = self.runtime
        self._orig_factory = system_routes.get_service_factory
        system_routes.get_service_factory = lambda: self.fake_factory

        app = FastAPI()
        app.include_router(system_routes.router, prefix="/api/system")
        self.client = TestClient(app)

    def tearDown(self):
        self.system_routes.get_service_factory = self._orig_factory
        SystemConfigManager._instance = None

    def test_status_never_leaks_secrets_and_test_works_when_disabled(self):
        # Đảm bảo thông báo tự động đang tắt.
        self.assertFalse(self.mgr.get("notifications.telegram.enabled"))

        status_res = self.client.get("/api/system/notifications/telegram/status")
        self.assertEqual(status_res.status_code, 200)
        body = status_res.json()
        raw_text = json.dumps(body)
        self.assertNotIn(self.env["TELEGRAM_BOT_TOKEN"], raw_text)
        self.assertNotIn(self.env["TELEGRAM_CHAT_ID"], raw_text)
        self.assertNotIn(self.env["TELEGRAM_AUTH_SECRET"], raw_text)
        self.assertNotIn("user-1", raw_text)
        self.assertTrue(body["ready_to_send_test"])
        self.assertFalse(body["effective_enabled"])

        # Gửi thử từ chối request chứa token/chat_id/url tùy ý.
        bad = self.client.post(
            "/api/system/notifications/telegram/test",
            json={"chat_id": "999", "token": "evil", "url": "http://evil"},
        )
        self.assertEqual(bad.status_code, 422)

        # Gửi thử thành công khi thông báo tự động đang tắt.
        ok = self.client.post("/api/system/notifications/telegram/test", json={})
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.json()["success"])
        self.assertEqual(len(self.sent_calls), 1)
        self.assertEqual(self.sent_calls[0][0], "-100555")

        # Gửi lại ngay lập tức bị giới hạn tần suất (429 + Retry-After).
        limited = self.client.post("/api/system/notifications/telegram/test", json={})
        self.assertEqual(limited.status_code, 429)
        self.assertIn("Retry-After", limited.headers)

    def test_config_rejects_secrets_with_400_and_triggers_sync(self):
        bad = self.client.put(
            "/api/system/config",
            json={"path": "notifications.telegram.token", "value": "secret"},
        )
        self.assertEqual(bad.status_code, 400)

        ok = self.client.put(
            "/api/system/config/bulk",
            json={"updates": [{"path": "notifications.telegram.enabled", "value": True}]},
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(self.fake_factory.sync_calls, 1)

        cfg = self.client.get("/api/system/config?path=notifications.telegram")
        self.assertEqual(cfg.status_code, 200)
        self.assertEqual(
            sorted(cfg.json()["value"].keys()),
            ["enabled", "notify_resolved", "rules", "severities"],
        )

    def test_missing_config_and_redacted_upstream_error(self):
        self.env["TELEGRAM_BOT_TOKEN"] = ""
        res = self.client.post("/api/system/notifications/telegram/test", json={})
        self.assertEqual(res.status_code, 503)
        self.assertIn("TELEGRAM_BOT_TOKEN", res.json()["message"])

        # Upstream error chứa token -> phải bị che.
        token = "987654:SECRET_TOKEN_XYZ"
        self.env["TELEGRAM_BOT_TOKEN"] = token

        def boom(_chat_id, _text, reply_markup=None):
            raise RuntimeError(f"POST https://api.telegram.org/bot{token}/sendMessage failed ({token})")

        self.runtime._client = type("BadClient", (), {"send_message": staticmethod(boom)})()
        self.runtime._client_token = token
        err = self.client.post("/api/system/notifications/telegram/test", json={})
        self.assertEqual(err.status_code, 502)
        self.assertNotIn(token, err.text)
        self.assertIn("bot***", err.text)

    def test_without_ops_chat_test_goes_to_jwt_users_linked_chats(self):
        import base64
        import hashlib
        import hmac
        import os
        import time
        from unittest import mock

        def b64(data):
            return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

        jwt_secret = "unit-test-jwt-secret-at-least-32-chars"
        head = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
        body = b64(json.dumps({"sub": "u-admin", "role": "admin", "type": "access",
                               "exp": int(time.time()) + 600}).encode())
        sig = b64(hmac.new(jwt_secret.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest())
        token = f"{head}.{body}.{sig}"

        class FakeAccess:
            def list_user_chats(self_inner, user_id):
                return {"u-admin": ["777", "-100888"]}.get(user_id, [])

        self.env["TELEGRAM_CHAT_ID"] = ""
        self.runtime._get_access_checker = lambda: FakeAccess()

        status = self.client.get("/api/system/notifications/telegram/status").json()
        self.assertTrue(status["ready_to_send_test"])
        self.assertEqual(status["test_target"], "linked_chats")

        with mock.patch.dict(os.environ, {"JWT_SECRET": jwt_secret, "CORE_GATEWAY_SECRET": ""}):
            anon = self.client.post("/api/system/notifications/telegram/test", json={})
            # Không phải 401: web sẽ coi là hết phiên và đăng xuất admin.
            self.assertEqual(anon.status_code, 503)
            self.assertEqual(anon.json()["error_code"], "telegram_test_identity_unavailable")

            ok = self.client.post(
                "/api/system/notifications/telegram/test",
                json={},
                headers={"Authorization": f"Bearer {token}"},
            )
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(ok.json()["target"], "linked_chats")
        self.assertEqual([chat for chat, _ in self.sent_calls], ["777", "-100888"])


if __name__ == "__main__":
    unittest.main()
