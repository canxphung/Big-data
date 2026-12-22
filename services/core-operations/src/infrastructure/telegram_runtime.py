"""Runtime ghép client Telegram, AlertRunner và BotRunner theo quy ước chung.

Giao diện nội bộ dùng chung:
- `settings()` trả snapshot dict mới nhất gồm: `enabled` (bool hiệu lực), `chat_id` (str),
  `severities` (list), `rules` (list), `notify_resolved` (bool).
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from src.infrastructure.config.system_config import (
    ALERT_RULES,
    ALERT_SEVERITIES,
    SystemConfigManager,
    default_telegram_config,
)

logger = logging.getLogger(__name__)

TEST_MESSAGE_TEXT = "SmartWater: kiểm tra kết nối Telegram thành công."
TEST_RATE_LIMIT_KEY = "telegram:test:rate_limit"
DEFAULT_TEST_COOLDOWN_S = 30.0
DEFAULT_ALERT_TOPIC = "iot.alerts"
DEFAULT_ALERTS_GROUP = "core-telegram-alerts"
# Giới hạn số chat nhận tin thử khi gửi tới các chat người dùng tự liên kết.
MAX_TEST_CHATS = 10
TEST_TARGET_OPS_CHAT = "ops_chat"
TEST_TARGET_LINKED_CHATS = "linked_chats"

_TOKEN_URL_RE = re.compile(r"bot[0-9]+:[A-Za-z0-9_-]+", re.IGNORECASE)
_TG_USER_ID_RE = re.compile(r"^[1-9][0-9]*$")
_APP_USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class TelegramTestError(RuntimeError):
    """Lỗi khi gửi tin nhắn kiểm thử kết nối Telegram (thông điệp đã che bí mật)."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        retry_after_s: Optional[int] = None,
    ):
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = code
        self.message = message
        self.retry_after_s = retry_after_s


def redact_secrets(text: Any, *secrets: str) -> str:
    """Loại bỏ bot token, auth secret và chuỗi `bot<id>:<token>` khỏi thông điệp lỗi/log."""
    cleaned = "" if text is None else str(text)
    cleaned = _TOKEN_URL_RE.sub("bot***", cleaned)
    for secret in secrets:
        if not secret:
            continue
        cleaned = cleaned.replace(secret, "***")
        encoded = urllib.parse.quote(secret, safe="")
        if encoded and encoded != secret:
            cleaned = cleaned.replace(encoded, "***")
    if len(cleaned) > 300:
        cleaned = cleaned[:297] + "..."
    return cleaned


def _inspect_user_map(raw: str) -> Tuple[bool, bool]:
    """Trả `(configured, valid)` mà không in hay lộ nội dung ánh xạ."""
    if not raw.strip():
        return False, True
    try:
        parsed = json.loads(raw)
    except ValueError:
        return True, False
    if not isinstance(parsed, dict) or not parsed:
        return True, False
    for tg_id, app_id in parsed.items():
        if not isinstance(tg_id, str) or not _TG_USER_ID_RE.fullmatch(tg_id):
            return True, False
        if not isinstance(app_id, str) or not _APP_USER_ID_RE.fullmatch(app_id):
            return True, False
    return True, True


