import io
import json
import pathlib
import socket
import sys
import threading
import urllib.error
import unittest

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / "services" / "core-operations"
sys.path.insert(0, str(CORE_PATH))

from src.adapters.telegram_client import TelegramClient, TelegramError  # noqa: E402

TOKEN = "123456:test-token-khong-that"


class FakeResponse:
    def __init__(self, document, status=200, headers=None, raw=None):
        self.status = status
        self.headers = headers or {}
        self._raw = raw if raw is not None else json.dumps(document).encode("utf-8")

    def read(self):
        return self._raw

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class FakeOpener:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def __call__(self, request, timeout):
        self.calls.append((request, timeout))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def method(request):
    return request.full_url.rsplit("/", 1)[-1]


def payload(request):
    return json.loads(request.data.decode("utf-8"))


class TelegramClientTest(unittest.TestCase):
    def test_two_way_methods_and_finite_timeouts(self):
        opener = FakeOpener(
            FakeResponse({"ok": True, "result": {"message_id": 10}}),
            FakeResponse({"ok": True, "result": [{"update_id": 41}]}),
            FakeResponse({"ok": True, "result": []}),
            FakeResponse({"ok": True, "result": True}),
        )
        client = TelegramClient(token=TOKEN, timeout_s=7, opener=opener)
        keyboard = {"inline_keyboard": [[{"text": "Tắt bơm", "callback_data": "pump:off"}]]}

        result = client.send_message("-1001", "Nhiệt độ cao", reply_markup=keyboard)
        self.assertEqual(result, {"message_id": 10})
        self.assertEqual(method(opener.calls[0][0]), "sendMessage")
        self.assertEqual(payload(opener.calls[0][0]), {
            "chat_id": "-1001", "text": "Nhiệt độ cao", "reply_markup": keyboard,
        })
        self.assertEqual(opener.calls[0][1], 7)

        self.assertEqual(client.get_updates(None), [{"update_id": 41}])
        self.assertNotIn("offset", payload(opener.calls[1][0]))
        self.assertEqual(opener.calls[1][1], 25)
        self.assertEqual(client.get_updates(42, timeout_s=3), [])
        self.assertEqual(payload(opener.calls[2][0])["offset"], 42)
        self.assertEqual(opener.calls[2][1], 8)
        self.assertTrue(client.answer_callback_query("cb-1", "Đã nhận"))
        self.assertEqual(payload(opener.calls[3][0]), {"callback_query_id": "cb-1", "text": "Đã nhận"})

    def test_http_429_uses_retry_after_and_redacts_token(self):
        url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
        body = json.dumps({
            "ok": False, "error_code": 429, "description": f"Too many requests for {TOKEN}",
            "parameters": {"retry_after": 7},
        }).encode()
        error = urllib.error.HTTPError(url, 429, "Too many", {"Retry-After": "9"}, io.BytesIO(body))
        client = TelegramClient(token=TOKEN, opener=FakeOpener(error))

        with self.assertRaises(TelegramError) as caught:
            client.send_message("1", "x")
        self.assertEqual(caught.exception.retry_after_s, 7)
        self.assertEqual(caught.exception.status, 429)
        self.assertTrue(caught.exception.retryable)
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertNotIn(TOKEN, repr(caught.exception))

    def test_json_error_on_http_200_is_not_silent_success(self):
        client = TelegramClient(token=TOKEN, opener=FakeOpener(FakeResponse({
            "ok": False, "error_code": 400, "description": "Bad Request: chat not found",
        })))
        with self.assertRaises(TelegramError) as caught:
            client.get_updates(None, timeout_s=0)
        self.assertEqual(caught.exception.status, 400)
        self.assertFalse(caught.exception.retryable)
        self.assertIsNone(caught.exception.retry_after_s)
        self.assertIn("chat not found", str(caught.exception))

    def test_http_500_and_invalid_success_json_raise_clean_errors(self):
        error = urllib.error.HTTPError(f"https://api.telegram.org/bot{TOKEN}/getUpdates", 500, "bad", {}, None)
        for outcome in (error, FakeResponse(None, raw=b"not-json")):
            client = TelegramClient(token=TOKEN, opener=FakeOpener(outcome))
            with self.subTest(outcome=type(outcome).__name__):
                with self.assertRaises(TelegramError) as caught:
                    client.get_updates(None)
                self.assertNotIn(TOKEN, str(caught.exception))
            if isinstance(outcome, urllib.error.HTTPError):
                self.assertTrue(caught.exception.retryable)

    def test_timeout_and_connection_errors_are_retryable_without_secrets(self):
        outcomes = (socket.timeout("timed out"), urllib.error.URLError(f"bad URL bot{TOKEN}"))
        for outcome in outcomes:
            client = TelegramClient(token=TOKEN, opener=FakeOpener(outcome))
            with self.subTest(outcome=type(outcome).__name__):
                with self.assertRaises(TelegramError) as caught:
                    client.send_message("1", "x")
                self.assertTrue(caught.exception.retryable)
                self.assertIsNone(caught.exception.retry_after_s)
                self.assertNotIn(TOKEN, str(caught.exception))

    def test_long_poll_does_not_block_send(self):
        polling = threading.Event()
        release_poll = threading.Event()
        sent = threading.Event()
        errors = []

        def opener(request, timeout):
            if method(request) == "getUpdates":
                polling.set()
                self.assertTrue(release_poll.wait(2))
                return FakeResponse({"ok": True, "result": []})
            sent.set()
            return FakeResponse({"ok": True, "result": {"message_id": 1}})

        client = TelegramClient(token=TOKEN, opener=opener)

        def poll():
            try:
                client.get_updates(None, timeout_s=20)
            except Exception as exc:  # noqa: BLE001 - chuyển lỗi ra thread test chính
                errors.append(exc)

        thread = threading.Thread(target=poll)
        thread.start()
        self.assertTrue(polling.wait(1))
        client.send_message("1", "vẫn gửi được")
        self.assertTrue(sent.is_set())
        release_poll.set()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_result_types_are_checked(self):
        for method_name, args, result in (
            ("send_message", ("1", "x"), []),
            ("get_updates", (None,), {}),
            ("answer_callback_query", ("cb", "x"), {"unexpected": True}),
        ):
            client = TelegramClient(token=TOKEN, opener=FakeOpener(FakeResponse({"ok": True, "result": result})))
            with self.subTest(method=method_name):
                with self.assertRaises(TelegramError):
                    getattr(client, method_name)(*args)


if __name__ == "__main__":
    unittest.main()
