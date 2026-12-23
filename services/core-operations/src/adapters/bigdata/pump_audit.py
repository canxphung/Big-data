"""Kho nhật ký điều khiển bơm và lần chạy thực tế trên Redis (tách khỏi `cmd:*` hết hạn sau 24 giờ).

Thiết kế:
- `audit:cmd:{audit_id}`: hash ghi từng yêu cầu điều khiển (kể cả từ chối do xung đột quyền,
  lỗi Kafka, quá hạn, thất bại hoặc tự tưới cục bộ `local`).
- `audit:cmd:idx` (toàn hệ thống), `audit:cmd:idx:gh:{gh}`, `audit:cmd:idx:zone:{gh}:{zone}`:
  sorted set theo `requested_at_ms`, không quét toàn bộ keyspace khi truy vấn.
- `audit:run:{run_id}` + `audit:run:idx`: lần bơm thực tế từ chuyển trạng thái `off → on → off`
  dựa trên `event_time` của thiết bị (không suy ra thời lượng từ lệnh, không bịa mốc bắt đầu khi
  chỉ có trạng thái giữ lại hoặc đổi `boot_id`).
- `audit:pump:cursor:{gh}:{zone}`: trạng thái cuối đã xử lý để chống trùng, bỏ qua bản cũ và
  xử lý đổi `boot_id`.
- Lưu trữ có giới hạn: mặc định `AUDIT_RETENTION_DAYS=90`, `AUDIT_MAX_ENTRIES=50000`.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from config.sensor_catalog import SENSOR_CATALOG

logger = logging.getLogger(__name__)

AUDIT_CMD_PREFIX = "audit:cmd:"
AUDIT_CMD_IDX = "audit:cmd:idx"
AUDIT_RUN_PREFIX = "audit:run:"
AUDIT_RUN_IDX = "audit:run:idx"
AUDIT_CURSOR_PREFIX = "audit:pump:cursor:"

VALID_SOURCES = ("web", "telegram", "schedule", "auto", "system", "local", "unknown")
VALID_ACTIONS = ("on", "off")
VALID_STATUSES = ("pending", "applied", "rejected", "expired", "failed")
TERMINAL_STATUSES = ("applied", "rejected", "expired", "failed")

DEFAULT_RETENTION_DAYS = 90
DEFAULT_MAX_ENTRIES = 50000
DEFAULT_PRUNE_EVERY = 200
MAX_QUERY_DAYS = 90
MAX_PAGE_LIMIT = 200
DEFAULT_EXPORT_MAX_ROWS = 50000
LOCAL_TZ = SENSOR_CATALOG["topology"]["timezone"]

SOURCE_LABELS_VI: Dict[str, str] = {
    "web": "Web",
    "telegram": "Telegram",
    "schedule": "Lịch tưới",
    "auto": "Tự động",
    "system": "Hệ thống",
    "local": "Tự tưới cục bộ",
    "unknown": "Không xác định",
}
ACTION_LABELS_VI: Dict[str, str] = {"on": "Bật", "off": "Tắt"}
STATUS_LABELS_VI: Dict[str, str] = {
    "pending": "Đang chờ",
    "applied": "Đã thực hiện",
    "rejected": "Bị từ chối",
    "expired": "Hết hạn",
    "failed": "Thất bại",
}
RUN_STATUS_LABELS_VI: Dict[str, str] = {
    "running": "Đang chạy",
    "running_uncertain": "Đang chạy (chưa rõ mốc bắt đầu)",
    "completed": "Đã hoàn thành",
    "unknown_duration": "Chưa xác định thời lượng",
}
REASON_LABELS_VI: Dict[str, str] = {
    "control_held": "Đang bị actor ưu tiên cao hơn giữ quyền điều khiển",
    "idempotency_conflict": "Khóa Idempotency-Key đã dùng cho lệnh khác",
    "kafka_error": "Không gửi được lệnh vào Kafka",
    "local_controller": "Zone do bộ điều khiển cục bộ từ chối",
    "scope_mismatch": "Sai phạm vi nhà kính/zone",
    "missing_field": "Thiếu trường dữ liệu lệnh",
    "invalid_action": "Thao tác không hợp lệ",
    "invalid_timestamp": "Mốc thời gian không hợp lệ",
    "invalid_duration": "Thời lượng không hợp lệ",
    "actuator_fault": "Lỗi thiết bị bơm",
    "no_result": "Quá hạn không nhận được phản hồi thiết bị",
    "early_stop": "Bị tắt sớm bởi lệnh khác",
    "timeout": "Tự tắt khi hết thời lượng yêu cầu",
    "local_auto_off": "Thiết bị tự tắt khi đủ ẩm",
    "boot_changed": "Thiết bị khởi động lại (đổi boot_id)",
    "missing_start": "Thiếu mốc bắt đầu xác thực (chỉ có trạng thái giữ lại)",
}

# KEYS: 1=audit_cmd, 2=idx_all, 3=idx_gh, 4=idx_zone
# ARGV: 1=audit_id, 2=score_ms, 3=preserve_if_terminal ("1"/"0"), rồi các cặp field/value.
# Nếu phản hồi thiết bị đến trước khi send() ghi pending, chỉ bổ sung metadata mà không hạ status về pending.
RECORD_CMD_LUA = """
local exists = redis.call('EXISTS', KEYS[1])
if exists == 1 then
  local cur = redis.call('HGET', KEYS[1], 'status') or ''
  local is_term = (cur == 'applied' or cur == 'rejected' or cur == 'expired' or cur == 'failed')
  local had_meta = redis.call('HGET', KEYS[1], 'meta_recorded') or ''
  if had_meta == '1' then
    return 0
  end
  local new_status = ''
  local new_reason = ''
  local new_reason_detail = ''
  local new_updated = ''
  for i = 4, #ARGV, 2 do
    local k = ARGV[i]
    local v = ARGV[i + 1]
    if k == 'status' then new_status = v
    elseif k == 'reason' then new_reason = v
    elseif k == 'reason_detail' then new_reason_detail = v
    elseif k == 'updated_at' then new_updated = v
    else
      redis.call('HSET', KEYS[1], k, v)
    end
  end
  if not (ARGV[3] == '1' and is_term) then
    if new_status ~= '' then redis.call('HSET', KEYS[1], 'status', new_status) end
    if new_reason ~= '' then redis.call('HSET', KEYS[1], 'reason', new_reason) end
    if new_reason_detail ~= '' then redis.call('HSET', KEYS[1], 'reason_detail', new_reason_detail) end
    if new_updated ~= '' then redis.call('HSET', KEYS[1], 'updated_at', new_updated) end
  end
  redis.call('HSET', KEYS[1], 'meta_recorded', '1')