def build_kafka_consumer_config(factory, env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Dựng cấu hình Kafka consumer riêng cho cảnh báo Telegram, tái dùng bảo mật của factory."""
    source = os.environ if env is None else env
    security = factory._kafka_security()
    return {
        "bootstrap.servers": factory.kafka_bootstrap,
        "group.id": source.get("TELEGRAM_ALERTS_GROUP") or DEFAULT_ALERTS_GROUP,
        "client.id": "core-operations-telegram-alerts",
        "enable.auto.commit": False,
        "auto.offset.reset": "latest",
        "logger": logging.getLogger("librdkafka.telegram"),
        **security,
    }


def _default_client_factory(token: str):
    from src.adapters.telegram_client import TelegramClient  # module thuộc AI 1
    return TelegramClient(token=token)


def _default_alert_runner_factory(**kwargs):
    from src.adapters.telegram_alerts import TelegramAlertRunner  # module thuộc AI 1
    return TelegramAlertRunner(**kwargs)


def _default_bot_runner_factory(**kwargs):
    from src.adapters.telegram_bot import TelegramBotRunner  # module thuộc AI 2
    return TelegramBotRunner(**kwargs)


def _default_keyboard_for():
    from src.adapters.telegram_bot import alert_keyboard  # module thuộc AI 2
    return alert_keyboard


def _is_alive(runner: Any) -> bool:
    return runner is not None and callable(getattr(runner, "is_alive", None)) and bool(runner.is_alive())


def _stop_runner(runner: Any, timeout_s: float = 5.0) -> None:
    if runner is None:
        return
    try:
        runner.stop()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Lỗi khi dừng runner Telegram (%s)", type(exc).__name__)
    try:
        if hasattr(runner, "join"):
            runner.join(timeout=timeout_s)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Lỗi khi chờ runner Telegram dừng (%s)", type(exc).__name__)


class TelegramRuntime:
    """Quản lý cấu hình hiệu lực, gửi thử có giới hạn tần suất và vòng đời hai runner Telegram."""

    def __init__(
        self,
        factory,
        *,
        config_manager: Optional[SystemConfigManager] = None,
        env: Optional[Mapping[str, str]] = None,
        client_factory: Optional[Callable[[str], Any]] = None,
        alert_runner_factory: Optional[Callable[..., Any]] = None,
        bot_runner_factory: Optional[Callable[..., Any]] = None,
        keyboard_for: Optional[Callable[[str, Optional[str]], Any]] = None,
        consumer_factory: Optional[Callable[[], Any]] = None,
        test_cooldown_s: float = DEFAULT_TEST_COOLDOWN_S,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.factory = factory
        self._config_manager = config_manager
        self._env = os.environ if env is None else env
        self._client_factory = client_factory or _default_client_factory
        self._alert_runner_factory = alert_runner_factory or _default_alert_runner_factory
        self._bot_runner_factory = bot_runner_factory or _default_bot_runner_factory
        self._keyboard_for = keyboard_for
        self._consumer_factory = consumer_factory
        self.test_cooldown_s = float(test_cooldown_s)
        self._clock = clock

        self._lock = threading.RLock()
        self._client = None
        self._client_token: Optional[str] = None
        self._alert_runner = None
        self._bot_runner = None
        self._last_test_at: Optional[float] = None
        self._access_checker = None
        self._access_checker_sig: Optional[Tuple[str, str, str, str]] = None

    def _get_token(self) -> str:
        return str(self._env.get("TELEGRAM_BOT_TOKEN") or "").strip()

    def _get_chat_id(self) -> str:
        return str(self._env.get("TELEGRAM_CHAT_ID") or "").strip()

    def _get_auth_secret(self) -> str:
        return str(self._env.get("TELEGRAM_AUTH_SECRET") or "").strip()

    def _get_user_map_raw(self) -> str:
        return str(self._env.get("TELEGRAM_USER_MAP") or "")

    def _get_bot_username(self) -> str:
        raw = str(self._env.get("TELEGRAM_BOT_USERNAME") or "").strip().lstrip("@")
        return raw if re.fullmatch(r"[A-Za-z0-9_]{3,64}", raw) else ""

    def _get_access_checker(self):
        from src.adapters.telegram_access import TelegramAccessChecker

        sig = (
            self._get_auth_secret(),
            str(self._env.get("USER_AUTH_SERVICE_URL") or ""),
            self._get_user_map_raw(),
            str(self._env.get("CORE_WRITE_ROLES") or ""),
        )
        if self._access_checker is None or self._access_checker_sig != sig:
            self._access_checker = TelegramAccessChecker.from_env(self._env)
            self._access_checker_sig = sig
        return self._access_checker

    def _get_config(self) -> Dict[str, Any]:
        defaults = default_telegram_config()
        try:
            manager = self._config_manager if self._config_manager is not None else SystemConfigManager()
            stored = manager.get("notifications.telegram")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không đọc được notifications.telegram (%s); dùng mặc định tắt", type(exc).__name__)
            return defaults
        if not isinstance(stored, Mapping):
            return defaults
        return {
            "enabled": stored.get("enabled") is True,
            "severities": list(stored["severities"]) if isinstance(stored.get("severities"), list) else list(ALERT_SEVERITIES),
            "rules": list(stored["rules"]) if isinstance(stored.get("rules"), list) else list(ALERT_RULES),
            "notify_resolved": stored["notify_resolved"] if isinstance(stored.get("notify_resolved"), bool) else True,
        }

    def settings(self) -> Dict[str, Any]:
        """Trả snapshot dict mới nhất dùng chung cho TelegramAlertRunner và TelegramBotRunner."""
        cfg = self._get_config()
        token_ok = bool(self._get_token())
        chat_id = self._get_chat_id()
        auth_ok = bool(self._get_auth_secret())
        effective_enabled = bool(cfg["enabled"] and token_ok and (chat_id or auth_ok))
        return {
            "enabled": effective_enabled,
            "chat_id": chat_id,
            "severities": list(cfg["severities"]),
            "rules": list(cfg["rules"]),
            "notify_resolved": bool(cfg["notify_resolved"]),
        }

    def status(self) -> Dict[str, Any]:
        """Trạng thái sẵn sàng an toàn cho Web (không chứa token, chat_id, user_map hay secret)."""
        cfg = self._get_config()
        token_ok = bool(self._get_token())
        chat_ok = bool(self._get_chat_id())
        user_map_configured, user_map_valid = _inspect_user_map(self._get_user_map_raw())
        auth_secret_ok = bool(self._get_auth_secret())
        kafka_ok = bool(getattr(self.factory, "kafka_bootstrap", ""))
        self_link_ok = token_ok and auth_secret_ok
        missing: List[str] = []
        if not token_ok:
            missing.append("TELEGRAM_BOT_TOKEN")
        if not chat_ok and not auth_secret_ok:
            missing.append("TELEGRAM_CHAT_ID")
            missing.append("TELEGRAM_AUTH_SECRET")
        linked_chats_count: Optional[int] = None
        linked_users_count: Optional[int] = None
        if auth_secret_ok:
            try:
                stats = self._get_access_checker().get_link_stats()
                if isinstance(stats, Mapping):
                    linked_chats_count = int(stats.get("linked_chats") or 0)
                    linked_users_count = int(stats.get("linked_users") or 0)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Không lấy được thống kê liên kết Telegram (%s)", type(exc).__name__)
        with self._lock:
            bot_running = _is_alive(self._bot_runner)
            alerts_running = _is_alive(self._alert_runner)
        configured = token_ok and (chat_ok or auth_secret_ok)
        # Gửi thử: ưu tiên nhóm vận hành; không có thì gửi tới các chat chính người bấm đã liên kết.
        if token_ok and chat_ok:
            test_target: Optional[str] = TEST_TARGET_OPS_CHAT
        elif self_link_ok:
            test_target = TEST_TARGET_LINKED_CHATS
        else:
            test_target = None
        ready_to_send_test = test_target is not None
        return {
            "configured": configured,
            "ready_to_send_test": ready_to_send_test,
            "test_target": test_target,
            "self_link_configured": self_link_ok,
            "bot_username": self._get_bot_username(),
            "linked_chats_count": linked_chats_count,
            "linked_users_count": linked_users_count,
            "token_configured": token_ok,
            "chat_id_configured": chat_ok,
            "user_map_configured": user_map_configured,
            "user_map_valid": user_map_valid,
            "auth_secret_configured": auth_secret_ok,
            "kafka_configured": kafka_ok,
            "enabled": bool(cfg["enabled"]),
            "effective_enabled": bool(cfg["enabled"] and configured),
            "bot_running": bot_running,
            "alerts_running": alerts_running,
            "missing": missing,
            "available_severities": list(ALERT_SEVERITIES),
            "available_rules": list(ALERT_RULES),
        }

    def _get_or_create_client(self, token: str):
        if self._client is None or self._client_token != token:
            self._client = self._client_factory(token)
            self._client_token = token
        return self._client

    def _build_consumer_factory(self) -> Optional[Callable[[], Any]]:
        if self._consumer_factory is not None:
            return self._consumer_factory
        try:
            self.factory._require_pipeline()
            conf = build_kafka_consumer_config(self.factory, env=self._env)
        except Exception as exc:  # noqa: BLE001
            logger.info("Không khởi động cảnh báo Telegram (Kafka chưa sẵn sàng): %s", redact_secrets(exc, self._get_token(), self._get_auth_secret()))
            return None

        def _make_consumer():
            from confluent_kafka import Consumer  # import muộn: test không cần confluent_kafka
            return Consumer(conf)

        return _make_consumer

    def _resolve_keyboard_for(self) -> Optional[Callable[[str, Optional[str]], Any]]:
        if self._keyboard_for is not None:
            return self._keyboard_for
        try:
            return _default_keyboard_for()
        except ImportError:
            return None

    def _start_runners_locked(self) -> Dict[str, bool]:
        snap = self.settings()
        token = self._get_token()
        auth_secret = self._get_auth_secret()
        if not snap["enabled"] or not token or (not snap["chat_id"] and not auth_secret):
            return {"bot": False, "alerts": False}

        try:
            client = self._get_or_create_client(token)
        except ImportError:
            logger.info("Chưa có module telegram_client; bỏ qua khởi động runner Telegram")
            return {"bot": False, "alerts": False}
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Không tạo được TelegramClient: %s",
                redact_secrets(exc, token, auth_secret),
            )
            return {"bot": False, "alerts": False}

        try:
            raw_redis = self.factory.create_redis_client().redis
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không lấy được Redis cho Telegram runtime (%s)", type(exc).__name__)
            return {"bot": False, "alerts": False}

        access_checker = None
        targets_provider = None
        chat_migrator = None
        chat_error_reporter = None
        if auth_secret:
            try:
                access_checker = self._get_access_checker()
                targets_provider = access_checker.list_alert_targets
                chat_migrator = access_checker.migrate_chat
                chat_error_reporter = access_checker.report_chat_delivery_error
            except Exception as exc:  # noqa: BLE001
                logger.warning("Không tạo được TelegramAccessChecker (%s)", type(exc).__name__)

        # Bot runner: không phụ thuộc Kafka.
        if not _is_alive(self._bot_runner):
            self._bot_runner = None
            try:
                bot_kwargs: Dict[str, Any] = {
                    "client": client,
                    "redis": raw_redis,
                    "factory": self.factory,
                    "settings": self.settings,
                }
                if access_checker is not None:
                    bot_kwargs["access_checker"] = access_checker
                bot_username = self._get_bot_username()
                if bot_username:
                    bot_kwargs["bot_username"] = bot_username
                bot_runner = self._bot_runner_factory(**bot_kwargs)
                bot_runner.start()
                self._bot_runner = bot_runner
                logger.info("Đã khởi động TelegramBotRunner")
            except ImportError:
                logger.info("Chưa có module telegram_bot; bỏ qua TelegramBotRunner")
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Không khởi động được TelegramBotRunner: %s",
                    redact_secrets(exc, token, auth_secret),
                )

        # Alert runner: cần Kafka consumer chưa subscribe.
        if not _is_alive(self._alert_runner):
            self._alert_runner = None
            consumer_factory = self._build_consumer_factory()
            if consumer_factory is not None:
                try:
                    alert_kwargs: Dict[str, Any] = {
                        "client": client,
                        "redis": raw_redis,
                        "consumer_factory": consumer_factory,
                        "settings": self.settings,
                        "keyboard_for": self._resolve_keyboard_for(),
                    }
                    if targets_provider is not None:
                        alert_kwargs["targets_provider"] = targets_provider
                    if chat_migrator is not None:
                        alert_kwargs["chat_migrator"] = chat_migrator
                    if chat_error_reporter is not None:
                        alert_kwargs["chat_error_reporter"] = chat_error_reporter
                    alert_runner = self._alert_runner_factory(**alert_kwargs)
                    alert_runner.start()
                    self._alert_runner = alert_runner
                    logger.info("Đã khởi động TelegramAlertRunner")
                except ImportError:
                    logger.info("Chưa có module telegram_alerts; bỏ qua TelegramAlertRunner")
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Không khởi động được TelegramAlertRunner: %s",
                        redact_secrets(exc, token, auth_secret),
                    )

        return {"bot": _is_alive(self._bot_runner), "alerts": _is_alive(self._alert_runner)}

    def start(self) -> Dict[str, bool]:
        """Khởi động hai runner nếu đã cấu hình đủ và đang bật; gọi lặp không tạo luồng trùng."""
        with self._lock:
            return self._start_runners_locked()

    def stop(self) -> None:
        """Dừng cả hai runner một cách có kiểm soát."""
        with self._lock:
            bot_runner, alert_runner = self._bot_runner, self._alert_runner
            self._bot_runner = None
            self._alert_runner = None
        _stop_runner(bot_runner)
        _stop_runner(alert_runner)

    def sync(self) -> Dict[str, bool]:
        """Đồng bộ trạng thái chạy với cấu hình hiện tại (bật/tắt không tạo luồng trùng)."""
        bot_to_stop = None
        alert_to_stop = None
        with self._lock:
            if not self.settings()["enabled"]:
                bot_to_stop, alert_to_stop = self._bot_runner, self._alert_runner
                self._bot_runner = None
                self._alert_runner = None
            else:
                return self._start_runners_locked()
        _stop_runner(bot_to_stop)
        _stop_runner(alert_to_stop)
        return {"bot": False, "alerts": False}

    def _consume_test_rate_limit(self) -> Optional[int]:
        """Trả `retry_after_s` nếu đang trong thời gian chờ, hoặc None nếu được phép gửi."""
        cooldown = max(1, int(self.test_cooldown_s))
        now = self._clock()
        if self._last_test_at is not None:
            elapsed = now - self._last_test_at
            if elapsed < self.test_cooldown_s:
                return max(1, int(self.test_cooldown_s - elapsed + 0.999))
        try:
            raw_redis = self.factory.create_redis_client().redis
            acquired = bool(raw_redis.set(TEST_RATE_LIMIT_KEY, "1", nx=True, ex=cooldown))
            if not acquired:
                ttl = None
                if hasattr(raw_redis, "ttl"):
                    try:
                        ttl = int(raw_redis.ttl(TEST_RATE_LIMIT_KEY))
                    except Exception:  # noqa: BLE001
                        ttl = None
                return ttl if (ttl is not None and ttl > 0) else cooldown
        except Exception as exc:  # noqa: BLE001
            logger.debug("Fallback rate-limit bộ nhớ cho gửi thử Telegram (%s)", type(exc).__name__)
        self._last_test_at = now
        return None

    def _resolve_test_targets(self, user_id: Optional[str]) -> Tuple[str, List[str]]:
        """Trả `(loại đích, danh sách chat)` cho tin thử; ném TelegramTestError nếu không có đích."""
        chat_id = self._get_chat_id()
        if chat_id:
            return TEST_TARGET_OPS_CHAT, [chat_id]
        if not user_id:
            # Gateway đã xác thực JWT; core không đọc được danh tính là lỗi cấu hình phía server.
            # Không trả 401: web sẽ hiểu là phiên hết hạn và đăng xuất người dùng.
            raise TelegramTestError(
                status_code=503,
                code="telegram_test_identity_unavailable",
                message="Core không xác minh được tài khoản đang đăng nhập (thiếu JWT_SECRET hoặc "
                "CORE_GATEWAY_SECRET) nên không biết gửi tin thử tới chat nào.",
            )
        try:
            chats = self._get_access_checker().list_user_chats(user_id)
        except Exception as exc:  # noqa: BLE001
            raise TelegramTestError(
                status_code=503,
                code="telegram_auth_unavailable",
                message="Không lấy được danh sách chat Telegram đã liên kết: "
                f"{redact_secrets(exc, self._get_token(), self._get_auth_secret()) or type(exc).__name__}",
            ) from None
        if not chats:
            raise TelegramTestError(
                status_code=409,
                code="telegram_no_linked_chats",
                message="Tài khoản của bạn chưa liên kết chat Telegram nào. "
                "Vào Trang cá nhân, lấy mã liên kết rồi gửi /link cho bot, sau đó gửi thử lại.",
            )
        return TEST_TARGET_LINKED_CHATS, list(chats)[:MAX_TEST_CHATS]

    def send_test_message(self, user_id: Optional[str] = None) -> Dict[str, Any]:
        """Gửi tin thử cố định (cho phép khi thông báo tự động đang tắt).

        Có `TELEGRAM_CHAT_ID` thì gửi tới nhóm vận hành. Không có thì gửi tới các chat mà chính
        tài khoản `user_id` đã tự liên kết (cần `TELEGRAM_AUTH_SECRET` để hỏi auth).
        """
        token = self._get_token()
        auth_secret = self._get_auth_secret()
        missing = []
        if not token:
            missing.append("TELEGRAM_BOT_TOKEN")
        if not self._get_chat_id() and not auth_secret:
            missing.append("TELEGRAM_CHAT_ID hoặc TELEGRAM_AUTH_SECRET")
        if missing:
            raise TelegramTestError(
                status_code=503,
                code="telegram_not_configured",
                message=f"Chưa cấu hình đầy đủ Telegram ({', '.join(missing)}).",
            )

        target_kind, chats = self._resolve_test_targets(user_id)

        with self._lock:
            retry_after = self._consume_test_rate_limit()
            if retry_after is not None:
                raise TelegramTestError(
                    status_code=429,
                    code="telegram_test_rate_limited",
                    message=f"Vui lòng chờ {retry_after} giây trước khi gửi thử lại.",
                    retry_after_s=retry_after,
                )
            try:
                client = self._get_or_create_client(token)
            except ImportError:
                raise TelegramTestError(
                    status_code=503,
                    code="telegram_client_unavailable",
                    message="Chưa tích hợp module client Telegram trên dịch vụ core.",
                ) from None
            except Exception as exc:  # noqa: BLE001
                raise TelegramTestError(
                    status_code=503,
                    code="telegram_client_error",
                    message=f"Không khởi tạo được client Telegram: {redact_secrets(exc, token, auth_secret)}",
                ) from None

        message_ids: List[Any] = []
        failures: List[Exception] = []
        for chat in chats:
            try:
                result = client.send_message(chat, TEST_MESSAGE_TEXT)
            except Exception as exc:  # noqa: BLE001
                failures.append(exc)
                continue
            message_ids.append(result.get("message_id") if isinstance(result, Mapping) else None)

        total = len(chats)
        if not message_ids:
            exc = failures[0]
            retry_after_err = getattr(exc, "retry_after_s", None)
            safe_msg = redact_secrets(exc, token, auth_secret) or type(exc).__name__
            if isinstance(retry_after_err, (int, float)) and retry_after_err > 0:
                raise TelegramTestError(
                    status_code=429,
                    code="telegram_rate_limited",
                    message=f"Telegram giới hạn tốc độ, thử lại sau {int(retry_after_err)} giây. ({safe_msg})",
                    retry_after_s=int(retry_after_err),
                )
            where = f" ở cả {total} chat" if total > 1 else ""
            raise TelegramTestError(
                status_code=502,
                code="telegram_send_failed",
                message=f"Gửi thử Telegram thất bại{where}: {safe_msg}",
            )

        if target_kind == TEST_TARGET_OPS_CHAT:
            message = "Đã gửi tin nhắn kiểm thử tới nhóm vận hành Telegram."
        elif not failures:
            message = f"Đã gửi tin nhắn kiểm thử tới {total} chat Telegram bạn đã liên kết."
        else:
            first_error = redact_secrets(failures[0], token, auth_secret) or type(failures[0]).__name__
            message = (
                f"Đã gửi tới {len(message_ids)}/{total} chat bạn đã liên kết; "
                f"{len(failures)} chat lỗi ({first_error})."
            )
        return {
            "success": True,
            "message": message,
            "message_id": message_ids[0],
            "target": target_kind,
            "sent": len(message_ids),
            "failed": len(failures),
            "total": total,
        }

def settings() -> Dict[str, Any]:
    """Trả snapshot dict mới nhất dùng chung cho hai runner Telegram."""
    from src.infrastructure import get_service_factory
    return get_service_factory().get_telegram_runtime().settings()
