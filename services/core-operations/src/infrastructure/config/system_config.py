"""
Quản lý cấu hình tập trung cho hệ thống.
"""
import copy
import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from src.adapters.bigdata.cassandra_history import RULES as FALLBACK_ALERT_RULES
from src.adapters.bigdata.cassandra_history import SEVERITIES as FALLBACK_ALERT_SEVERITIES
from src.infrastructure.exceptions import ConfigurationError, ValidationError
from ..factory import ServiceFactory

logger = logging.getLogger(__name__)

TELEGRAM_ALLOWED_KEYS = frozenset({"enabled", "severities", "rules", "notify_resolved"})


def load_alert_schema_enums() -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """Đọc mức độ và luật cảnh báo từ `packages/contracts/schemas/alert.v1.schema.json`.

    Trong Docker image chỉ copy `services/core-operations`, không có `packages/contracts`;
    khi file schema không có mặt thì dùng hằng số từ `cassandra_history` (có test kiểm drift).
    """
    here = Path(__file__).resolve()
    if len(here.parents) > 5:
        schema_path = here.parents[5] / "packages" / "contracts" / "schemas" / "alert.v1.schema.json"
        if schema_path.is_file():
            try:
                schema = json.loads(schema_path.read_text(encoding="utf-8"))
                props = schema.get("properties") or {}
                severities = tuple(props.get("severity", {}).get("enum") or ())
                rules = tuple(props.get("rule", {}).get("enum") or ())
                if severities and rules:
                    return severities, rules
            except (OSError, ValueError) as exc:
                logger.warning("Không đọc được alert.v1.schema.json (%s); dùng hằng số fallback", type(exc).__name__)
    return tuple(FALLBACK_ALERT_SEVERITIES), tuple(FALLBACK_ALERT_RULES)


ALERT_SEVERITIES, ALERT_RULES = load_alert_schema_enums()


def default_telegram_config() -> Dict[str, Any]:
    return {
        "enabled": False,
        "severities": list(ALERT_SEVERITIES),
        "rules": list(ALERT_RULES),
        "notify_resolved": True,
    }


def _validate_enum_list(value: Any, allowed: Tuple[str, ...], field: str) -> List[str]:
    if not isinstance(value, list):
        raise ValidationError(f"'{field}' phải là danh sách chuỗi", field=field)
    allowed_set = set(allowed)
    seen = set()
    cleaned: List[str] = []
    for item in value:
        if not isinstance(item, str) or item not in allowed_set:
            raise ValidationError(
                f"Giá trị không hợp lệ trong '{field}'. Cho phép: {', '.join(allowed)}",
                field=field,
            )
        if item in seen:
            raise ValidationError(f"'{field}' không được chứa giá trị trùng lặp", field=field)
        seen.add(item)
        cleaned.append(item)
    return cleaned


def _validate_telegram_field(key: str, value: Any) -> Any:
    field = f"notifications.telegram.{key}"
    if key in ("enabled", "notify_resolved"):
        if not isinstance(value, bool):
            raise ValidationError(f"'{field}' phải là giá trị boolean", field=field)
        return value
    if key == "severities":
        return _validate_enum_list(value, ALERT_SEVERITIES, field)
    if key == "rules":
        return _validate_enum_list(value, ALERT_RULES, field)
    raise ValidationError(
        f"Không được phép lưu trường '{key}' trong notifications.telegram",
        field=field,
    )


def _sanitize_telegram_config(raw: Any) -> Dict[str, Any]:
    """Chỉ giữ lại 4 trường cho phép của notifications.telegram; loại bỏ mọi bí mật/trường lạ."""
    defaults = default_telegram_config()
    if not isinstance(raw, Mapping):
        return defaults
    result = copy.deepcopy(defaults)
    for key in ("enabled", "notify_resolved"):
        if isinstance(raw.get(key), bool):
            result[key] = raw[key]
    for key, allowed in (("severities", ALERT_SEVERITIES), ("rules", ALERT_RULES)):
        val = raw.get(key)
        if isinstance(val, list):
            seen = set()
            allowed_set = set(allowed)
            cleaned: List[str] = []
            for item in val:
                if isinstance(item, str) and item in allowed_set and item not in seen:
                    seen.add(item)
                    cleaned.append(item)
            result[key] = cleaned
    return result