else
  redis.call('HSET', KEYS[1], unpack(ARGV, 4))
  redis.call('HSET', KEYS[1], 'meta_recorded', '1')
end
redis.call('ZADD', KEYS[2], tonumber(ARGV[2]), ARGV[1])
local gh = redis.call('HGET', KEYS[1], 'greenhouse_id') or ''
local z = redis.call('HGET', KEYS[1], 'zone_id') or ''
if gh ~= '' then redis.call('ZADD', KEYS[3], tonumber(ARGV[2]), ARGV[1]) end
if gh ~= '' and z ~= '' then redis.call('ZADD', KEYS[4], tonumber(ARGV[2]), ARGV[1]) end
return 1
"""

# KEYS: 1=audit_cmd, 2=idx_all, 3=idx_gh, 4=idx_zone
# ARGV: 1=command_id, 2=status, 3=reason, 4=updated_at, 5=updated_at_ms, 6=result_event_time,
#       7=greenhouse_id, 8=zone_id, 9=only_if_pending ("1" cho sweep)
APPLY_RESULT_LUA = """
local exists = redis.call('EXISTS', KEYS[1])
if exists == 1 then
  local cur = redis.call('HGET', KEYS[1], 'status') or ''
  local cur_reason = redis.call('HGET', KEYS[1], 'reason') or ''
  if ARGV[9] == '1' then
    if cur ~= 'pending' then return 0 end
  else
    if cur ~= 'pending' and cur ~= '' and not (cur == 'failed' and cur_reason == 'no_result') then
      return 0
    end
  end
  redis.call('HSET', KEYS[1], 'status', ARGV[2], 'reason', ARGV[3], 'updated_at', ARGV[4])
  if ARGV[6] ~= '' then redis.call('HSET', KEYS[1], 'result_event_time', ARGV[6]) end
  return 1
end
if ARGV[9] == '1' then return -1 end
redis.call('HSET', KEYS[1],
  'audit_id', ARGV[1], 'command_id', ARGV[1],
  'greenhouse_id', ARGV[7], 'zone_id', ARGV[8],
  'source', 'unknown', 'user_id', '', 'actor', '',
  'action', '', 'requested_duration_s', '',
  'requested_at', ARGV[4], 'requested_at_ms', ARGV[5],
  'status', ARGV[2], 'reason', ARGV[3], 'reason_detail', '',
  'updated_at', ARGV[4], 'result_event_time', ARGV[6],
  'blocking_command_id', '', 'run_id', '', 'run_role', '', 'boot_id', '',
  'meta_recorded', '0')
redis.call('ZADD', KEYS[2], tonumber(ARGV[5]), ARGV[1])
if ARGV[7] ~= '' then redis.call('ZADD', KEYS[3], tonumber(ARGV[5]), ARGV[1]) end
if ARGV[7] ~= '' and ARGV[8] ~= '' then redis.call('ZADD', KEYS[4], tonumber(ARGV[5]), ARGV[1]) end
return 2
"""

# KEYS: 1=cursor, 2=cmd_idx_all, 3=cmd_idx_gh, 4=cmd_idx_zone, 5=run_idx
# ARGV: 1=gh, 2=zone, 3=state(on|off), 4=event_time_iso, 5=event_time_ms, 6=boot_id, 7=seq,
#       8=command_id (hoặc ""), 9=new_run_id, 10=local_audit_id, 11=updated_at_iso, 12=retain ("1"/"0")
RECORD_STATE_LUA = """
local gh = ARGV[1]
local zone = ARGV[2]
local new_state = ARGV[3]
local ev_iso = ARGV[4]
local ev_ms = tonumber(ARGV[5])
local boot_id = ARGV[6]
local seq = tonumber(ARGV[7])
local cmd_id = ARGV[8]
local new_run_id = ARGV[9]
local local_audit_id = ARGV[10]
local updated_at = ARGV[11]

local prev_state = redis.call('HGET', KEYS[1], 'state') or ''
local prev_ev = redis.call('HGET', KEYS[1], 'last_event_time') or ''
local prev_boot = redis.call('HGET', KEYS[1], 'boot_id') or ''
local prev_seq = tonumber(redis.call('HGET', KEYS[1], 'last_seq') or '-1')
local active_run_id = redis.call('HGET', KEYS[1], 'active_run_id') or ''

-- Bỏ qua bản tin cũ hoặc trùng.
if prev_ev ~= '' then
  if ev_iso < prev_ev then return {'stale'} end
  if ev_iso == prev_ev and boot_id == prev_boot and seq <= prev_seq then return {'dup'} end
