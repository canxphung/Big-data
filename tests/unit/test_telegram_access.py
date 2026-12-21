"""Unit test cho telegram_access.py: ánh xạ tài khoản, chat/sender, trạng thái và role từ auth."""
import io
import json
import pathlib
import sys
import unittest
import urllib.error

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / "services" / "core-operations"
sys.path.insert(0, str(CORE_PATH))

from src.adapters.telegram_access import (  # noqa: E402
    AUTH_SECRET_HEADER,
    AuthLookupError,
    HttpAuthUserLookup,
    TelegramAccessChecker,
    parse_user_map,
    parse_write_roles,
)


class FakeResponse:
    def __init__(self, status: int, body: dict | str):
        self.status = status
        raw = json.dumps(body) if isinstance(body, dict) else body
        self._bytes = raw.encode("utf-8")

    def read(self):
        return self._bytes

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self, result):
        self.result = result
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append((req, timeout))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class ParseConfigTest(unittest.TestCase):
    def test_parse_user_map_valid_and_empty(self):
        self.assertEqual(parse_user_map(None), {})
        self.assertEqual(parse_user_map("   "), {})
        self.assertEqual(
            parse_user_map('{"1001": "507f1f77bcf86cd799439011", "2002": "user-2"}'),
            {"1001": "507f1f77bcf86cd799439011", "2002": "user-2"},
        )

    def test_parse_user_map_rejects_invalid_formats(self):
        bad_inputs = [
            "not-json",
            '["1001"]',
            '{"abc": "user-1"}',
            '{"0": "user-1"}',
            '{"-5": "user-1"}',
            '{"1001": ""}',
            '{"1001": "../admin"}',
            '{"1001": "u1", "1001": "u2"}',
            '{"1001": 123}',
        ]
        for raw in bad_inputs:
            with self.assertRaises(ValueError, msg=raw):
                parse_user_map(raw)

    def test_parse_write_roles_defaults_to_admin_and_manager(self):
        self.assertEqual(parse_write_roles(None), frozenset({"admin", "manager"}))
        self.assertEqual(parse_write_roles("  "), frozenset({"admin", "manager"}))
        self.assertEqual(parse_write_roles("admin, ops "), frozenset({"admin", "ops"}))


class HttpAuthUserLookupTest(unittest.TestCase):
    def test_sends_secret_header_and_strips_extra_fields(self):
        secret = "fake-s2s-secret"
        opener = FakeOpener(FakeResponse(200, {"isActive": True, "role": "manager", "email": "ignored@example.com"}))
        client = HttpAuthUserLookup("http://user_auth_service:3001/", secret, timeout_s=3.5, opener=opener)

        result = client.lookup("507f1f77bcf86cd799439011")
        self.assertEqual(result, {"isActive": True, "role": "manager"})
        req, timeout = opener.requests[0]
        self.assertEqual(req.full_url, "http://user_auth_service:3001/internal/telegram/users/507f1f77bcf86cd799439011")
        self.assertEqual(req.get_header(AUTH_SECRET_HEADER.capitalize()), secret)
        self.assertEqual(timeout, 3.5)

    def test_404_returns_none_and_errors_do_not_leak_secret(self):
        secret = "super-sensitive-secret-value"
        not_found = urllib.error.HTTPError("http://auth/x", 404, "Not Found", {}, io.BytesIO(b""))
        client_404 = HttpAuthUserLookup("http://user_auth_service:3001", secret, opener=FakeOpener(not_found))
        self.assertIsNone(client_404.lookup("507f1f77bcf86cd799439011"))

        unauth = urllib.error.HTTPError("http://auth/x", 401, secret, {}, io.BytesIO(b""))
        client_401 = HttpAuthUserLookup("http://user_auth_service:3001", secret, opener=FakeOpener(unauth))
        with self.assertRaises(AuthLookupError) as ctx:
            client_401.lookup("507f1f77bcf86cd799439011")
        self.assertNotIn(secret, str(ctx.exception))

        client_timeout = HttpAuthUserLookup("http://user_auth_service:3001", secret, opener=FakeOpener(TimeoutError(secret)))
        with self.assertRaises(AuthLookupError) as ctx2:
            client_timeout.lookup("507f1f77bcf86cd799439011")
        self.assertNotIn(secret, str(ctx2.exception))

    def test_rejects_unconfigured_secret_and_malformed_response(self):
        empty = HttpAuthUserLookup("http://user_auth_service:3001", "", opener=FakeOpener(FakeResponse(200, {})))
        with self.assertRaises(AuthLookupError):
            empty.lookup("u1")

        bad_body = HttpAuthUserLookup(
            "http://user_auth_service:3001", "s", opener=FakeOpener(FakeResponse(200, {"isActive": "true", "role": "admin"}))
        )
        with self.assertRaises(AuthLookupError):
            bad_body.lookup("u1")

        missing_role = HttpAuthUserLookup(
            "http://user_auth_service:3001", "s", opener=FakeOpener(FakeResponse(200, {"isActive": True, "role": ""}))
        )
        with self.assertRaises(AuthLookupError):
            missing_role.lookup("u1")

    def test_rejects_non_http_url(self):
        with self.assertRaises(ValueError):
            HttpAuthUserLookup("file:///etc/passwd", "secret")


