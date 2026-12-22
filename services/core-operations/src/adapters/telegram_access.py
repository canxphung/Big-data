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
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Set, Tuple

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

    def _request_json(
        self,
        method: str,
        path: str,
        payload: Optional[Mapping[str, Any]] = None,
        *,
        allow_statuses: FrozenSet[int] = frozenset(),
    ) -> Tuple[int, Optional[Dict[str, Any]]]:
        if not self.configured:
            raise AuthLookupError("Chưa cấu hình TELEGRAM_AUTH_SECRET")
        url = f"{self.base_url}{path}"
        headers = {
            AUTH_SECRET_HEADER: self._auth_secret,
            "Accept": "application/json",
        }
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with self._opener.open(req, timeout=self.timeout_s) as resp:
                status = int(getattr(resp, "status", None) or resp.getcode())
                body = resp.read()
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            try:
                body = exc.read()
            except Exception:  # noqa: BLE001
                body = b""
            if status not in allow_statuses:
                raise AuthLookupError(f"Dịch vụ auth trả mã lỗi HTTP {status}") from None
        except AuthLookupError:
            raise
        except Exception as exc:  # noqa: BLE001 - timeout, URLError, OSError...
            raise AuthLookupError(f"Không kết nối được dịch vụ auth ({type(exc).__name__})") from None

        if status not in allow_statuses and status != 200:
            raise AuthLookupError(f"Dịch vụ auth trả mã trạng thái không mong đợi ({status})")
        if not body:
            return status, None
        try:
            decoded = json.loads(body.decode("utf-8") if isinstance(body, (bytes, bytearray)) else body)
        except Exception:  # noqa: BLE001
            if status in allow_statuses:
                return status, None
            raise AuthLookupError("Phản hồi từ dịch vụ auth không phải JSON hợp lệ") from None
        if not isinstance(decoded, dict):
            if status in allow_statuses:
                return status, None
            raise AuthLookupError("Phản hồi từ dịch vụ auth phải là JSON object")
        return status, decoded

    def lookup(self, app_user_id: str) -> Optional[Dict[str, Any]]:
        if not self.configured:
            raise AuthLookupError("Chưa cấu hình TELEGRAM_AUTH_SECRET")
        if not isinstance(app_user_id, str) or not APP_USER_ID_RE.fullmatch(app_user_id):
            return None
        quoted_id = urllib.parse.quote(app_user_id, safe="")
        status, payload = self._request_json(
            "GET",
            f"/internal/telegram/users/{quoted_id}",
            allow_statuses=frozenset({404}),
        )
        if status == 404 or payload is None:
            return None
        if not isinstance(payload.get("isActive"), bool):
            raise AuthLookupError("Phản hồi từ dịch vụ auth thiếu trường isActive hợp lệ")
        is_active = payload["isActive"]
        role = payload.get("role")
        if is_active and (not isinstance(role, str) or not role.strip()):
            raise AuthLookupError("Phản hồi từ dịch vụ auth thiếu trường role hợp lệ")
        return {"isActive": is_active, "role": role.strip() if isinstance(role, str) else None}

    def resolve_binding(self, chat_id: str, telegram_user_id: str) -> Optional[Dict[str, Any]]:
        norm_chat = normalize_chat_id(chat_id)
        tg_id = normalize_telegram_user_id(telegram_user_id)
        if not norm_chat or not tg_id:
            return None
        query = urllib.parse.urlencode({"chatId": norm_chat, "telegramUserId": tg_id})
        status, payload = self._request_json(
            "GET",
            f"/internal/telegram/resolve?{query}",
            allow_statuses=frozenset({404}),
        )
        if status == 404 or not payload or payload.get("linked") is not True:
            return None
        user_id = payload.get("userId")
        if not isinstance(user_id, str) or not APP_USER_ID_RE.fullmatch(user_id):
            raise AuthLookupError("Phản hồi resolve thiếu userId hợp lệ")
        if payload.get("userFound") is False:
            return {"userId": user_id, "isActive": False, "role": None, "userFound": False}
        if not isinstance(payload.get("isActive"), bool):
            raise AuthLookupError("Phản hồi resolve thiếu isActive hợp lệ")
        is_active = payload["isActive"]
        role = payload.get("role")
        if is_active and (not isinstance(role, str) or not role.strip()):
            raise AuthLookupError("Phản hồi resolve thiếu role hợp lệ")
        return {
            "userId": user_id,
            "isActive": is_active,
            "role": role.strip() if isinstance(role, str) else None,
            "userFound": True,
        }

    def consume_link_code(
        self,
        code: str,
        telegram_user_id: str,
        chat_id: str,
        chat_type: str = "private",
        chat_title: str = "",
        telegram_username: str = "",
    ) -> Dict[str, Any]:
        status, payload = self._request_json(
            "POST",
            "/internal/telegram/link/consume",
            payload={
                "code": str(code or ""),
                "telegramUserId": str(telegram_user_id or ""),
                "chatId": str(chat_id or ""),
                "chatType": str(chat_type or "private"),
                "chatTitle": str(chat_title or ""),
                "telegramUsername": str(telegram_username or ""),
            },
            allow_statuses=frozenset({400, 403, 404, 409}),
        )
        if status == 200 and payload:
            return {"ok": True, **payload}
        error = payload.get("error") if isinstance(payload, dict) else None
        return {"ok": False, "error": str(error or "invalid_or_expired_code"), "status": status}

    def unlink_binding(self, telegram_user_id: str, chat_id: str) -> bool:
        status, payload = self._request_json(
            "POST",
            "/internal/telegram/unlink",
            payload={
                "telegramUserId": str(telegram_user_id or ""),
                "chatId": str(chat_id or ""),
            },
            allow_statuses=frozenset({400}),
        )
        if status != 200 or not payload:
            return False
        return payload.get("removed") is True

    def list_alert_targets(self) -> list:
        _, payload = self._request_json("GET", "/internal/telegram/targets")
        targets = (payload or {}).get("targets")
        if not isinstance(targets, list):
            raise AuthLookupError("Phản hồi targets không hợp lệ")
        return targets

    def list_linked_chats(self) -> List[str]:
        _, payload = self._request_json("GET", "/internal/telegram/chats")
        chat_ids = (payload or {}).get("chatIds")
        if not isinstance(chat_ids, list):
            raise AuthLookupError("Phản hồi chats không hợp lệ")
        cleaned: List[str] = []
        for item in chat_ids:
            norm = normalize_chat_id(item)
            if norm:
                cleaned.append(norm)
        return cleaned

    def list_user_chats(self, app_user_id: str) -> List[str]:
        """Chat đã liên kết của một tài khoản; rỗng khi tài khoản không tồn tại hoặc đã bị khóa."""
        if not isinstance(app_user_id, str) or not APP_USER_ID_RE.fullmatch(app_user_id):
            return []
        quoted_id = urllib.parse.quote(app_user_id, safe="")
        status, payload = self._request_json(
            "GET",
            f"/internal/telegram/users/{quoted_id}/chats",
            allow_statuses=frozenset({403, 404}),
        )
        if status != 200 or not payload:
            return []
        chat_ids = payload.get("chatIds")
        if not isinstance(chat_ids, list):
            raise AuthLookupError("Phản hồi chats của người dùng không hợp lệ")
        cleaned: List[str] = []
        for item in chat_ids:
            norm = normalize_chat_id(item)
            if norm and norm not in cleaned:
                cleaned.append(norm)
        return cleaned

    def migrate_chat(self, old_chat_id: str, new_chat_id: str) -> Dict[str, Any]:
        old_norm = normalize_chat_id(old_chat_id)
        new_norm = normalize_chat_id(new_chat_id)
        if not old_norm or not new_norm or old_norm == new_norm:
            raise AuthLookupError("ID chat di chuyển không hợp lệ")
        _, payload = self._request_json(
            "POST",
            "/internal/telegram/chat/migrate",
            payload={"oldChatId": old_norm, "newChatId": new_norm},
        )
        return payload or {"migrated": 0, "deduplicated": 0, "oldChatId": old_norm, "newChatId": new_norm}

    def report_chat_delivery_error(self, chat_id: str, error_code: str, error_message: str = "") -> Dict[str, Any]:
        norm_chat = normalize_chat_id(chat_id)
        code = str(error_code or "").strip()
        if not norm_chat or not code:
            raise AuthLookupError("Thông tin lỗi gửi Telegram không hợp lệ")
        _, payload = self._request_json(
            "POST",
            "/internal/telegram/chat/delivery-error",
            payload={
                "chatId": norm_chat,
                "errorCode": code,
                "errorMessage": str(error_message or "")[:200],
            },
        )
        return payload or {"chatId": norm_chat, "errorCode": code, "updated": 0}

    def get_link_stats(self) -> Optional[Dict[str, int]]:
        status, payload = self._request_json("GET", "/internal/telegram/stats", allow_statuses=frozenset({404}))
        if status != 200 or not payload:
            return None
        return {
            "linked_chats": int(payload.get("linkedChats") or 0),
            "linked_users": int(payload.get("linkedUsers") or 0),
            "active_alert_targets": int(payload.get("activeAlertTargets") or 0),
        }


