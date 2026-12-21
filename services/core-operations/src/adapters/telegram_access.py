"""Kiểm tra quyền truy cập và điều khiển bơm cho bot Telegram.

Thiết kế bảo mật:
- Không tin trường `role` do Telegram hay trình duyệt gửi.
- Không lưu JWT người dùng trong bot.
- Kiểm tra đúng `chat_id`, ID người gửi thật (không nhận bot / `sender_chat` ẩn danh)
  và ánh xạ `TELEGRAM_USER_MAP` (JSON object: Telegram ID dạng chuỗi -> ID tài khoản ứng dụng).
- Luôn xác minh trạng thái `isActive` và trường `role` hiện tại từ auth service (không cache).
- Tài khoản hợp lệ (`isActive=True`) được xem; chỉ vai trò trong `CORE_WRITE_ROLES`
  (mặc định `admin,manager`, khớp chính sách ghi của gateway) được điều khiển bơm.
- Thiếu cấu hình không làm lỗi startup; thiếu quyền hoặc không xác minh được đều từ chối.
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, Mapping, Optional

logger = logging.getLogger(__name__)

DEFAULT_AUTH_URL = "http://user_auth_service:3001"
DEFAULT_WRITE_ROLES: FrozenSet[str] = frozenset({"admin", "manager"})
AUTH_SECRET_HEADER = "X-Telegram-Auth-Secret"
TELEGRAM_ID_RE = re.compile(r"^[1-9][0-9]*$")
CHAT_ID_RE = re.compile(r"^-?[0-9]+$")
APP_USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class AuthLookupError(RuntimeError):
    """Không thể xác minh tài khoản từ dịch vụ auth (mất kết nối, timeout, cấu hình sai)."""


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    reason: str
    message: str
    telegram_user_id: Optional[str] = None
    app_user_id: Optional[str] = None
    role: Optional[str] = None
    can_control: bool = False


def _no_duplicate_pairs(pairs):
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("TELEGRAM_USER_MAP chứa khóa trùng lặp")
        result[key] = value
    return result


def parse_user_map(raw: Optional[str]) -> Dict[str, str]:
    """Parse `TELEGRAM_USER_MAP` (JSON object: telegram_user_id str -> app_user_id str).

    Chuỗi rỗng hoặc None trả dict rỗng. JSON sai, không phải object, khóa trùng hoặc
    ID không hợp lệ sẽ ném ValueError (không in nội dung cấu hình gốc vào lỗi).
    """
    if raw is None or not str(raw).strip():
        return {}
    try:
        parsed = json.loads(raw, object_pairs_hook=_no_duplicate_pairs)
    except ValueError as exc:
        raise ValueError("TELEGRAM_USER_MAP không phải JSON hợp lệ") from exc
    if not isinstance(parsed, dict):
        raise ValueError("TELEGRAM_USER_MAP phải là object JSON")
    cleaned: Dict[str, str] = {}
    for tg_id, app_id in parsed.items():
        if not isinstance(tg_id, str) or not TELEGRAM_ID_RE.fullmatch(tg_id):
            raise ValueError("Khóa trong TELEGRAM_USER_MAP phải là ID Telegram số dương dạng chuỗi")
        if not isinstance(app_id, str) or not APP_USER_ID_RE.fullmatch(app_id):
            raise ValueError("Giá trị trong TELEGRAM_USER_MAP phải là ID tài khoản hợp lệ")
        cleaned[tg_id] = app_id
    return cleaned


def parse_write_roles(raw: Optional[str]) -> FrozenSet[str]:
    """Parse `CORE_WRITE_ROLES` (phân tách bởi dấu phẩy), mặc định `admin,manager`."""
    if raw is None or not str(raw).strip():
        return DEFAULT_WRITE_ROLES
    roles = frozenset(part.strip() for part in str(raw).split(",") if part.strip())
    return roles or DEFAULT_WRITE_ROLES


def normalize_chat_id(chat_id: Any) -> Optional[str]:
    if isinstance(chat_id, bool) or chat_id is None:
        return None
    if isinstance(chat_id, int):
        return str(chat_id)
    if isinstance(chat_id, str) and CHAT_ID_RE.fullmatch(chat_id):
        return chat_id
    return None


def normalize_telegram_user_id(user_id: Any) -> Optional[str]:
    if isinstance(user_id, bool) or user_id is None:
        return None
    if isinstance(user_id, int):
        return str(user_id) if user_id > 0 else None
    if isinstance(user_id, str) and TELEGRAM_ID_RE.fullmatch(user_id):
        return user_id
    return None


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Không theo redirect để tránh rò rỉ header xác thực giữa dịch vụ."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise AuthLookupError(f"Dịch vụ auth trả redirect không mong đợi ({code})")


class HttpAuthUserLookup:
    """Gọi endpoint nội bộ `GET /internal/telegram/users/{id}` trên auth service."""

    def __init__(
        self,
        base_url: str = DEFAULT_AUTH_URL,
        auth_secret: str = "",
        timeout_s: float = 5.0,
        opener: Optional[Any] = None,
    ):
        base = (base_url or DEFAULT_AUTH_URL).strip().rstrip("/")
        parsed = urllib.parse.urlparse(base)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("USER_AUTH_SERVICE_URL phải là URL http/https hợp lệ")
        self.base_url = base
        self._auth_secret = auth_secret or ""
        self.timeout_s = float(timeout_s)
        self._opener = opener if opener is not None else urllib.request.build_opener(_NoRedirectHandler())

    @property
    def configured(self) -> bool:
        return bool(self._auth_secret.strip())

    def lookup(self, app_user_id: str) -> Optional[Dict[str, Any]]:
        if not self.configured:
            raise AuthLookupError("Chưa cấu hình TELEGRAM_AUTH_SECRET")
        if not isinstance(app_user_id, str) or not APP_USER_ID_RE.fullmatch(app_user_id):
            return None
        quoted_id = urllib.parse.quote(app_user_id, safe="")
        url = f"{self.base_url}/internal/telegram/users/{quoted_id}"
        req = urllib.request.Request(
            url,
            method="GET",
            headers={
                AUTH_SECRET_HEADER: self._auth_secret,
                "Accept": "application/json",
            },
        )
        try:
            with self._opener.open(req, timeout=self.timeout_s) as resp:
                status = int(getattr(resp, "status", None) or resp.getcode())
                body = resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise AuthLookupError(f"Dịch vụ auth trả mã lỗi HTTP {exc.code}") from None
        except AuthLookupError:
            raise
        except Exception as exc:  # noqa: BLE001 - timeout, URLError, OSError...
            raise AuthLookupError(f"Không kết nối được dịch vụ auth ({type(exc).__name__})") from None

        if status == 404:
            return None
        if status != 200:
            raise AuthLookupError(f"Dịch vụ auth trả mã trạng thái không mong đợi ({status})")
        try:
            payload = json.loads(body.decode("utf-8") if isinstance(body, (bytes, bytearray)) else body)
        except Exception:  # noqa: BLE001
            raise AuthLookupError("Phản hồi từ dịch vụ auth không phải JSON hợp lệ") from None
        if not isinstance(payload, dict) or not isinstance(payload.get("isActive"), bool):
            raise AuthLookupError("Phản hồi từ dịch vụ auth thiếu trường isActive hợp lệ")
        is_active = payload["isActive"]
        role = payload.get("role")
        if is_active and (not isinstance(role, str) or not role.strip()):
            raise AuthLookupError("Phản hồi từ dịch vụ auth thiếu trường role hợp lệ")
        return {"isActive": is_active, "role": role.strip() if isinstance(role, str) else None}


class TelegramAccessChecker:
    """Xác thực chat, người gửi Telegram, ánh xạ tài khoản và quyền hiện tại từ auth."""

    def __init__(
        self,
        user_map: Optional[Mapping[str, str]] = None,
        auth_lookup: Optional[Any] = None,
        write_roles: Optional[Iterable[str]] = None,
        user_map_error: Optional[str] = None,
        auth_configured: bool = True,
    ):
        self.user_map: Dict[str, str] = dict(user_map or {})
        self._auth_lookup = auth_lookup
        if write_roles is None:
            self.write_roles: FrozenSet[str] = DEFAULT_WRITE_ROLES
        else:
            self.write_roles = frozenset(r.strip() for r in write_roles if isinstance(r, str) and r.strip())
        self.user_map_error = user_map_error
        self.auth_configured = auth_configured

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None, timeout_s: float = 5.0) -> "TelegramAccessChecker":
        source = os.environ if env is None else env
        user_map: Dict[str, str] = {}
        user_map_error: Optional[str] = None
        try:
            user_map = parse_user_map(source.get("TELEGRAM_USER_MAP"))
        except ValueError as exc:
            user_map_error = str(exc)
            logger.warning("Cấu hình TELEGRAM_USER_MAP không hợp lệ: %s", exc)

        auth_secret = source.get("TELEGRAM_AUTH_SECRET") or ""
        auth_url = source.get("USER_AUTH_SERVICE_URL") or DEFAULT_AUTH_URL
        auth_lookup: Optional[HttpAuthUserLookup] = None
        auth_configured = bool(auth_secret.strip())
        if auth_configured:
            try:
                auth_lookup = HttpAuthUserLookup(auth_url, auth_secret, timeout_s=timeout_s)
            except ValueError as exc:
                auth_configured = False
                logger.warning("Cấu hình USER_AUTH_SERVICE_URL không hợp lệ: %s", exc)

        write_roles = parse_write_roles(source.get("CORE_WRITE_ROLES"))
        return cls(
            user_map=user_map,
            auth_lookup=auth_lookup,
            write_roles=write_roles,
            user_map_error=user_map_error,
            auth_configured=auth_configured,
        )

    def _call_lookup(self, app_user_id: str) -> Optional[Dict[str, Any]]:
        if hasattr(self._auth_lookup, "lookup"):
            return self._auth_lookup.lookup(app_user_id)
        return self._auth_lookup(app_user_id)

    def authorize(
        self,
        chat_id: Any,
        user_id: Any,
        expected_chat_id: str,
        require_control: bool = False,
        from_user: Optional[Mapping[str, Any]] = None,
        sender_chat: Optional[Any] = None,
    ) -> AccessDecision:
        expected = normalize_chat_id(expected_chat_id)
        actual_chat = normalize_chat_id(chat_id)
        if not expected or actual_chat != expected:
            return AccessDecision(False, "wrong_chat", "Chat này không được phép sử dụng bot vận hành.")

        if sender_chat is not None:
            return AccessDecision(False, "anonymous_sender", "Không chấp nhận tin gửi ẩn danh hoặc dưới danh nghĩa kênh/nhóm.")

        if isinstance(from_user, Mapping) and from_user.get("is_bot") is True:
            return AccessDecision(False, "bot_sender", "Không chấp nhận lệnh từ tài khoản bot.")

        tg_user_id = normalize_telegram_user_id(user_id)
        if not tg_user_id:
            return AccessDecision(False, "missing_sender", "Không xác định được ID người gửi Telegram hợp lệ.")

        if self.user_map_error:
            return AccessDecision(
                False,
                "invalid_user_map",
                "Cấu hình ánh xạ tài khoản Telegram không hợp lệ; tạm từ chối mọi yêu cầu.",
                telegram_user_id=tg_user_id,
            )

        app_user_id = self.user_map.get(tg_user_id)
        if not app_user_id:
            return AccessDecision(
                False,
                "unmapped_user",
                "Tài khoản Telegram này chưa được ánh xạ với tài khoản SmartWater.",
                telegram_user_id=tg_user_id,
            )

        if not self.auth_configured or self._auth_lookup is None:
            return AccessDecision(
                False,
                "auth_unconfigured",
                "Chưa cấu hình xác thực nội bộ với dịch vụ auth; từ chối yêu cầu.",
                telegram_user_id=tg_user_id,
                app_user_id=app_user_id,
            )

        try:
            account = self._call_lookup(app_user_id)
        except Exception as exc:  # noqa: BLE001 - fail closed on any lookup failure
            logger.warning("Tra cứu quyền auth thất bại (%s)", type(exc).__name__)
            return AccessDecision(
                False,
                "auth_unavailable",
                "Không thể xác minh quyền hiện tại từ dịch vụ auth; vui lòng thử lại sau.",
                telegram_user_id=tg_user_id,
                app_user_id=app_user_id,
            )

        if account is None:
            return AccessDecision(
                False,
                "user_not_found",
                "Không tìm thấy tài khoản SmartWater được ánh xạ.",
                telegram_user_id=tg_user_id,
                app_user_id=app_user_id,
            )

        if not isinstance(account, Mapping) or account.get("isActive") is not True:
            return AccessDecision(
                False,
                "inactive_account",
                "Tài khoản SmartWater đang bị khóa hoặc ngừng hoạt động.",
                telegram_user_id=tg_user_id,
                app_user_id=app_user_id,
            )

        role = account.get("role")
        if not isinstance(role, str) or not role.strip():
            return AccessDecision(
                False,
                "invalid_role",
                "Không xác định được vai trò hợp lệ của tài khoản từ auth.",
                telegram_user_id=tg_user_id,
                app_user_id=app_user_id,
            )
        role = role.strip()
        can_control = role in self.write_roles

        if require_control and not can_control:
            return AccessDecision(
                False,
                "insufficient_role",
                "Bạn chỉ có quyền xem; chỉ quản trị viên hoặc quản lý được điều khiển bơm.",
                telegram_user_id=tg_user_id,
                app_user_id=app_user_id,
                role=role,
                can_control=False,
            )

        return AccessDecision(
            True,
            "ok",
            "ok",
            telegram_user_id=tg_user_id,
            app_user_id=app_user_id,
            role=role,
            can_control=can_control,
        )
