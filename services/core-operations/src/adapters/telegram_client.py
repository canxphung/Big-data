"""Client HTTP tối thiểu cho Telegram Bot API, an toàn khi gọi đồng thời."""
import json
import math
import socket
import urllib.error
import urllib.parse
import urllib.request
from http.client import HTTPException
from typing import Any, Dict, List, Optional


class TelegramError(Exception):
    """Lỗi Telegram đã được làm sạch; ``retry_after_s`` là thời gian chờ do Telegram yêu cầu."""

    def __init__(self, message: str, *, retry_after_s: Optional[int] = None, retryable: bool = False,
                 status: Optional[int] = None, migrate_to_chat_id: Optional[str] = None):
        super().__init__(message)
        self.retry_after_s = retry_after_s
        self.retryable = retryable
        self.status = status
        self.migrate_to_chat_id = migrate_to_chat_id


class TelegramClient:
    def __init__(self, token: str, *, timeout_s: float = 10.0, api_base: str = "https://api.telegram.org",
                 opener=None):
        if not isinstance(token, str) or not token:
            raise ValueError("Thiếu Telegram bot token")
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s phải hữu hạn và lớn hơn 0")
        self._token = token
        self._encoded_token = urllib.parse.quote(token, safe=":")
        self.timeout_s = float(timeout_s)
        self.api_base = api_base.rstrip("/")
        self._opener = opener

    def send_message(self, chat_id, text: str, reply_markup=None) -> Dict[str, Any]:
        payload = {"chat_id": str(chat_id), "text": text}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        result = self._call("sendMessage", payload, self.timeout_s)
        if not isinstance(result, dict):
            raise self._error("Telegram trả kết quả sendMessage không hợp lệ")
        return result

    def get_updates(self, offset=None, timeout_s: float = 20) -> List[dict]:
        if not math.isfinite(timeout_s) or timeout_s < 0:
            raise self._error("timeout getUpdates phải hữu hạn và không âm")
        payload = {"timeout": int(timeout_s), "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            payload["offset"] = int(offset)
        result = self._call("getUpdates", payload, float(timeout_s) + 5.0)
        if not isinstance(result, list) or any(not isinstance(item, dict) for item in result):
            raise self._error("Telegram trả kết quả getUpdates không hợp lệ")
        return result

    def answer_callback_query(self, callback_query_id: str, text: str) -> bool:
        result = self._call("answerCallbackQuery", {
            "callback_query_id": callback_query_id,
            "text": text,
        }, self.timeout_s)
        if not isinstance(result, bool):
            raise self._error("Telegram trả kết quả answerCallbackQuery không hợp lệ")
        return result

    def _call(self, method: str, payload: dict, timeout_s: float) -> Any:
        url = f"{self.api_base}/bot{self._encoded_token}/{method}"
        request = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                         headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
        try:
            response = self._open(request, timeout_s)
            with response:
                status = int(getattr(response, "status", 0) or response.getcode() or 200)
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw = self._read_http_error(exc)
            raise self._response_error(exc.code, raw, self._retry_header(exc.headers)) from None
        except (socket.timeout, TimeoutError):
            raise self._error(f"Telegram {method} hết thời gian chờ", retryable=True) from None
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (socket.timeout, TimeoutError)):
                raise self._error(f"Telegram {method} hết thời gian chờ", retryable=True) from None
            raise self._error(f"Không kết nối được Telegram {method}", retryable=True) from None
        except (HTTPException, OSError):
            raise self._error(f"Kết nối Telegram {method} bị gián đoạn", retryable=True) from None

        if status < 200 or status >= 300:
            raise self._response_error(status, raw, self._retry_header(getattr(response, "headers", None)))
        try:
            document = json.loads(raw)
        except (TypeError, ValueError, UnicodeDecodeError):
            raise self._error(f"Telegram {method} trả phản hồi không phải JSON") from None
        if not isinstance(document, dict):
            raise self._error(f"Telegram {method} trả JSON không hợp lệ")
        if document.get("ok") is not True:
            error_code = self._integer(document.get("error_code"))
            raise self._response_error(error_code or status, raw, None, document=document)
        return document.get("result")

    def _open(self, request, timeout_s: float):
        if self._opener is None:
            return urllib.request.urlopen(request, timeout=timeout_s)
        if hasattr(self._opener, "open"):
            return self._opener.open(request, timeout=timeout_s)
        return self._opener(request, timeout=timeout_s)

    @staticmethod
    def _read_http_error(exc: urllib.error.HTTPError) -> bytes:
        try:
            return exc.read()
        except (OSError, HTTPException):
            return b""

    def _response_error(self, status: int, raw: bytes, retry_header=None, document=None) -> TelegramError:
        if document is None:
            try:
                parsed = json.loads(raw)
                document = parsed if isinstance(parsed, dict) else {}
            except (TypeError, ValueError, UnicodeDecodeError):
                document = {}
        parameters = document.get("parameters")
        retry_after = self._retry_after(parameters.get("retry_after") if isinstance(parameters, dict) else None)
        migrate_to = self._chat_id(parameters.get("migrate_to_chat_id") if isinstance(parameters, dict) else None)
        if retry_after is None:
            retry_after = self._retry_after(retry_header)
        status = self._integer(document.get("error_code")) or status
        if status == 429 and retry_after is None:
            retry_after = 1
        description = document.get("description")
        detail = self._redact(description) if isinstance(description, str) else ""
        message = f"Telegram HTTP {status}" + (f": {detail}" if detail else "")
        return self._error(message, retry_after_s=retry_after,
                           retryable=status in (408, 425, 429) or status >= 500, status=status,
                           migrate_to_chat_id=migrate_to)

    def _error(self, message: str, **kwargs) -> TelegramError:
        return TelegramError(self._redact(message), **kwargs)

    def _redact(self, value: str) -> str:
        cleaned = value.replace(self._token, "***").replace(self._encoded_token, "***")
        return cleaned.replace(f"bot{self._token}", "bot***")[:500]

    @staticmethod
    def _integer(value) -> Optional[int]:
        if isinstance(value, bool):
            return None
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return None

    @classmethod
    def _chat_id(cls, value) -> Optional[str]:
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, int):
            return str(value)
        if isinstance(value, str):
            cleaned = value.strip()
            if cleaned and cleaned.lstrip("-").isdigit() and (not cleaned.startswith("-") or len(cleaned) > 1):
                if cleaned.count("-") <= 1:
                    return cleaned
        return None

    @classmethod
    def _retry_after(cls, value) -> Optional[int]:
        parsed = cls._integer(value)
        return max(0, parsed) if parsed is not None else None

    @staticmethod
    def _retry_header(headers):
        if headers is None:
            return None
        try:
            return headers.get("Retry-After")
        except AttributeError:
            return None