end

local boot_changed = (prev_boot ~= '' and boot_id ~= prev_boot)

local function link_cmd(c_id, r_id, role)
  if c_id ~= '' then
    local ck = 'audit:cmd:' .. c_id
    if redis.call('EXISTS', ck) == 1 then
      redis.call('HSET', ck, 'run_id', r_id, 'run_role', role, 'boot_id', boot_id)
    end
  end
end

local function create_local_cmd(a_id, act, r_id, role, reason_code)
  local ck = 'audit:cmd:' .. a_id
  redis.call('HSET', ck,
    'audit_id', a_id, 'command_id', '',
    'greenhouse_id', gh, 'zone_id', zone,
    'source', 'local', 'user_id', '', 'actor', '',
    'action', act, 'requested_duration_s', '',
    'requested_at', ev_iso, 'requested_at_ms', tostring(ev_ms),
    'status', 'applied', 'reason', reason_code, 'reason_detail', '',
    'updated_at', updated_at, 'result_event_time', ev_iso,
    'blocking_command_id', '', 'run_id', r_id, 'run_role', role, 'boot_id', boot_id,
    'meta_recorded', '1')
  redis.call('ZADD', KEYS[2], ev_ms, a_id)
  redis.call('ZADD', KEYS[3], ev_ms, a_id)
  redis.call('ZADD', KEYS[4], ev_ms, a_id)
end

-- Nếu đổi boot_id khi đang có lần chạy mở: đánh dấu lần chạy cũ chưa xác định thời lượng.
if boot_changed and active_run_id ~= '' then
  local old_rk = 'audit:run:' .. active_run_id
  if redis.call('EXISTS', old_rk) == 1 then
    redis.call('HSET', old_rk, 'status', 'unknown_duration', 'stop_reason', 'boot_changed',
               'actual_duration_s', '', 'stop_observed_at', ev_iso, 'updated_at', updated_at)
  end
  active_run_id = ''
end

local outcome = 'state_recorded'
local result_run_id = active_run_id

if new_state == 'on' then
  if active_run_id ~= '' then
    -- Đang chạy mà nhận thêm ON: không tạo lần chạy mới.
    link_cmd(cmd_id, active_run_id, 'while_running')
    outcome = 'already_running'
  else
    local uncertain = (prev_state ~= 'off' or boot_changed)
    local rk = 'audit:run:' .. new_run_id
    local start_src = 'local'
    local start_uid = ''
    local req_dur = ''
    if cmd_id ~= '' then
      local ck = 'audit:cmd:' .. cmd_id
      if redis.call('EXISTS', ck) == 1 then
        start_src = redis.call('HGET', ck, 'source') or 'unknown'
        start_uid = redis.call('HGET', ck, 'user_id') or ''
        req_dur = redis.call('HGET', ck, 'requested_duration_s') or ''
      else
        start_src = 'unknown'
      end
    end
    local run_status = uncertain and 'running_uncertain' or 'running'
    local started_at = uncertain and '' or ev_iso
    local started_ms = uncertain and '' or tostring(ev_ms)
    redis.call('HSET', rk,
      'run_id', new_run_id, 'greenhouse_id', gh, 'zone_id', zone,
      'status', run_status, 'start_uncertain', uncertain and '1' or '0',
      'started_at', started_at, 'started_at_ms', started_ms, 'first_seen_at', ev_iso,
      'stopped_at', '', 'stopped_at_ms', '', 'stop_observed_at', '',
      'requested_duration_s', req_dur, 'actual_duration_s', '',
      'start_command_id', cmd_id, 'start_source', start_src, 'start_user_id', start_uid,
      'stop_command_id', '', 'stop_source', '', 'stop_user_id', '', 'stop_reason', '',
      'boot_id', boot_id, 'updated_at', updated_at)
    redis.call('ZADD', KEYS[5], ev_ms, new_run_id)
    if cmd_id ~= '' then
      link_cmd(cmd_id, new_run_id, 'start')
    elseif not uncertain then
      create_local_cmd(local_audit_id, 'on', new_run_id, 'start', '')
    end
    active_run_id = new_run_id
    result_run_id = new_run_id
    outcome = uncertain and 'run_started_uncertain' or 'run_started'
  end