def _deep_merge(base: Dict[str, Any], override: Mapping[str, Any]) -> Dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _validate_and_normalize_path_value(
    parts: List[str],
    value: Any,
    current_config: Dict[str, Any],
) -> Tuple[List[str], Any]:
    if not parts or parts[0] != "notifications":
        return parts, value
    if len(parts) == 1:
        if not isinstance(value, dict):
            raise ValidationError("'notifications' phải là object", field="notifications")
        unexpected = set(value.keys()) - {"telegram"}
        if unexpected:
            bad = sorted(unexpected)[0]
            raise ValidationError(
                f"Không được phép lưu trường '{bad}' trong notifications",
                field=f"notifications.{bad}",
            )
        current_tg = (current_config.get("notifications") or {}).get("telegram")
        if "telegram" not in value:
            return parts, {"telegram": _sanitize_telegram_config(current_tg)}
        _, normalized_tg = _validate_and_normalize_path_value(
            ["notifications", "telegram"], value["telegram"], current_config
        )
        return parts, {"telegram": normalized_tg}

    if parts[1] != "telegram":
        raise ValidationError(
            f"Không được phép lưu cấu hình tại '{'.'.join(parts)}'",
            field=".".join(parts),
        )

    if len(parts) == 2:
        if not isinstance(value, dict):
            raise ValidationError("'notifications.telegram' phải là object", field="notifications.telegram")
        unexpected = set(value.keys()) - TELEGRAM_ALLOWED_KEYS
        if unexpected:
            bad = sorted(unexpected)[0]
            raise ValidationError(
                f"Không được phép lưu trường '{bad}' trong notifications.telegram",
                field=f"notifications.telegram.{bad}",
            )
        base = _sanitize_telegram_config((current_config.get("notifications") or {}).get("telegram"))
        for key, field_val in value.items():
            base[key] = _validate_telegram_field(key, field_val)
        return parts, base

    if len(parts) == 3:
        return parts, _validate_telegram_field(parts[2], value)

    raise ValidationError(
        f"Không được phép lưu cấu hình tại '{'.'.join(parts)}'",
        field=".".join(parts),
    )


def _apply_path_value(config: Dict[str, Any], parts: List[str], value: Any, full_path: str) -> None:
    current = config
    for i, part in enumerate(parts[:-1]):
        if part not in current:
            current[part] = {}
        elif not isinstance(current[part], dict):
            raise ConfigurationError(
                f"Cannot set configuration at '{full_path}': '{'.'.join(parts[:i+1])}' is not a dictionary"
            )
        current = current[part]
    current[parts[-1]] = copy.deepcopy(value)