class AccessCheckerTest(unittest.TestCase):
    def setUp(self):
        self.accounts = {
            "u-admin": {"isActive": True, "role": "admin"},
            "u-manager": {"isActive": True, "role": "manager"},
            "u-user": {"isActive": True, "role": "user"},
            "u-locked": {"isActive": False, "role": "admin"},
        }
        self.calls = []

        def lookup(app_user_id):
            self.calls.append(app_user_id)
            return self.accounts.get(app_user_id)

        self.checker = TelegramAccessChecker(
            user_map={"101": "u-admin", "102": "u-manager", "103": "u-user", "104": "u-locked", "105": "u-missing"},
            auth_lookup=lookup,
        )

    def test_rejects_wrong_chat_bot_anonymous_and_unmapped_sender(self):
        self.assertEqual(self.checker.authorize(-999, 101, "-1001").reason, "wrong_chat")
        self.assertEqual(self.checker.authorize(-1001, 101, "").reason, "wrong_chat")
        self.assertEqual(self.checker.authorize(-1001, True, "-1001").reason, "missing_sender")
        self.assertEqual(self.checker.authorize(-1001, None, "-1001").reason, "missing_sender")
        self.assertEqual(
            self.checker.authorize(-1001, 101, "-1001", from_user={"id": 101, "is_bot": True}).reason,
            "bot_sender",
        )
        self.assertEqual(
            self.checker.authorize(-1001, 101, "-1001", sender_chat={"id": -1001}).reason,
            "anonymous_sender",
        )
        self.assertEqual(self.checker.authorize(-1001, 999, "-1001").reason, "unmapped_user")
        self.assertEqual(self.calls, [])

    def test_checks_active_and_role_live_ignoring_telegram_role(self):
        # Telegram gửi kèm role giả "admin" vẫn không được tin.
        dec_view = self.checker.authorize(-1001, 103, "-1001", require_control=False, from_user={"id": 103, "role": "admin"})
        self.assertTrue(dec_view.allowed)
        self.assertEqual(dec_view.role, "user")
        self.assertFalse(dec_view.can_control)

        dec_ctrl = self.checker.authorize(-1001, 103, "-1001", require_control=True, from_user={"id": 103, "role": "admin"})
        self.assertFalse(dec_ctrl.allowed)
        self.assertEqual(dec_ctrl.reason, "insufficient_role")

        for tg_id, role in ((101, "admin"), (102, "manager")):
            dec = self.checker.authorize(-1001, tg_id, "-1001", require_control=True)
            self.assertTrue(dec.allowed)
            self.assertEqual(dec.role, role)
            self.assertTrue(dec.can_control)

        # Tài khoản bị khóa bị từ chối dù role là admin.
        self.assertEqual(self.checker.authorize(-1001, 104, "-1001", require_control=False).reason, "inactive_account")
        # Tài khoản không còn trong auth.
        self.assertEqual(self.checker.authorize(-1001, 105, "-1001", require_control=False).reason, "user_not_found")

        # Đổi quyền giữa hai lần gọi được phản ánh ngay (không cache).
        self.accounts["u-manager"] = {"isActive": True, "role": "user"}
        self.assertEqual(self.checker.authorize(-1001, 102, "-1001", require_control=True).reason, "insufficient_role")

    def test_from_env_missing_or_corrupt_config_does_not_crash_startup(self):
        empty = TelegramAccessChecker.from_env({})
        self.assertEqual(empty.authorize(-1001, 101, "-1001").reason, "unmapped_user")

        no_secret = TelegramAccessChecker.from_env({"TELEGRAM_USER_MAP": '{"101": "u-admin"}'})
        self.assertEqual(no_secret.authorize(-1001, 101, "-1001").reason, "auth_unconfigured")

        corrupt = TelegramAccessChecker.from_env({"TELEGRAM_USER_MAP": "{bad", "TELEGRAM_AUTH_SECRET": "x"})
        self.assertEqual(corrupt.authorize(-1001, 101, "-1001").reason, "invalid_user_map")

    def test_auth_lookup_error_fails_closed(self):
        def boom(_user_id):
            raise AuthLookupError("down")

        checker = TelegramAccessChecker(user_map={"101": "u-admin"}, auth_lookup=boom)
        dec = checker.authorize(-1001, 101, "-1001", require_control=True)
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.reason, "auth_unavailable")


if __name__ == "__main__":
    unittest.main()