else
  -- new_state == 'off'
  if active_run_id ~= '' then
    local rk = 'audit:run:' .. active_run_id
    local stop_src = 'local'
    local stop_uid = ''
    local start_cmd = ''
    local start_src = ''
    local start_uid = ''
    local start_uncertain = '1'
    local started_ms_str = ''
    if redis.call('EXISTS', rk) == 1 then
      start_cmd = redis.call('HGET', rk, 'start_command_id') or ''
      start_src = redis.call('HGET', rk, 'start_source') or ''
      start_uid = redis.call('HGET', rk, 'start_user_id') or ''
      start_uncertain = redis.call('HGET', rk, 'start_uncertain') or '1'
      started_ms_str = redis.call('HGET', rk, 'started_at_ms') or ''
    end
    local stop_reason = ''
    local cmd_role = 'stop'
    if cmd_id == '' then
      stop_src = 'local'
      stop_reason = 'local_auto_off'
    elseif start_cmd ~= '' and cmd_id == start_cmd then
      -- Tự tắt khi hết thời lượng yêu cầu: thiết bị dùng lại mã lệnh bật.
      stop_src = start_src ~= '' and start_src or 'unknown'
      stop_uid = start_uid
      stop_reason = 'timeout'
      cmd_role = 'start'
    else
      local ck = 'audit:cmd:' .. cmd_id
      if redis.call('EXISTS', ck) == 1 then
        stop_src = redis.call('HGET', ck, 'source') or 'unknown'
        stop_uid = redis.call('HGET', ck, 'user_id') or ''
      else
        stop_src = 'unknown'
      end
      stop_reason = 'early_stop'
      cmd_role = 'stop'
    end
    if redis.call('EXISTS', rk) == 1 then
      if start_uncertain == '1' or started_ms_str == '' then
        redis.call('HSET', rk, 'status', 'unknown_duration', 'stopped_at', ev_iso,
                   'stopped_at_ms', tostring(ev_ms), 'actual_duration_s', '',
                   'stop_command_id', cmd_id, 'stop_source', stop_src, 'stop_user_id', stop_uid,
                   'stop_reason', 'missing_start', 'updated_at', updated_at)
      else
        local dur_s = math.max(0, math.floor((ev_ms - tonumber(started_ms_str)) / 1000))
        redis.call('HSET', rk, 'status', 'completed', 'stopped_at', ev_iso,
                   'stopped_at_ms', tostring(ev_ms), 'actual_duration_s', tostring(dur_s),
                   'stop_command_id', cmd_id, 'stop_source', stop_src, 'stop_user_id', stop_uid,
                   'stop_reason', stop_reason, 'updated_at', updated_at)
      end
    end
    if cmd_id ~= '' then
      link_cmd(cmd_id, active_run_id, cmd_role)
    else
      create_local_cmd(local_audit_id, 'off', active_run_id, 'stop', 'local_auto_off')
    end
    result_run_id = active_run_id
    active_run_id = ''
    outcome = 'run_stopped'
  else
    result_run_id = ''
    outcome = 'off_idle'
  end
end

redis.call('HSET', KEYS[1],
  'state', new_state,
  'last_event_time', ev_iso,
  'boot_id', boot_id,
  'last_seq', tostring(seq),
  'active_run_id', active_run_id)