class TelegramAccessChecker:
    """Xác thực chat, người gửi Telegram, ánh xạ tài khoản và quyền hiện tại từ auth."""

    def __init__(
        self,
        user_map: Optional[Mapping[str, str]] = None,
        auth_lookup: Optional[Any] = None,
        write_roles: Optional[Iterable[str]] = None,
        user_map_error: Optional[str] = None,
        auth_configured: bool = True,
        linked_chats_ttl_s: float = 15.0,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self.user_map: Dict[str, str] = dict(user_map or {})
        self._auth_lookup = auth_lookup
        if write_roles is None:
            self.write_roles: FrozenSet[str] = DEFAULT_WRITE_ROLES
        else:
            self.write_roles = frozenset(r.strip() for r in write_roles if isinstance(r, str) and r.strip())
        self.user_map_error = user_map_error
        self.auth_configured = auth_configured
        self.linked_chats_ttl_s = max(0.0, float(linked_chats_ttl_s))
        self._monotonic = monotonic
        self._chats_lock = threading.Lock()
        self._known_chat_ids: Optional[Set[str]] = None
        self._known_chat_ids_refresh_at = 0.0
        self._known_chat_ids_version = 0
        self._local_linked_chats: Dict[str, int] = {}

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

    @property
    def supports_self_link(self) -> bool:
        return bool(
            self.auth_configured
            and self._auth_lookup is not None
            and callable(getattr(self._auth_lookup, "consume_link_code", None))
        )

    def _call_lookup(self, app_user_id: str) -> Optional[Dict[str, Any]]:
        if hasattr(self._auth_lookup, "lookup"):
            return self._auth_lookup.lookup(app_user_id)
        return self._auth_lookup(app_user_id)

    def _resolve_dynamic_binding(
        self,
        actual_chat: str,
        tg_user_id: str,
        require_control: bool,
    ) -> Optional[AccessDecision]:
        resolve_fn = getattr(self._auth_lookup, "resolve_binding", None)
        if not self.auth_configured or not callable(resolve_fn):
            return None
        try:
            binding = resolve_fn(actual_chat, tg_user_id)
        except Exception as exc:  # noqa: BLE001 - fail closed on auth lookup error
            logger.warning("Tra cứu liên kết Telegram từ auth thất bại (%s)", type(exc).__name__)
            return AccessDecision(
                False,
                "auth_unavailable",
                "Không thể xác minh quyền hiện tại từ dịch vụ auth; vui lòng thử lại sau.",
                telegram_user_id=tg_user_id,
            )
        if binding is None:
            return None
        app_user_id = binding.get("userId")
        if binding.get("userFound") is False:
            return AccessDecision(
                False,
                "user_not_found",
                "Không tìm thấy tài khoản SmartWater được liên kết.",
                telegram_user_id=tg_user_id,
                app_user_id=app_user_id,
            )
        if binding.get("isActive") is not True:
            return AccessDecision(
                False,
                "inactive_account",
                "Tài khoản SmartWater đang bị khóa hoặc ngừng hoạt động.",
                telegram_user_id=tg_user_id,
                app_user_id=app_user_id,
            )
        role = binding.get("role")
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

    def _has_chat_index(self) -> bool:
        return bool(self.auth_configured and callable(getattr(self._auth_lookup, "list_linked_chats", None)))

    def mark_chat_linked(self, chat_id: str) -> None:
        norm = normalize_chat_id(chat_id)
        if not norm:
            return
        with self._chats_lock:
            self._known_chat_ids_version += 1
            self._local_linked_chats[norm] = self._known_chat_ids_version
            if self._known_chat_ids is not None:
                self._known_chat_ids.add(norm)

    def invalidate_linked_chats(self) -> None:
        with self._chats_lock:
            self._known_chat_ids_refresh_at = 0.0

    def is_known_linked_chat(self, chat_id: Any) -> bool:
        norm = normalize_chat_id(chat_id)
        if not norm:
            return False
        if not self._has_chat_index():
            with self._chats_lock:
                return norm in self._local_linked_chats
        now = self._monotonic()
        with self._chats_lock:
            if self._known_chat_ids is not None and now < self._known_chat_ids_refresh_at:
                return norm in self._known_chat_ids or norm in self._local_linked_chats
            fetch_started_version = self._known_chat_ids_version
        list_fn = getattr(self._auth_lookup, "list_linked_chats")
        try:
            raw = list_fn() or []
            fetched = {c for c in (normalize_chat_id(item) for item in raw) if c}
        except Exception as exc:  # noqa: BLE001 - fail closed on unknown chats while auth is down
            logger.warning("Không đọc được danh sách chat Telegram đã liên kết (%s)", type(exc).__name__)
            with self._chats_lock:
                self._known_chat_ids_refresh_at = self._monotonic() + min(self.linked_chats_ttl_s or 5.0, 5.0)
                cached = self._known_chat_ids or set()
                return norm in cached or norm in self._local_linked_chats
        with self._chats_lock:
            # Giữ lại các chat vừa /link hoặc migrate trong lúc request refresh đang chạy.
            kept_local = {cid: ver for cid, ver in self._local_linked_chats.items() if ver > fetch_started_version}
            self._local_linked_chats = kept_local
            self._known_chat_ids = fetched | set(kept_local.keys())
            self._known_chat_ids_refresh_at = self._monotonic() + self.linked_chats_ttl_s
            return norm in self._known_chat_ids

    def should_lookup_chat(self, chat_id: Any) -> bool:
        """Trả True nếu nên gọi auth cho chat này (dùng để tránh gọi auth từ nhóm lạ)."""
        norm = normalize_chat_id(chat_id)
        if not norm:
            return False
        if not self._has_chat_index():
            return True
        return self.is_known_linked_chat(norm)

    def consume_link_code(
        self,
        code: str,
        telegram_user_id: str,
        chat_id: str,
        chat_type: str = "private",
        chat_title: str = "",
        telegram_username: str = "",
    ) -> Dict[str, Any]:
        consume_fn = getattr(self._auth_lookup, "consume_link_code", None)
        if not self.auth_configured or not callable(consume_fn):
            return {"ok": False, "error": "not_configured"}
        outcome = consume_fn(
            code=code,
            telegram_user_id=telegram_user_id,
            chat_id=chat_id,
            chat_type=chat_type,
            chat_title=chat_title,
            telegram_username=telegram_username,
        )
        if isinstance(outcome, Mapping) and outcome.get("ok") is True:
            self.mark_chat_linked(chat_id)
        return outcome

    def unlink_binding(self, telegram_user_id: str, chat_id: str) -> bool:
        unlink_fn = getattr(self._auth_lookup, "unlink_binding", None)
        if not self.auth_configured or not callable(unlink_fn):
            raise AuthLookupError("Chưa cấu hình TELEGRAM_AUTH_SECRET")
        removed = bool(unlink_fn(telegram_user_id=telegram_user_id, chat_id=chat_id))
        if removed:
            self.invalidate_linked_chats()
        return removed

    def migrate_chat(self, old_chat_id: str, new_chat_id: str) -> Dict[str, Any]:
        migrate_fn = getattr(self._auth_lookup, "migrate_chat", None)
        if not self.auth_configured or not callable(migrate_fn):
            raise AuthLookupError("Chưa cấu hình TELEGRAM_AUTH_SECRET")
        old_norm = normalize_chat_id(old_chat_id)
        new_norm = normalize_chat_id(new_chat_id)
        if not old_norm or not new_norm or old_norm == new_norm:
            raise AuthLookupError("ID chat di chuyển không hợp lệ")
        result = migrate_fn(old_chat_id=old_norm, new_chat_id=new_norm)
        migrated = int((result or {}).get("migrated") or 0) if isinstance(result, Mapping) else 0
        deduplicated = int((result or {}).get("deduplicated") or 0) if isinstance(result, Mapping) else 0
        with self._chats_lock:
            was_known = (
                (self._known_chat_ids is not None and old_norm in self._known_chat_ids)
                or old_norm in self._local_linked_chats
            )
            if was_known or migrated > 0 or deduplicated > 0:
                if self._known_chat_ids is not None:
                    self._known_chat_ids.discard(old_norm)
                    self._known_chat_ids.add(new_norm)
                self._local_linked_chats.pop(old_norm, None)
                self._known_chat_ids_version += 1
                self._local_linked_chats[new_norm] = self._known_chat_ids_version
                self._known_chat_ids_refresh_at = 0.0
        return dict(result) if isinstance(result, Mapping) else {"migrated": migrated, "deduplicated": deduplicated}

    def report_chat_delivery_error(self, chat_id: str, error_code: str, error_message: str = "") -> Dict[str, Any]:
        report_fn = getattr(self._auth_lookup, "report_chat_delivery_error", None)
        if not self.auth_configured or not callable(report_fn):
            raise AuthLookupError("Chưa cấu hình TELEGRAM_AUTH_SECRET")
        norm_chat = normalize_chat_id(chat_id)
        code = str(error_code or "").strip()
        if not norm_chat or not code:
            raise AuthLookupError("Thông tin lỗi gửi Telegram không hợp lệ")
        result = report_fn(chat_id=norm_chat, error_code=code, error_message=str(error_message or "")[:200])
        return dict(result) if isinstance(result, Mapping) else {"chatId": norm_chat, "errorCode": code, "updated": 0}

    def list_alert_targets(self) -> List[Dict[str, Any]]:
        targets_fn = getattr(self._auth_lookup, "list_alert_targets", None)
        if not self.auth_configured or not callable(targets_fn):
            return []
        return list(targets_fn())

    def list_user_chats(self, app_user_id: str) -> List[str]:
        chats_fn = getattr(self._auth_lookup, "list_user_chats", None)
        if not self.auth_configured or not callable(chats_fn):
            raise AuthLookupError("Chưa cấu hình TELEGRAM_AUTH_SECRET")
        return list(chats_fn(app_user_id))

    def get_link_stats(self) -> Optional[Dict[str, int]]:
        stats_fn = getattr(self._auth_lookup, "get_link_stats", None)
        if not self.auth_configured or not callable(stats_fn):
            return None
        return stats_fn()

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

        if sender_chat is not None:
            if not actual_chat:
                return AccessDecision(False, "wrong_chat", "Chat này không được phép sử dụng bot vận hành.")
            return AccessDecision(False, "anonymous_sender", "Không chấp nhận tin gửi ẩn danh hoặc dưới danh nghĩa kênh/nhóm.")

        if isinstance(from_user, Mapping) and from_user.get("is_bot") is True:
            if not actual_chat:
                return AccessDecision(False, "wrong_chat", "Chat này không được phép sử dụng bot vận hành.")
            return AccessDecision(False, "bot_sender", "Không chấp nhận lệnh từ tài khoản bot.")

        tg_user_id = normalize_telegram_user_id(user_id)
        if not actual_chat:
            return AccessDecision(False, "wrong_chat", "Chat này không được phép sử dụng bot vận hành.")

        # Khi cấu hình ánh xạ tĩnh của chat vận hành bị hỏng, từ chối rõ ràng thay vì che khuất lỗi.
        if self.user_map_error and expected and actual_chat == expected:
            return AccessDecision(
                False,
                "invalid_user_map",
                "Cấu hình ánh xạ tài khoản Telegram không hợp lệ; tạm từ chối mọi yêu cầu.",
                telegram_user_id=tg_user_id,
            )

        # Ưu tiên liên kết động trong DB (hỗ trợ nhiều nhóm/DM tự liên kết bằng /link <MÃ>).
        # Chỉ gọi auth tra cứu liên kết khi chat là chat vận hành hoặc đã có trong danh sách chat liên kết,
        # để tránh phát sinh request tới auth và tránh bot lên tiếng trong nhóm lạ khi auth lỗi.
        is_expected_chat = bool(expected and actual_chat == expected)
        if tg_user_id and self._auth_lookup is not None and callable(getattr(self._auth_lookup, "resolve_binding", None)):
            if not (is_expected_chat and tg_user_id in self.user_map):
                has_index = self._has_chat_index()
                is_known_linked = self.is_known_linked_chat(actual_chat)
                if not is_expected_chat and has_index and not is_known_linked:
                    return AccessDecision(False, "wrong_chat", "Chat này không được phép sử dụng bot vận hành.")
                if is_known_linked or not has_index:
                    dynamic = self._resolve_dynamic_binding(actual_chat, tg_user_id, require_control)
                    if dynamic is not None:
                        if dynamic.reason == "auth_unavailable" and not is_expected_chat and not is_known_linked:
                            return AccessDecision(False, "wrong_chat", "Chat này không được phép sử dụng bot vận hành.")
                        return dynamic

        if not is_expected_chat:
            return AccessDecision(False, "wrong_chat", "Chat này không được phép sử dụng bot vận hành.")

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
