"""Các hàm tra cứu và đánh giá an toàn bơm cho bot Telegram.

Dùng cùng repository và quy tắc đọc dữ liệu như `src/api/routes/bigdata_routes.py`.
Mọi số đo thiếu đều giữ `None` và hiển thị là "thiếu" / "chưa có dữ liệu", không đổi thành 0.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from redis import RedisError

from config.sensor_catalog import SENSOR_CATALOG
from src.adapters.bigdata.actuator_feedback import pump_state_key
from src.adapters.bigdata.pipeline_metrics_reader import read_pipeline_metrics
from src.adapters.bigdata.pump_commands import GREENHOUSE_ID_RE, ZONE_ID_RE
from src.adapters.bigdata.redis_latest_repository import ACTIVE_ZONES_SCAN_COUNT, latest_key, parse_utc
from src.core.ports import DependencyUnavailable

DEPENDENCY_ERRORS = (DependencyUnavailable, RedisError)
SENSORS: Dict[str, Dict[str, Any]] = {s["sensor_type"]: s for s in SENSOR_CATALOG["sensors"]}
ZONE_SENSORS: List[str] = [name for name, s in SENSORS.items() if s["scope"] == "zone"]
GREENHOUSE_SENSORS: List[str] = [name for name, s in SENSORS.items() if s["scope"] == "greenhouse"]
ZONE_STALE_AFTER_S: int = min(SENSORS[name]["stale_after_s"] for name in ZONE_SENSORS)
LOCAL_TZ: str = SENSOR_CATALOG["topology"]["timezone"]
ALERT_WINDOW_DAYS = 7
MAX_MESSAGE_LEN = 3900

RULE_LABELS_VI: Dict[str, str] = {
    "threshold": "Vượt ngưỡng",
    "out_of_range": "Ngoài dải đo",
    "stuck_sensor": "Cảm biến bị kẹt",
    "device_silent": "Thiết bị mất tín hiệu",
    "pump_no_flow": "Bơm không có nước",
    "leak": "Rò rỉ nước",
}
SEVERITY_LABELS_VI: Dict[str, str] = {
    "warning": "Cảnh báo",
    "critical": "Nghiêm trọng",
}
STATUS_LABELS_VI: Dict[str, str] = {
    "normal": "bình thường",
    "warning": "cảnh báo",
    "critical": "nghiêm trọng",
    "unknown": "chưa rõ",
}
PUMP_STATE_LABELS_VI: Dict[Optional[str], str] = {
    "on": "BẬT",
    "off": "TẮT",
    None: "chưa xác nhận",
}
COMMAND_STATUS_LABELS_VI: Dict[str, str] = {
    "pending": "⏳ Đang chờ thiết bị xác nhận",
    "applied": "✅ Đã thực hiện",
    "rejected": "⛔ Bị từ chối",
    "expired": "⌛ Đã hết hạn",
    "failed": "❌ Thất bại",
}
REASON_LABELS_VI: Dict[str, str] = {
    "missing_field": "thiếu trường dữ liệu trong lệnh",
    "local_controller": "bộ điều khiển cục bộ từ chối",
    "scope_mismatch": "sai phạm vi nhà kính/zone",
    "invalid_action": "thao tác không hợp lệ",
    "invalid_timestamp": "mốc thời gian không hợp lệ",
    "invalid_duration": "thời lượng không hợp lệ",
    "actuator_fault": "lỗi thiết bị bơm",
    "no_result": "quá hạn nhưng không nhận được phản hồi từ thiết bị",
}

UNSAFE_ZONE_ALWAYS_RULES = frozenset({"leak", "pump_no_flow", "device_silent"})
UNSAFE_ZONE_WATER_RULES = frozenset({"stuck_sensor", "out_of_range"})
WATER_CRITICAL_SENSORS = frozenset({"water_flow", "water_level", "soil_moisture"})


@dataclass(frozen=True)
class QueryResult:
    text: str
    reply_markup: Optional[Dict[str, Any]] = None
    data: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class PumpSafety:
    allow_on: bool
    reasons: Tuple[str, ...] = ()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return "" if value is None else str(value)


def _zone_order(zone_id: str):
    return (0, int(zone_id[1:])) if zone_id[1:].isdigit() else (1, zone_id)


def _fmt_number(value: Any, decimals: int = 2) -> str:
    if value is None or isinstance(value, bool):
        return "thiếu"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "thiếu"
    if num != num:  # NaN
        return "thiếu"
    text = f"{num:.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def _fmt_value(value: Any, unit: str = "", decimals: int = 2) -> str:
    formatted = _fmt_number(value, decimals=decimals)
    if formatted == "thiếu":
        return "thiếu"
    if not unit:
        return formatted
    sep = "" if unit == "%" else " "
    return f"{formatted}{sep}{unit}"


def _fmt_percent_ratio(ratio: Any) -> str:
    if ratio is None or isinstance(ratio, bool):
        return "thiếu"
    try:
        num = float(ratio) * 100.0
    except (TypeError, ValueError):
        return "thiếu"
    if num != num:
        return "thiếu"
    return f"{_fmt_number(num, decimals=1)}%"


def _fmt_local_time(value: Any) -> str:
    dt = value if isinstance(value, datetime) else parse_utc(_text(value) if value is not None else None)
    if dt is None:
        return "chưa rõ"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ZoneInfo(LOCAL_TZ)).strftime("%H:%M:%S %d/%m")


def _truncate(text: str, limit: int = MAX_MESSAGE_LEN) -> str:
    if len(text) <= limit:
        return text
    suffix = "\n… (đã rút gọn)"
    return text[: max(0, limit - len(suffix))] + suffix


def _valid_gh(gh: Optional[str]) -> bool:
    return isinstance(gh, str) and bool(GREENHOUSE_ID_RE.match(gh))


def _valid_zone(zone: Optional[str]) -> bool:
    return isinstance(zone, str) and bool(ZONE_ID_RE.match(zone))


def _decode_hash(raw: Any) -> Dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    return {_text(k): _text(v) for k, v in raw.items()}


def _list_greenhouses(redis, target_gh: Optional[str] = None) -> List[Tuple[str, List[str]]]:
    if target_gh is not None:
        members = [_text(z) for z in (redis.smembers(f"gh:{target_gh}:active_zones") or ())]
        return [(target_gh, sorted(members, key=_zone_order))]
    greenhouses: List[Tuple[str, List[str]]] = []
    for raw_key in sorted(_text(k) for k in redis.scan_iter(match="gh:*:active_zones", count=ACTIVE_ZONES_SCAN_COUNT)):
        parts = raw_key.split(":")
        if len(parts) != 3:
            continue
        gh = parts[1]
        if not _valid_gh(gh):
            continue
        members = [_text(z) for z in (redis.smembers(raw_key) or ())]
        greenhouses.append((gh, sorted(members, key=_zone_order)))
    return greenhouses


def _read_pump_info(factory, gh: str, zone: str) -> Tuple[Optional[str], Optional[str], Optional[Dict[str, Any]], Optional[str]]:
    """Trả (state, event_time, control, error)."""
    try:
        reader = factory.command_status_reader()
        raw = reader.redis.hgetall(pump_state_key(gh, zone)) or {} if hasattr(reader, "redis") else {}
        state_hash = _decode_hash(raw)
        control = reader.control(gh, zone)
        return state_hash.get("state") or None, state_hash.get("event_time") or None, control, None
    except DEPENDENCY_ERRORS as exc:
        return None, None, None, str(exc)
    except Exception as exc:  # noqa: BLE001
        return None, None, None, type(exc).__name__


def _read_zone_readings(factory, gh: str, zone: str, now: datetime) -> Dict[str, Optional[Dict[str, Any]]]:
    repo = factory.create_time_series_repository()
    readings: Dict[str, Optional[Dict[str, Any]]] = {}
    for sensor, definition in SENSORS.items():
        point = repo.get_latest(gh, zone, sensor)
        if point is None:
            readings[sensor] = None
            continue
        event_time = point.event_time
        if event_time.tzinfo is None:
            event_time = event_time.replace(tzinfo=timezone.utc)
        age = (now - event_time).total_seconds()
        readings[sensor] = {
            "value": point.value,
            "unit": point.unit or definition["unit"],
            "status": point.status or "unknown",
            "quality": point.quality or "invalid",
            "scope": definition["scope"],
            "event_time": event_time,
            "age_s": round(age, 1),
            "is_stale": age > definition["stale_after_s"],
            "source": point.source,
        }
    return readings


def _read_active_alerts(
    factory,
    gh: str,
    now: datetime,
    limit: int = 100,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    start = now - timedelta(days=ALERT_WINDOW_DAYS)
    try:
        items, _cursor = factory.create_alerts_repository().query(
            gh, start, now, severity=None, rule=None, status="active", limit=limit
        )
    except DEPENDENCY_ERRORS as exc:
        return [], str(exc)
    except Exception as exc:  # noqa: BLE001
        return [], type(exc).__name__
    active = [item for item in (items or []) if isinstance(item, Mapping) and not item.get("resolved")]
    active.sort(key=lambda item: _text(item.get("started_at")), reverse=True)
    return active, None


def _alert_reason_label(alert: Mapping[str, Any]) -> str:
    rule = _text(alert.get("rule"))
    sensor = _text(alert.get("sensor_type"))
    rule_label = RULE_LABELS_VI.get(rule, rule or "cảnh báo")
    sensor_label = SENSORS[sensor]["label"] if sensor in SENSORS else sensor
    return f"{rule_label} ({sensor_label})" if sensor_label else rule_label


def evaluate_pump_safety(
    gh: str,
    zone: str,
    readings: Mapping[str, Optional[Mapping[str, Any]]],
    active_alerts: Sequence[Mapping[str, Any]],
    alerts_error: Optional[str] = None,
) -> PumpSafety:
    """Không gợi ý hoặc cho phép bật bơm khi rò rỉ, bơm không nước, hoặc tín hiệu không đáng tin cậy."""
    reasons: List[str] = []

    if alerts_error is not None:
        reasons.append("không kiểm tra được cảnh báo hiện tại (an toàn tạm chặn bật bơm)")

    for alert in active_alerts:
        if alert.get("resolved"):
            continue
        alert_zone = alert.get("zone_id")
        if alert_zone not in (zone, None):
            continue
        rule = _text(alert.get("rule"))
        sensor = _text(alert.get("sensor_type")) or None
        severity = _text(alert.get("severity"))
        if alert_zone is None:
            if rule in ("leak", "device_silent"):
                reasons.append(f"cảnh báo toàn nhà kính: {_alert_reason_label(alert)}")
            elif sensor == "water_level" and (
                rule in ("stuck_sensor", "out_of_range", "device_silent")
                or (rule == "threshold" and severity == "critical")
            ):
                reasons.append(f"cảnh báo bồn nước: {_alert_reason_label(alert)}")
        else:
            if rule in UNSAFE_ZONE_ALWAYS_RULES:
                reasons.append(f"đang có {_alert_reason_label(alert)}")
            elif rule in UNSAFE_ZONE_WATER_RULES and (sensor in WATER_CRITICAL_SENSORS or sensor is None):
                reasons.append(f"tín hiệu không đáng tin cậy: {_alert_reason_label(alert)}")

    for sensor_key, label in (("water_level", "mực nước bồn chứa"), ("water_flow", "lưu lượng nước")):
        reading = readings.get(sensor_key)
        if reading is None:
            reasons.append(f"thiếu dữ liệu {label}")
            continue
        if reading.get("value") is None:
            reasons.append(f"giá trị {label} bị thiếu")
        if reading.get("quality") != "valid":
            reasons.append(f"tín hiệu {label} không hợp lệ")
        if reading.get("is_stale"):
            reasons.append(f"tín hiệu {label} bị cũ ({_fmt_number(reading.get('age_s'), 0)}s)")
        if sensor_key == "water_level" and reading.get("status") == "critical":
            reasons.append("mực nước bồn chứa ở mức nghiêm trọng")

    deduped = tuple(dict.fromkeys(reasons))
    return PumpSafety(allow_on=not deduped, reasons=deduped)


def check_zone_pump_on_safety(factory, gh: str, zone: str, now: Optional[datetime] = None) -> PumpSafety:
    """Đọc lại cảm biến và cảnh báo hiện tại trước khi đề nghị hoặc xác nhận bật bơm."""
    moment = now or _utc_now()
    if not _valid_gh(gh) or not _valid_zone(zone):
        return PumpSafety(allow_on=False, reasons=("mã nhà kính hoặc zone không hợp lệ",))
    try:
        readings = _read_zone_readings(factory, gh, zone, moment)
    except DEPENDENCY_ERRORS:
        return PumpSafety(allow_on=False, reasons=("không đọc được dữ liệu cảm biến hiện tại",))
    except Exception:  # noqa: BLE001
        return PumpSafety(allow_on=False, reasons=("không đọc được dữ liệu cảm biến hiện tại",))
    active_alerts, alerts_error = _read_active_alerts(factory, gh, moment)
    return evaluate_pump_safety(gh, zone, readings, active_alerts, alerts_error=alerts_error)


def _zone_control_markup(gh: str, zone: str, can_control: bool, allow_on: bool) -> Dict[str, Any]:
    rows: List[List[Dict[str, str]]] = []
    if can_control:
        if allow_on:
            rows.append([
                {"text": "💧 Bật 1 phút", "callback_data": f"pmp:ask:{gh}:{zone}:on:60"},
                {"text": "💧 Bật 5 phút", "callback_data": f"pmp:ask:{gh}:{zone}:on:300"},
            ])
        rows.append([{"text": "🛑 Tắt bơm", "callback_data": f"pmp:ask:{gh}:{zone}:off:0"}])
    rows.append([
        {"text": "🔄 Làm mới", "callback_data": f"cmd:zone:{gh}:{zone}"},
        {"text": "⚠️ Cảnh báo", "callback_data": f"cmd:alerts:{gh}"},
    ])
    return {"inline_keyboard": rows}


def query_status(factory, gh: Optional[str] = None, now: Optional[datetime] = None) -> QueryResult:
    moment = now or _utc_now()
    if gh is not None and not _valid_gh(gh):
        return QueryResult("Mã nhà kính phải có dạng ghNN (ví dụ: /status gh01).")

    try:
        redis = factory.create_redis_client().redis
        greenhouses = _list_greenhouses(redis, target_gh=gh)
    except DEPENDENCY_ERRORS as exc:
        return QueryResult(f"Không đọc được trạng thái từ Redis: {exc}")

    if not greenhouses:
        if gh:
            return QueryResult(
                f"Nhà kính {gh}: chưa có dữ liệu zone hoạt động.",
                reply_markup={"inline_keyboard": [[{"text": "🔄 Làm mới", "callback_data": f"cmd:status:{gh}"}]]},
            )
        return QueryResult(
            "Chưa có nhà kính nào gửi dữ liệu.",
            reply_markup={"inline_keyboard": [[{"text": "🔄 Làm mới", "callback_data": "cmd:status"}]]},
        )

    lines: List[str] = [f"📊 Trạng thái nhà kính ({_fmt_local_time(moment)}):"]
    detail_buttons: List[Dict[str, str]] = []
    repo = factory.create_time_series_repository()

    for gh_id, zone_ids in greenhouses:
        water_line = "thiếu dữ liệu"
        try:
            water_point = repo.get_latest(gh_id, None, "water_level")
            if water_point is not None:
                water_event = water_point.event_time
                if water_event.tzinfo is None:
                    water_event = water_event.replace(tzinfo=timezone.utc)
                water_age = (moment - water_event).total_seconds()
                stale_tag = " (cũ)" if water_age > SENSORS["water_level"]["stale_after_s"] else ""
                status_tag = STATUS_LABELS_VI.get(water_point.status, water_point.status)
                water_line = f"{_fmt_value(water_point.value, water_point.unit or '%')} [{status_tag}]{stale_tag}"
        except DEPENDENCY_ERRORS:
            water_line = "không đọc được"
        lines.append(f"\n🏠 {gh_id} · Mực nước bồn: {water_line}")

        if not zone_ids:
            lines.append("  • Chưa có zone hoạt động.")
            continue

        pipe = redis.pipeline(transaction=False)
        for zone_id in zone_ids:
            for sensor in ZONE_SENSORS:
                pipe.hget(latest_key(gh_id, zone_id, sensor), "event_time")
        stamps = [_text(s) if s else "" for s in pipe.execute()]

        for i, zone_id in enumerate(zone_ids):
            seen = [s for s in stamps[i * len(ZONE_SENSORS):(i + 1) * len(ZONE_SENSORS)] if s]
            last_seen = max(seen) if seen else None
            last_dt = parse_utc(last_seen) if last_seen else None
            age = (moment - last_dt).total_seconds() if last_dt else None
            is_stale = age is None or age > ZONE_STALE_AFTER_S
            state_label = f"cũ ({_fmt_number(age, 0)}s)" if (is_stale and age is not None) else (
                "thiếu tín hiệu" if age is None else f"hoạt động ({_fmt_number(age, 0)}s)"
            )
            pump_state, _, _, pump_err = _read_pump_info(factory, gh_id, zone_id)
            pump_text = "không rõ" if pump_err else PUMP_STATE_LABELS_VI.get(pump_state, str(pump_state))
            lines.append(f"  • {zone_id}: {state_label} | Bơm: {pump_text}")
            if len(detail_buttons) < 8:
                label = f"🔍 {gh_id}/{zone_id}" if gh is None else f"🔍 {zone_id}"
                detail_buttons.append({"text": label, "callback_data": f"cmd:zone:{gh_id}:{zone_id}"})

    rows: List[List[Dict[str, str]]] = [
        detail_buttons[i:i + 2] for i in range(0, len(detail_buttons), 2)
    ]
    refresh_cb = f"cmd:status:{gh}" if gh else "cmd:status"
    rows.append([{"text": "🔄 Làm mới", "callback_data": refresh_cb}])
    return QueryResult(_truncate("\n".join(lines)), reply_markup={"inline_keyboard": rows})


def query_zone(
    factory,
    gh: str,
    zone: str,
    can_control: bool = False,
    now: Optional[datetime] = None,
) -> QueryResult:
    moment = now or _utc_now()
    if not _valid_gh(gh) or not _valid_zone(zone):
        return QueryResult("Cú pháp: /zone <nhà_kính> <zone> (ví dụ: /zone gh01 z1).")

    try:
        readings = _read_zone_readings(factory, gh, zone, moment)
    except DEPENDENCY_ERRORS as exc:
        return QueryResult(
            f"Không đọc được dữ liệu {gh}/{zone}: {exc}",
            reply_markup={"inline_keyboard": [[{"text": "🔄 Làm mới", "callback_data": f"cmd:zone:{gh}:{zone}"}]]},
        )

    pump_state, pump_event_time, control, pump_err = _read_pump_info(factory, gh, zone)
    active_alerts, alerts_error = _read_active_alerts(factory, gh, moment)
    zone_alerts = [a for a in active_alerts if a.get("zone_id") in (zone, None)]
    safety = evaluate_pump_safety(gh, zone, readings, active_alerts, alerts_error=alerts_error)

    lines: List[str] = [f"📍 Chi tiết {gh}/{zone} ({_fmt_local_time(moment)}):"]
    for sensor, definition in SENSORS.items():
        label = definition["label"]
        scope_tag = " (toàn nhà kính)" if definition["scope"] == "greenhouse" else ""
        item = readings.get(sensor)
        if item is None:
            lines.append(f"• {label}{scope_tag}: thiếu dữ liệu")
            continue
        value_text = _fmt_value(item["value"], item["unit"])
        status_text = STATUS_LABELS_VI.get(item["status"], item["status"])
        flags: List[str] = []
        if item["quality"] != "valid":
            flags.append("không hợp lệ")
        if item["is_stale"]:
            flags.append(f"cũ {_fmt_number(item['age_s'], 0)}s")
        flag_text = f" [{' | '.join(flags)}]" if flags else ""
        lines.append(f"• {label}{scope_tag}: {value_text} ({status_text}){flag_text}")

    if pump_err:
        lines.append(f"\n🚿 Bơm: không đọc được ({pump_err})")
    else:
        pump_text = PUMP_STATE_LABELS_VI.get(pump_state, str(pump_state))
        when_text = f" lúc {_fmt_local_time(pump_event_time)}" if pump_event_time else ""
        lines.append(f"\n🚿 Bơm: {pump_text}{when_text}")
        if control:
            holder = _text(control.get("actor")) or "chưa rõ"
            action = _text(control.get("action")) or "chưa rõ"
            until = _fmt_local_time(control.get("until"))
            lines.append(f"🔒 Đang giữ quyền: {holder} ({action}) tới {until}")

    if alerts_error:
        lines.append(f"⚠️ Cảnh báo hiện tại: không kiểm tra được ({alerts_error})")
    elif zone_alerts:
        lines.append(f"⚠️ Cảnh báo đang mở ({len(zone_alerts)}):")
        for alert in zone_alerts[:5]:
            sev = SEVERITY_LABELS_VI.get(_text(alert.get("severity")), _text(alert.get("severity")))
            scope = "toàn nhà kính" if alert.get("zone_id") is None else zone
            lines.append(f"  - [{sev}] {_alert_reason_label(alert)} ({scope})")
    else:
        lines.append("✅ Không có cảnh báo đang mở liên quan tới zone này.")

    if can_control and not safety.allow_on:
        lines.append("\n⛔ Chưa gợi ý bật bơm vì:")
        for reason in safety.reasons[:4]:
            lines.append(f"  - {reason}")
    elif not can_control:
        lines.append("\nℹ️ Vai trò hiện tại chỉ có quyền xem, không được điều khiển bơm.")

    markup = _zone_control_markup(gh, zone, can_control=can_control, allow_on=safety.allow_on)
    return QueryResult(
        _truncate("\n".join(lines)),
        reply_markup=markup,
        data={"safety": safety, "pump_state": pump_state, "readings": readings, "alerts": zone_alerts},
    )


def query_alerts(factory, gh: Optional[str] = None, now: Optional[datetime] = None) -> QueryResult:
    moment = now or _utc_now()
    if gh is not None and not _valid_gh(gh):
        return QueryResult("Mã nhà kính phải có dạng ghNN (ví dụ: /alerts gh01).")

    if gh is not None:
        gh_ids = [gh]
    else:
        try:
            redis = factory.create_redis_client().redis
            gh_ids = [gh_id for gh_id, _ in _list_greenhouses(redis)]
        except DEPENDENCY_ERRORS as exc:
            return QueryResult(f"Không đọc được danh sách nhà kính từ Redis: {exc}")
        if not gh_ids:
            return QueryResult(
                "Chưa có nhà kính nào đang hoạt động.",
                reply_markup={"inline_keyboard": [[{"text": "🔄 Làm mới", "callback_data": "cmd:alerts"}]]},
            )

    collected: List[Tuple[str, Dict[str, Any]]] = []
    errors: List[str] = []
    start = moment - timedelta(days=ALERT_WINDOW_DAYS)
    alerts_repo = factory.create_alerts_repository()

    for gh_id in gh_ids:
        try:
            items, _cursor = alerts_repo.query(gh_id, start, moment, severity=None, rule=None, status="active", limit=50)
        except DEPENDENCY_ERRORS as exc:
            errors.append(f"{gh_id}: {exc}")
            continue
        except ValueError as exc:
            errors.append(f"{gh_id}: {exc}")
            continue
        for item in items or []:
            if isinstance(item, Mapping) and not item.get("resolved"):
                collected.append((gh_id, dict(item)))

    collected.sort(key=lambda pair: _text(pair[1].get("started_at")), reverse=True)
    refresh_cb = f"cmd:alerts:{gh}" if gh else "cmd:alerts"

    if not collected and errors:
        return QueryResult(
            "Không đọc được cảnh báo (Cassandra chưa sẵn sàng):\n" + "\n".join(f"• {e}" for e in errors),
            reply_markup={"inline_keyboard": [[{"text": "🔄 Làm mới", "callback_data": refresh_cb}]]},
        )

    scope_label = gh if gh else "tất cả nhà kính"
    lines: List[str] = [f"⚠️ Cảnh báo đang mở ({scope_label}, {ALERT_WINDOW_DAYS} ngày gần nhất):"]
    if not collected:
        lines.append("Không có cảnh báo nào đang mở.")
    else:
        for gh_id, alert in collected[:15]:
            sev = SEVERITY_LABELS_VI.get(_text(alert.get("severity")), _text(alert.get("severity")) or "chưa rõ")
            zone = alert.get("zone_id")
            where = f"{gh_id}/{zone}" if zone else f"{gh_id} (toàn nhà kính)"
            sensor = _text(alert.get("sensor_type"))
            unit = SENSORS[sensor]["unit"] if sensor in SENSORS else ""
            val = _fmt_value(alert.get("value"), unit)
            thr = _fmt_value(alert.get("threshold"), unit)
            started = _fmt_local_time(alert.get("started_at"))
            lines.append(
                f"• [{sev}] {where} · {_alert_reason_label(alert)}\n"
                f"  Giá trị: {val} | Ngưỡng: {thr} | Từ: {started}"
            )
        if len(collected) > 15:
            lines.append(f"… và {len(collected) - 15} cảnh báo khác.")

    if errors:
        lines.append("\nMột số nhà kính không đọc được cảnh báo: " + "; ".join(errors))

    lines.append("\n(Lưu ý: chỉ gồm cảnh báo bắt đầu trong 7 ngày qua.)")

    detail_buttons: List[Dict[str, str]] = []
    seen_targets = set()
    for gh_id, alert in collected:
        zone = alert.get("zone_id")
        if zone and _valid_gh(gh_id) and _valid_zone(zone) and (gh_id, zone) not in seen_targets:
            seen_targets.add((gh_id, zone))
            detail_buttons.append({"text": f"🔍 {gh_id}/{zone}", "callback_data": f"cmd:zone:{gh_id}:{zone}"})
            if len(detail_buttons) >= 6:
                break

    rows: List[List[Dict[str, str]]] = [detail_buttons[i:i + 2] for i in range(0, len(detail_buttons), 2)]
    rows.append([{"text": "🔄 Làm mới", "callback_data": refresh_cb}])
    return QueryResult(_truncate("\n".join(lines)), reply_markup={"inline_keyboard": rows})


def query_pipeline(factory, now: Optional[datetime] = None) -> QueryResult:
    moment = now or _utc_now()
    refresh_markup = {"inline_keyboard": [[{"text": "🔄 Làm mới", "callback_data": "cmd:pipeline"}]]}
    try:
        redis = factory.create_redis_client().redis
        metrics = read_pipeline_metrics(redis, moment)
    except DEPENDENCY_ERRORS as exc:
        return QueryResult(f"Không đọc được metrics pipeline từ Redis: {exc}", reply_markup=refresh_markup)

    status = metrics.get("status", "unavailable")
    if status == "unavailable":
        return QueryResult(
            "📡 Pipeline Spark: chưa có dữ liệu metrics (unavailable).",
            reply_markup=refresh_markup,
        )

    status_label = "ổn định (ok)" if status == "ok" else f"dữ liệu cũ (stale, {_fmt_number(metrics.get('age_s'), 1)}s)"
    lines = [
        f"📡 Pipeline Spark: {status_label}",
        f"• Cập nhật lần cuối: {_fmt_local_time(metrics.get('updated_at'))}",
        f"• Tốc độ vào (1m): {_fmt_value(metrics.get('ingest_rate_1m'), 'msg/s', 1)}",
        f"• Năng lực xử lý (1m): {_fmt_value(metrics.get('processing_rate_1m'), 'msg/s', 1)}",
        f"• Độ trễ p50 / p95: {_fmt_value(metrics.get('p50_latency_ms'), 'ms', 0)} / {_fmt_value(metrics.get('p95_latency_ms'), 'ms', 0)}",
        f"• Độ trễ ingest p95: {_fmt_value(metrics.get('p95_ingest_latency_ms'), 'ms', 0)}",
        f"• Mẫu độ trễ: {_fmt_number(metrics.get('latency_samples'), 0)} | Độ trễ offset (lag): {_fmt_number(metrics.get('spark_lag_events'), 0)}",
        f"• Tổng bản ghi: {_fmt_number(metrics.get('total_ingested'), 0)} (hợp lệ: {_fmt_number(metrics.get('total_valid'), 0)}, lỗi: {_fmt_number(metrics.get('total_invalid'), 0)})",
    ]
    queries = metrics.get("queries") or []
    if queries:
        lines.append(f"• Truy vấn đang chạy ({len(queries)}):")
        for q in queries[:6]:
            if not isinstance(q, Mapping):
                continue
            name = _text(q.get("name")) or "chưa rõ"
            lag = _fmt_number(q.get("offsets_behind"), 0)
            dur = _fmt_value(q.get("batch_duration_ms"), "ms", 0)
            lines.append(f"  - {name}: lag={lag}, batch={dur}")
    return QueryResult(_truncate("\n".join(lines)), reply_markup=refresh_markup)


def query_report(factory, gh: Optional[str] = None, now: Optional[datetime] = None) -> QueryResult:
    moment = now or _utc_now()
    if gh is not None and not _valid_gh(gh):
        return QueryResult("Mã nhà kính phải có dạng ghNN (ví dụ: /report gh01).")

    day = moment.astimezone(ZoneInfo(LOCAL_TZ)).date()
    refresh_cb = f"cmd:report:{gh}" if gh else "cmd:report"
    refresh_markup = {"inline_keyboard": [[{"text": "🔄 Làm mới", "callback_data": refresh_cb}]]}

    if gh is not None:
        gh_ids = [gh]
    else:
        try:
            redis = factory.create_redis_client().redis
            gh_ids = [gh_id for gh_id, _ in _list_greenhouses(redis)]
        except DEPENDENCY_ERRORS as exc:
            return QueryResult(f"Không đọc được danh sách nhà kính từ Redis: {exc}", reply_markup=refresh_markup)
        if not gh_ids:
            return QueryResult("Chưa có nhà kính nào để lập báo cáo ngày.", reply_markup=refresh_markup)

    repo = factory.create_daily_stats_repository()
    lines: List[str] = [f"📑 Báo cáo ngày {day.isoformat()} ({LOCAL_TZ}):"]
    any_partial = False
    missing_sensors: List[str] = []
    errors: List[str] = []

    for gh_id in gh_ids:
        lines.append(f"\n🏠 {gh_id}:")
        gh_has_data = False
        latest_computed: Optional[str] = None
        for sensor, definition in SENSORS.items():
            try:
                stats = repo.query(gh_id, sensor, day, day, None)
            except DEPENDENCY_ERRORS as exc:
                errors.append(f"{gh_id}/{sensor}: {exc}")
                continue
            except ValueError as exc:
                errors.append(f"{gh_id}/{sensor}: {exc}")
                continue
            if not stats:
                missing_sensors.append(f"{gh_id}/{sensor}")
                continue
            gh_has_data = True
            unit = definition["unit"]
            lines.append(f"• {definition['label']}:")
            for row in stats:
                zone = row.get("zone_id")
                target = "toàn nhà kính" if (definition["scope"] == "greenhouse" or zone is None) else _text(zone)
                is_partial = bool(row.get("is_partial"))
                if is_partial:
                    any_partial = True
                computed_at = row.get("computed_at")
                if computed_at and (latest_computed is None or _text(computed_at) > latest_computed):
                    latest_computed = _text(computed_at)

                avg_text = _fmt_value(row.get("avg"), unit)
                min_text = _fmt_number(row.get("min"))
                max_text = _fmt_number(row.get("max"))
                range_text = "thiếu" if (min_text == "thiếu" and max_text == "thiếu") else f"{min_text}–{max_text}"
                count = row.get("count")
                expected = row.get("expected_count")
                comp_text = _fmt_percent_ratio(row.get("completeness"))
                count_text = "thiếu" if count is None else (
                    f"{count}/{expected}" if expected else str(count)
                )
                tags: List[str] = []
                if is_partial:
                    tags.append("số tạm")
                if count in (None, 0) or row.get("avg") is None:
                    tags.append("thiếu")
                tag_text = f" [{', '.join(tags)}]" if tags else ""
                lines.append(
                    f"  - {target}: TB {avg_text} | {range_text} | Mẫu {count_text} ({comp_text}){tag_text}"
                )
        if not gh_has_data and not errors:
            lines.append("  • Thiếu dữ liệu thống kê cho ngày này.")
        elif latest_computed:
            lines.append(f"  (Tính lúc: {_fmt_local_time(latest_computed)})")

    if missing_sensors:
        lines.append("\nCảm biến thiếu dữ liệu ngày này: " + ", ".join(missing_sensors[:12]) + (
            f" (+{len(missing_sensors) - 12})" if len(missing_sensors) > 12 else ""
        ))
    if any_partial:
        lines.append("ℹ️ Có chỉ số là SỐ TẠM (ngày chưa kết thúc hoặc batch chưa chốt).")
    if errors:
        lines.append("\nKhông đọc được một số thống kê (Cassandra): " + "; ".join(errors[:3]) + (
            f" (+{len(errors) - 3})" if len(errors) > 3 else ""
        ))

    return QueryResult(_truncate("\n".join(lines)), reply_markup=refresh_markup)


def format_command_result(
    command: Optional[Mapping[str, Any]],
    command_id: str,
    fallback_gh: Optional[str] = None,
    fallback_zone: Optional[str] = None,
    fallback_action: Optional[str] = None,
    fallback_duration_s: Optional[int] = None,
) -> str:
    """Định dạng trạng thái lệnh bơm rõ ràng theo 5 trạng thái chuẩn."""
    gh = _text((command or {}).get("greenhouse_id")) or (fallback_gh or "?")
    zone = _text((command or {}).get("zone_id")) or (fallback_zone or "?")
    action = _text((command or {}).get("action")) or (fallback_action or "?")
    duration = (command or {}).get("duration_s", fallback_duration_s)
    status = _text((command or {}).get("status")) or "pending"
    reason = _text((command or {}).get("reason")) or ""

    action_label = "BẬT" if action == "on" else ("TẮT" if action == "off" else action)
    duration_text = f" ({duration} giây)" if action == "on" and duration else ""
    heading = COMMAND_STATUS_LABELS_VI.get(status, f"Trạng thái: {status}")
    lines = [
        heading,
        f"• Zone: {gh}/{zone}",
        f"• Thao tác: {action_label}{duration_text}",
        f"• Mã lệnh: {command_id}",
    ]
    if reason:
        lines.append(f"• Lý do: {REASON_LABELS_VI.get(reason, reason)}")
    return "\n".join(lines)