return {outcome, result_run_id}
"""


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return "" if value is None else str(value)


def _decode_hash(raw: Any) -> Dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    return {_text(k): _text(v) for k, v in raw.items()}


def _iso_utc(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _epoch_ms(moment: datetime) -> int:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(round(moment.astimezone(timezone.utc).timestamp() * 1000))


def _parse_int(value: str) -> Optional[int]:
    if value == "" or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _normalize_source(source: Optional[str]) -> str:
    val = (source or "").strip().lower()
    return val if val in VALID_SOURCES else "unknown"


def _cmd_key(audit_id: str) -> str:
    return f"{AUDIT_CMD_PREFIX}{audit_id}"


def _run_key(run_id: str) -> str:
    return f"{AUDIT_RUN_PREFIX}{run_id}"


def _gh_idx_key(gh: str) -> str:
    return f"audit:cmd:idx:gh:{gh}"


def _zone_idx_key(gh: str, zone: str) -> str:
    return f"audit:cmd:idx:zone:{gh}:{zone}"


def _cursor_key(gh: str, zone: str) -> str:
    return f"{AUDIT_CURSOR_PREFIX}{gh}:{zone}"


def _encode_cursor(score_ms: int, audit_id: str) -> str:
    raw = json.dumps({"t": int(score_ms), "id": audit_id}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: Optional[str]) -> Optional[Tuple[int, str]]:
    if not cursor:
        return None
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("t"), int) or not isinstance(data.get("id"), str):
            raise ValueError("invalid")
        return data["t"], data["id"]
    except Exception as exc:  # noqa: BLE001
        raise ValueError("cursor không hợp lệ") from exc


def safe_csv_cell(value: Any) -> str:
    """Ngăn ô văn bản bị Excel hiểu thành công thức (CSV formula injection)."""
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    text = str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def format_local_time(iso_value: Optional[str], tz_name: str = LOCAL_TZ) -> str:
    if not iso_value:
        return ""
    try:
        dt = datetime.fromisoformat(iso_value.replace("Z", "+00:00"))
    except ValueError:
        return iso_value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ZoneInfo(tz_name)).strftime("%Y-%m-%d %H:%M:%S")


def format_duration_vi(seconds: Optional[int]) -> str:
    if seconds is None:
        return ""
    secs = max(0, int(seconds))
    hours, rem = divmod(secs, 3600)
    minutes, s = divmod(rem, 60)
    parts: List[str] = []
    if hours:
        parts.append(f"{hours} giờ")
    if minutes:
        parts.append(f"{minutes} phút")
    if s or not parts:
        parts.append(f"{s} giây")
    return " ".join(parts)


def _format_run(raw: Mapping[str, str]) -> Dict[str, Any]:
    return {
        "run_id": raw.get("run_id") or "",
        "greenhouse_id": raw.get("greenhouse_id") or "",
        "zone_id": raw.get("zone_id") or "",
        "status": raw.get("status") or "unknown_duration",
        "start_uncertain": raw.get("start_uncertain") == "1",
        "started_at": raw.get("started_at") or None,
        "first_seen_at": raw.get("first_seen_at") or None,
        "stopped_at": raw.get("stopped_at") or None,
        "stop_observed_at": raw.get("stop_observed_at") or None,
        "requested_duration_s": _parse_int(raw.get("requested_duration_s", "")),
        "actual_duration_s": _parse_int(raw.get("actual_duration_s", "")),
        "start_command_id": raw.get("start_command_id") or None,
        "start_source": raw.get("start_source") or None,
        "start_user_id": raw.get("start_user_id") or None,
        "stop_command_id": raw.get("stop_command_id") or None,
        "stop_source": raw.get("stop_source") or None,
        "stop_user_id": raw.get("stop_user_id") or None,
        "stop_reason": raw.get("stop_reason") or None,
        "boot_id": raw.get("boot_id") or None,
    }


def _format_entry(raw: Mapping[str, str], run: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {
        "audit_id": raw.get("audit_id") or "",
        "command_id": raw.get("command_id") or None,
        "greenhouse_id": raw.get("greenhouse_id") or "",
        "zone_id": raw.get("zone_id") or "",
        "source": raw.get("source") or "unknown",
        "user_id": raw.get("user_id") or None,
        "actor": raw.get("actor") or None,
        "action": raw.get("action") or "",
        "requested_duration_s": _parse_int(raw.get("requested_duration_s", "")),
        "requested_at": raw.get("requested_at") or None,
        "status": raw.get("status") or "pending",
        "reason": raw.get("reason") or None,
        "reason_detail": raw.get("reason_detail") or None,
        "updated_at": raw.get("updated_at") or None,
        "result_event_time": raw.get("result_event_time") or None,
        "blocking_command_id": raw.get("blocking_command_id") or None,
        "run_id": raw.get("run_id") or None,
        "run_role": raw.get("run_role") or None,
        "boot_id": raw.get("boot_id") or None,
        "run": run,
    }


class PumpAuditStore:
    """Kho nhật ký điều khiển bơm và lần chạy thực tế trên Redis."""

    def __init__(
        self,
        redis,
        *,
        retention_days: Optional[int] = None,
        max_entries: Optional[int] = None,
        prune_every: int = DEFAULT_PRUNE_EVERY,
        register_scripts: bool = True,
    ):
        self.redis = redis
        self.retention_days = int(
            retention_days if retention_days is not None else os.getenv("AUDIT_RETENTION_DAYS", str(DEFAULT_RETENTION_DAYS))
        )
        self.max_entries = int(
            max_entries if max_entries is not None else os.getenv("AUDIT_MAX_ENTRIES", str(DEFAULT_MAX_ENTRIES))
        )
        self.prune_every = max(1, int(prune_every))
        self._lock = threading.Lock()
        self._write_count = 0
        self.error_count = 0
        self._record_cmd_script = redis.register_script(RECORD_CMD_LUA) if register_scripts else None
        self._apply_result_script = redis.register_script(APPLY_RESULT_LUA) if register_scripts else None
        self._record_state_script = redis.register_script(RECORD_STATE_LUA) if register_scripts else None

    def _note_error(self, op: str, exc: Exception) -> None:
        with self._lock:
            self.error_count += 1
            count = self.error_count
        logger.error("Audit log %s failed (errors=%d): %s", op, count, type(exc).__name__)

    def _maybe_prune(self, now: datetime) -> None:
        with self._lock:
            self._write_count += 1
            should_prune = self._write_count % self.prune_every == 0
        if should_prune:
            try:
                self.prune(now)
            except Exception as exc:  # noqa: BLE001
                self._note_error("prune", exc)

    def _ensure_write_scripts(self) -> None:
        if self._record_cmd_script is None:
            self._record_cmd_script = self.redis.register_script(RECORD_CMD_LUA)
        if self._apply_result_script is None:
            self._apply_result_script = self.redis.register_script(APPLY_RESULT_LUA)
        if self._record_state_script is None:
            self._record_state_script = self.redis.register_script(RECORD_STATE_LUA)

    def record_command(
        self,
        *,
        audit_id: str,
        command_id: Optional[str],
        greenhouse_id: str,
        zone_id: str,
        source: Optional[str],
        user_id: Optional[str],
        actor: Optional[str],
        action: str,
        requested_duration_s: Optional[int],
        requested_at: datetime,
        status: str = "pending",
        reason: Optional[str] = None,
        reason_detail: Optional[str] = None,
        blocking_command_id: Optional[str] = None,
        preserve_if_terminal: bool = True,
    ) -> bool:
        """Ghi một yêu cầu điều khiển. Trả False (và tăng error_count) nếu Redis lỗi."""
        try:
            self._ensure_write_scripts()
            req_iso = _iso_utc(requested_at)
            req_ms = _epoch_ms(requested_at)
            norm_source = _normalize_source(source)
            fields = {
                "audit_id": audit_id,
                "command_id": command_id or "",
                "greenhouse_id": greenhouse_id,
                "zone_id": zone_id,
                "source": norm_source,
                "user_id": (user_id or "").strip(),
                "actor": actor or "",
                "action": action,
                "requested_duration_s": "" if requested_duration_s is None else str(requested_duration_s),
                "requested_at": req_iso,
                "requested_at_ms": str(req_ms),
                "status": status if status in VALID_STATUSES else "pending",
                "reason": reason or "",
                "reason_detail": (reason_detail or "")[:300],
                "updated_at": req_iso,
                "result_event_time": "",
                "blocking_command_id": blocking_command_id or "",
                "run_id": "",
                "run_role": "",
                "boot_id": "",
            }
            args: List[str] = [audit_id, str(req_ms), "1" if preserve_if_terminal else "0"]
            for k, v in fields.items():
                args.extend((k, v))
            self._record_cmd_script(
                keys=[_cmd_key(audit_id), AUDIT_CMD_IDX, _gh_idx_key(greenhouse_id), _zone_idx_key(greenhouse_id, zone_id)],
                args=args,
            )
            self._maybe_prune(requested_at)
            return True
        except Exception as exc:  # noqa: BLE001 - không chặn đường gửi lệnh tắt bơm
            self._note_error("record_command", exc)
            return False

    def mark_command_failed(
        self,
        command_id: str,
        reason: str,
        reason_detail: str,
        updated_at: datetime,
        *,
        greenhouse_id: str = "",
        zone_id: str = "",
    ) -> bool:
        """Đánh dấu lệnh lỗi (ví dụ Kafka không nhận lệnh) sau khi đã ghi pending."""
        try:
            self._ensure_write_scripts()
            upd_iso = _iso_utc(updated_at)
            upd_ms = _epoch_ms(updated_at)
            self._apply_result_script(
                keys=[_cmd_key(command_id), AUDIT_CMD_IDX, _gh_idx_key(greenhouse_id), _zone_idx_key(greenhouse_id, zone_id)],
                args=[command_id, "failed", reason, upd_iso, str(upd_ms), "", greenhouse_id, zone_id, "0"],
            )
            if reason_detail:
                self.redis.hset(_cmd_key(command_id), "reason_detail", reason_detail[:300])
            return True
        except Exception as exc:  # noqa: BLE001
            self._note_error("mark_command_failed", exc)
            return False

    def record_result(
        self,
        command_id: str,
        status: str,
        reason: Optional[str],
        updated_at: datetime,
        *,
        result_event_time: Optional[datetime] = None,
        greenhouse_id: str = "",
        zone_id: str = "",
        only_if_pending: bool = False,
    ) -> bool:
        """Cập nhật kết quả thiết bị hoặc quá hạn `no_result` từ `ActuatorFeedback`."""
        try:
            self._ensure_write_scripts()
            upd_iso = _iso_utc(updated_at)
            upd_ms = _epoch_ms(updated_at)
            res_iso = _iso_utc(result_event_time) if result_event_time is not None else ""
            self._apply_result_script(
                keys=[_cmd_key(command_id), AUDIT_CMD_IDX, _gh_idx_key(greenhouse_id), _zone_idx_key(greenhouse_id, zone_id)],
                args=[
                    command_id,
                    status,
                    reason or "",
                    upd_iso,
                    str(upd_ms),
                    res_iso,
                    greenhouse_id,
                    zone_id,
                    "1" if only_if_pending else "0",
                ],
            )
            return True
        except Exception as exc:  # noqa: BLE001
            self._note_error("record_result", exc)
            return False

    def record_pump_state(
        self,
        greenhouse_id: str,
        zone_id: str,
        state: str,
        event_time: datetime,
        boot_id: str,
        seq: int,
        command_id: Optional[str],
        updated_at: datetime,
        *,
        mqtt_retain: Optional[bool] = None,
    ) -> str:
        """Ghi chuyển trạng thái bơm `off → on → off` để tính lần chạy thực tế."""
        try:
            self._ensure_write_scripts()
            ev_iso = _iso_utc(event_time)
            ev_ms = _epoch_ms(event_time)
            upd_iso = _iso_utc(updated_at)
            new_run_id = uuid.uuid4().hex
            local_audit_id = f"local-{uuid.uuid4().hex}"
            reply = self._record_state_script(
                keys=[
                    _cursor_key(greenhouse_id, zone_id),
                    AUDIT_CMD_IDX,
                    _gh_idx_key(greenhouse_id),
                    _zone_idx_key(greenhouse_id, zone_id),
                    AUDIT_RUN_IDX,
                ],
                args=[
                    greenhouse_id,
                    zone_id,
                    state,
                    ev_iso,
                    str(ev_ms),
                    boot_id,
                    str(int(seq)),
                    command_id or "",
                    new_run_id,
                    local_audit_id,
                    upd_iso,
                    "1" if mqtt_retain else "0",
                ],
            )
            self._maybe_prune(updated_at)
            if isinstance(reply, (list, tuple)) and reply:
                return _text(reply[0])
            return _text(reply)
        except Exception as exc:  # noqa: BLE001
            self._note_error("record_pump_state", exc)
            return "audit_error"

    def prune(self, now: Optional[datetime] = None) -> int:
        """Dọn bản ghi quá `retention_days` hoặc vượt `max_entries` (giới hạn dung lượng Redis)."""
        moment = now or datetime.now(timezone.utc)
        cutoff_ms = _epoch_ms(moment - timedelta(days=self.retention_days))
        removed = 0

        expired_ids = [_text(x) for x in (self.redis.zrangebyscore(AUDIT_CMD_IDX, "-inf", cutoff_ms) or ())]
        total_cmds = int(self.redis.zcard(AUDIT_CMD_IDX) or 0)
        overflow = max(0, total_cmds - len(expired_ids) - self.max_entries)
        overflow_ids = [_text(x) for x in (self.redis.zrange(AUDIT_CMD_IDX, 0, overflow - 1) or ())] if overflow > 0 else []
        to_delete = list(dict.fromkeys(expired_ids + overflow_ids))
        for audit_id in to_delete:
            raw = _decode_hash(self.redis.hgetall(_cmd_key(audit_id)))
            gh = raw.get("greenhouse_id") or ""
            zone = raw.get("zone_id") or ""
            self.redis.zrem(AUDIT_CMD_IDX, audit_id)
            if gh:
                self.redis.zrem(_gh_idx_key(gh), audit_id)
            if gh and zone:
                self.redis.zrem(_zone_idx_key(gh, zone), audit_id)
            self.redis.delete(_cmd_key(audit_id))
            removed += 1

        expired_runs = [_text(x) for x in (self.redis.zrangebyscore(AUDIT_RUN_IDX, "-inf", cutoff_ms) or ())]
        total_runs = int(self.redis.zcard(AUDIT_RUN_IDX) or 0)
        run_overflow = max(0, total_runs - len(expired_runs) - self.max_entries)
        overflow_runs = [_text(x) for x in (self.redis.zrange(AUDIT_RUN_IDX, 0, run_overflow - 1) or ())] if run_overflow > 0 else []
        for run_id in dict.fromkeys(expired_runs + overflow_runs):
            raw = _decode_hash(self.redis.hgetall(_run_key(run_id)))
            gh = raw.get("greenhouse_id") or ""
            zone = raw.get("zone_id") or ""
            if gh and zone:
                active = _text(self.redis.hget(_cursor_key(gh, zone), "active_run_id"))
                if active == run_id:
                    continue
            self.redis.zrem(AUDIT_RUN_IDX, run_id)
            self.redis.delete(_run_key(run_id))
            removed += 1
        return removed

    def query(
        self,
        *,
        start: datetime,
        end: datetime,
        gh: Optional[str] = None,
        zone: Optional[str] = None,
        user_id: Optional[str] = None,
        source: Optional[str] = None,
        action: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        cursor: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("from và to phải có timezone")
        if end <= start:
            raise ValueError("to phải sau from")
        if (end - start) > timedelta(days=MAX_QUERY_DAYS):
            raise ValueError(f"khoảng thời gian tối đa {MAX_QUERY_DAYS} ngày")
        if not 1 <= limit <= MAX_PAGE_LIMIT:
            raise ValueError(f"limit phải trong [1, {MAX_PAGE_LIMIT}]")
        if source is not None and source not in VALID_SOURCES:
            raise ValueError(f"source phải là một trong {', '.join(VALID_SOURCES)}")
        if action is not None and action not in VALID_ACTIONS:
            raise ValueError(f"action phải là một trong {', '.join(VALID_ACTIONS)}")
        if status is not None and status not in VALID_STATUSES:
            raise ValueError(f"status phải là một trong {', '.join(VALID_STATUSES)}")

        cursor_tuple = _decode_cursor(cursor)
        min_ms = _epoch_ms(start)
        max_ms = _epoch_ms(end) - 1  # khoảng nửa mở [from, to)
        if max_ms < min_ms:
            return [], None

        if gh and zone:
            index_key = _zone_idx_key(gh, zone)
        elif gh:
            index_key = _gh_idx_key(gh)
        else:
            index_key = AUDIT_CMD_IDX

        upper = cursor_tuple[0] if cursor_tuple is not None else max_ms
        if upper < min_ms:
            return [], None

        matched: List[Tuple[int, str, Dict[str, str]]] = []
        offset = 0
        chunk_size = max(100, min(500, limit * 4))
        has_more = False

        while len(matched) <= limit:
            pairs = self.redis.zrevrangebyscore(
                index_key,
                upper,
                min_ms,
                start=offset,
                num=chunk_size,
                withscores=True,
            ) or []
            if not pairs:
                break
            offset += len(pairs)

            filtered_candidates: List[Tuple[int, str]] = []
            for raw_member, raw_score in pairs:
                audit_id = _text(raw_member)
                score_ms = int(raw_score)
                if cursor_tuple is not None and (score_ms, audit_id) >= cursor_tuple:
                    continue
                filtered_candidates.append((score_ms, audit_id))

            if filtered_candidates:
                pipe = self.redis.pipeline(transaction=False)
                for _score_ms, audit_id in filtered_candidates:
                    pipe.hgetall(_cmd_key(audit_id))
                hashes = pipe.execute() or []
                for (score_ms, audit_id), raw_hash in zip(filtered_candidates, hashes):
                    row = _decode_hash(raw_hash)
                    if not row:
                        continue
                    if gh and row.get("greenhouse_id") != gh:
                        continue
                    if zone and row.get("zone_id") != zone:
                        continue
                    if user_id and row.get("user_id") != user_id:
                        continue
                    if source and row.get("source") != source:
                        continue
                    if action and row.get("action") != action:
                        continue
                    if status and row.get("status") != status:
                        continue
                    matched.append((score_ms, audit_id, row))
                    if len(matched) > limit:
                        has_more = True
                        break
            if len(pairs) < chunk_size or has_more:
                break

        page_rows = matched[:limit]
        next_cursor = None
        if has_more and page_rows:
            last_score, last_id, _ = page_rows[-1]
            next_cursor = _encode_cursor(last_score, last_id)

        run_ids = list({row.get("run_id") for _, _, row in page_rows if row.get("run_id")})
        runs_by_id: Dict[str, Dict[str, Any]] = {}
        if run_ids:
            pipe = self.redis.pipeline(transaction=False)
            for run_id in run_ids:
                pipe.hgetall(_run_key(run_id))
            run_hashes = pipe.execute() or []
            for run_id, raw_run in zip(run_ids, run_hashes):
                decoded = _decode_hash(raw_run)
                if decoded:
                    runs_by_id[run_id] = _format_run(decoded)

        items = [_format_entry(row, runs_by_id.get(row.get("run_id") or "")) for _, _, row in page_rows]
        return items, next_cursor

    def recent_runs(
        self,
        *,
        since: datetime,
        until: datetime,
        gh: Optional[str] = None,
        zone: Optional[str] = None,
        limit: int = 50,
        max_scan: int = 5000,
        batch_size: int = 200,
    ) -> Tuple[List[Dict[str, Any]], bool]:
        """Lần bơm bắt đầu trong [since, until], mới nhất trước, lọc theo nhà kính/zone.

        Chỉ có chỉ mục toàn hệ thống `audit:run:idx` (điểm = mốc bắt đầu), nên quét từng lô từ mới tới cũ và
        dừng khi đủ `limit`. Trả `(runs, truncated)`; `truncated` nghĩa là đã quét `max_scan` lần chạy mà chưa đủ
        `limit`, có thể còn lần chạy cũ hơn chưa đọc.
        """
        if limit <= 0:
            return [], False
        max_ms, min_ms = _epoch_ms(until), _epoch_ms(since)
        found: List[Dict[str, Any]] = []
        scanned = 0
        while len(found) < limit:
            num = min(batch_size, max_scan - scanned)
            if num <= 0:
                more = self.redis.zrevrangebyscore(AUDIT_RUN_IDX, max_ms, min_ms, start=scanned, num=1)
                return found, bool(more)
            members = self.redis.zrevrangebyscore(AUDIT_RUN_IDX, max_ms, min_ms, start=scanned, num=num) or []
            if not members:
                break
            scanned += len(members)
            run_ids = [_text(member) for member in members]
            pipe = self.redis.pipeline(transaction=False)
            for run_id in run_ids:
                pipe.hgetall(_run_key(run_id))
            for run_id, raw in zip(run_ids, pipe.execute() or []):
                decoded = _decode_hash(raw)
                if not decoded:
                    continue  # chỉ mục còn, hash đã bị dọn
                if gh and decoded.get("greenhouse_id") != gh:
                    continue
                if zone and decoded.get("zone_id") != zone:
                    continue
                run = _format_run(decoded)
                run["run_id"] = run["run_id"] or run_id
                found.append(run)
                if len(found) >= limit:
                    break
            if len(members) < num:
                break
        return found, False

    def export_csv(
        self,
        *,
        start: datetime,
        end: datetime,
        gh: Optional[str] = None,
        zone: Optional[str] = None,
        user_id: Optional[str] = None,
        source: Optional[str] = None,
        action: Optional[str] = None,
        status: Optional[str] = None,
        max_rows: int = DEFAULT_EXPORT_MAX_ROWS,
        tz_name: str = LOCAL_TZ,
    ) -> str:
        """Xuất toàn bộ kết quả đã lọc ra CSV (UTF-8 BOM, escape công thức Excel, không lộ bí mật)."""
        buf = io.StringIO()
        buf.write("\ufeff")
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow([
            f"Giờ nhà kính ({tz_name})",
            "Thời điểm nhận (UTC)",
            "Mã bản ghi",
            "Mã lệnh",
            "Nhà kính",
            "Zone",
            "Tài khoản",
            "Nguồn",
            "Actor",
            "Hành động",
            "Thời lượng yêu cầu (giây)",
            "Trạng thái",
            "Mã lý do",
            "Chi tiết lý do",
            "Mã lệnh đang giữ quyền",
            "Mã lần chạy",
            "Trạng thái lần chạy",
            f"Bắt đầu bơm ({tz_name})",
            f"Dừng bơm ({tz_name})",
            "Thời lượng thực tế (giây)",
            "Thời lượng thực tế",
            "Nguồn bật",
            "Người bật",
            "Nguồn tắt",
            "Người tắt",
            "Lý do dừng",
        ])

        cursor = None
        written = 0
        while written < max_rows:
            batch_limit = min(MAX_PAGE_LIMIT, max_rows - written)
            items, cursor = self.query(
                start=start,
                end=end,
                gh=gh,
                zone=zone,
                user_id=user_id,
                source=source,
                action=action,
                status=status,
                limit=batch_limit,
                cursor=cursor,
            )
            for item in items:
                run = item.get("run") or {}
                reason_code = item.get("reason") or ""
                stop_reason = run.get("stop_reason") or ""
                writer.writerow([
                    safe_csv_cell(format_local_time(item.get("requested_at"), tz_name)),
                    safe_csv_cell(item.get("requested_at") or ""),
                    safe_csv_cell(item.get("audit_id") or ""),
                    safe_csv_cell(item.get("command_id") or ""),
                    safe_csv_cell(item.get("greenhouse_id") or ""),
                    safe_csv_cell(item.get("zone_id") or ""),
                    safe_csv_cell(item.get("user_id") or ""),
                    safe_csv_cell(SOURCE_LABELS_VI.get(item.get("source") or "", item.get("source") or "")),
                    safe_csv_cell(item.get("actor") or ""),
                    safe_csv_cell(ACTION_LABELS_VI.get(item.get("action") or "", item.get("action") or "")),
                    safe_csv_cell(item.get("requested_duration_s")),
                    safe_csv_cell(STATUS_LABELS_VI.get(item.get("status") or "", item.get("status") or "")),
                    safe_csv_cell(reason_code),
                    safe_csv_cell(item.get("reason_detail") or REASON_LABELS_VI.get(reason_code, "")),
                    safe_csv_cell(item.get("blocking_command_id") or ""),
                    safe_csv_cell(item.get("run_id") or ""),
                    safe_csv_cell(RUN_STATUS_LABELS_VI.get(run.get("status") or "", run.get("status") or "")),
                    safe_csv_cell(format_local_time(run.get("started_at"), tz_name)),
                    safe_csv_cell(format_local_time(run.get("stopped_at"), tz_name)),
                    safe_csv_cell(run.get("actual_duration_s")),
                    safe_csv_cell(format_duration_vi(run.get("actual_duration_s"))),
                    safe_csv_cell(SOURCE_LABELS_VI.get(run.get("start_source") or "", run.get("start_source") or "")),
                    safe_csv_cell(run.get("start_user_id") or ""),
                    safe_csv_cell(SOURCE_LABELS_VI.get(run.get("stop_source") or "", run.get("stop_source") or "")),
                    safe_csv_cell(run.get("stop_user_id") or ""),
                    safe_csv_cell(REASON_LABELS_VI.get(stop_reason, stop_reason)),
                ])
                written += 1
            if not cursor:
                break
        return buf.getvalue()