class SystemConfigManager:
    """
    Quản lý cấu hình tập trung cho hệ thống.
    """

    _instance = None

    def __new__(cls, *args, **kwargs):
        """Singleton pattern. Tham số chỉ dùng ở lần khởi tạo đầu."""
        if cls._instance is None:
            cls._instance = super(SystemConfigManager, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self, document_store=None, redis_client=None, config_loader=None):
        """Khởi tạo SystemConfigManager với dependency inject được."""
        if self._initialized:
            return

        logger.info("Initializing SystemConfigManager")

        factory = ServiceFactory()
        self.redis_client = redis_client or factory.create_redis_client()
        self.document_store = document_store or factory.create_document_store("system_config")
        self.config_loader = config_loader or factory.get_config_loader()
        self._lock = threading.RLock()

        # Khóa Redis cho cấu hình hệ thống
        self.redis_config_key = "system:config"

        # Cấu hình mặc định
        self._default_config = {
            "system": {
                "name": "Core Operations Service",
                "version": os.getenv("API_VERSION", "0.1.0"),
                "environment": os.getenv("ENVIRONMENT", "development"),
                "log_level": "INFO"
            },
            "data_collection": {
                "enabled": True,
                "interval": 60,
                "storage_days": 30
            },
            "sensors": {
                "light": {
                    "enabled": True,
                    "thresholds": {
                        "min": 200.0,
                        "max": 10000.0,
                        "optimal_min": 1000.0,
                        "optimal_max": 7000.0
                    }
                },
                "temperature": {
                    "enabled": True,
                    "thresholds": {
                        "min": 10.0,
                        "max": 40.0,
                        "optimal_min": 18.0,
                        "optimal_max": 30.0
                    }
                },
                "humidity": {
                    "enabled": True,
                    "thresholds": {
                        "min": 30.0,
                        "max": 90.0,
                        "optimal_min": 40.0,
                        "optimal_max": 70.0
                    }
                },
                "soil_moisture": {
                    "enabled": True,
                    "thresholds": {
                        "min": 20.0,
                        "max": 90.0,
                        "optimal_min": 40.0,
                        "optimal_max": 70.0
                    }
                }
            },
            "irrigation": {
                "pump": {
                    "max_runtime": 1800,
                    "min_interval": 3600,
                    "water_rate": 0.5
                },
                "auto": {
                    "enabled": False,
                    "min_decision_interval": 3600,
                    "moisture_thresholds": {
                        "critical": 20.0,
                        "low": 30.0,
                        "optimal": 50.0
                    },
                    "watering_durations": {
                        "light": 60,
                        "normal": 180,
                        "heavy": 300
                    }
                },
                "scheduler": {
                    "enabled": True,
                    "check_interval": 60
                }
            },
            "notifications": {
                "telegram": default_telegram_config()
            }
        }

        # Cấu hình hiện tại
        self._config = copy.deepcopy(self._default_config)

        # Tải cấu hình
        self._load_config()

        self._initialized = True
        logger.info("SystemConfigManager initialized")

    def _sanitize_full_config(self, raw: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
        merged = _deep_merge(self._default_config, raw or {})
        notifications = merged.get("notifications")
        if not isinstance(notifications, Mapping):
            merged["notifications"] = {"telegram": default_telegram_config()}
        else:
            merged["notifications"] = {
                "telegram": _sanitize_telegram_config(notifications.get("telegram"))
            }
        return merged

    def _decode_stored(self, value: Any) -> Optional[Dict[str, Any]]:
        if value is None:
            return None
        if isinstance(value, (bytes, bytearray)):
            value = value.decode("utf-8", errors="ignore")
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                return None
        return value if isinstance(value, dict) else None

    def _refresh_from_store(self) -> None:
        """Đồng bộ cấu hình mới nhất từ Redis / DocumentStore để worker khác luôn thấy thay đổi."""
        try:
            raw_redis = self._decode_stored(self.redis_client.get(self.redis_config_key))
            if raw_redis is not None:
                self._config = self._sanitize_full_config(raw_redis)
                return
            raw_doc = self._decode_stored(self.document_store.get("config"))
            if raw_doc is not None:
                self._config = self._sanitize_full_config(raw_doc)
                return
        except Exception as exc:  # noqa: BLE001
            logger.warning("Không đọc mới được cấu hình hệ thống: %s", type(exc).__name__)

    def _load_config(self) -> None:
        """Tải cấu hình từ cache Redis, rồi DocumentStore."""
        try:
            redis_config = self._decode_stored(self.redis_client.get(self.redis_config_key))
            if redis_config is not None:
                logger.info("Loaded system config from Redis")
                self._config = self._sanitize_full_config(redis_config)
                return

            stored_config = self._decode_stored(self.document_store.get("config"))
            if stored_config is not None:
                logger.info("Loaded system config from the document store")
                self._config = self._sanitize_full_config(stored_config)
                self.redis_client.set(self.redis_config_key, self._config)
        except Exception as e:
            logger.error(f"Error loading system config: {str(e)}")
            logger.warning("Using default system config")

    def save_config(self) -> bool:
        """Lưu cấu hình hiện tại."""
        with self._lock:
            try:
                self._config = self._sanitize_full_config(self._config)
                self._config["_last_updated"] = datetime.now(timezone.utc).isoformat()
                self.redis_client.set(self.redis_config_key, self._config)
                self.document_store.set("config", self._config)
                logger.info("Saved system config")
                return True
            except Exception as e:
                logger.error(f"Error saving system config: {str(e)}")
                return False

    def get_config(self) -> Dict[str, Any]:
        """Lấy toàn bộ cấu hình hệ thống (đã đọc mới và loại bí mật)."""
        with self._lock:
            self._refresh_from_store()
            self._config = self._sanitize_full_config(self._config)
            return copy.deepcopy(self._config)

    def get(self, path: str, default: Any = None) -> Any:
        """Lấy giá trị cấu hình theo đường dẫn."""
        if not path:
            return default
        with self._lock:
            self._refresh_from_store()
            self._config = self._sanitize_full_config(self._config)
            parts = path.split(".")
            current: Any = self._config
            for part in parts:
                if isinstance(current, dict) and part in current:
                    current = current[part]
                else:
                    return default
            return copy.deepcopy(current)

    def set(self, path: str, value: Any) -> bool:
        """Đặt giá trị cấu hình theo đường dẫn."""
        if not path:
            raise ConfigurationError("Configuration path cannot be empty")
        with self._lock:
            self._refresh_from_store()
            parts = path.split(".")
            if any(not part for part in parts):
                raise ValidationError(f"Đường dẫn cấu hình không hợp lệ: '{path}'", field="path")
            parts, normalized_value = _validate_and_normalize_path_value(parts, value, self._config)
            candidate = copy.deepcopy(self._config)
            _apply_path_value(candidate, parts, normalized_value, path)
            self._config = candidate
            return self.save_config()

    def update(self, updates: Dict[str, Any]) -> bool:
        """Cập nhật nhiều giá trị cấu hình một cách nguyên tử sau khi kiểm tra."""
        with self._lock:
            self._refresh_from_store()
            candidate = copy.deepcopy(self._config)
            success = True
            for path, value in updates.items():
                if not path:
                    continue
                parts = path.split(".")
                if any(not part for part in parts):
                    raise ValidationError(f"Đường dẫn cấu hình không hợp lệ: '{path}'", field="path")
                parts, normalized_value = _validate_and_normalize_path_value(parts, value, candidate)
                try:
                    _apply_path_value(candidate, parts, normalized_value, path)
                except Exception as e:
                    logger.error(f"Error updating config at '{path}': {str(e)}")
                    success = False
            if success:
                self._config = candidate
                return self.save_config()
            return False

    def reset(self, path: Optional[str] = None) -> bool:
        """Đặt lại cấu hình về mặc định."""
        with self._lock:
            self._refresh_from_store()
            if path is None:
                self._config = copy.deepcopy(self._default_config)
                return self.save_config()

            parts = path.split(".")
            if parts and parts[0] == "notifications":
                allowed_reset_paths = (
                    ["notifications"],
                    ["notifications", "telegram"],
                    *([["notifications", "telegram", key] for key in sorted(TELEGRAM_ALLOWED_KEYS)]),
                )
                if parts not in allowed_reset_paths:
                    raise ValidationError(
                        f"Không được phép đặt lại cấu hình tại '{path}'",
                        field="path",
                    )

            current_default: Any = self._default_config
            for part in parts:
                if isinstance(current_default, dict) and part in current_default:
                    current_default = current_default[part]
                else:
                    logger.warning(f"Path '{path}' not found in default configuration")
                    return False

            return self.set(path, copy.deepcopy(current_default))
