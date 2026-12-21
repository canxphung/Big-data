"""Unit & acceptance tests cho Audit Log điều khiển bơm (AI 4)."""
import base64
import csv
import hashlib
import hmac
import io
import json
import pathlib
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / "services" / "core-operations"
sys.path.insert(0, str(CORE_PATH))

from src.adapters.bigdata.actuator_feedback import ActuatorFeedback  # noqa: E402
from src.adapters.bigdata.device_adapter import BigDataDeviceAdapter  # noqa: E402
from src.adapters.bigdata.pump_audit import PumpAuditStore, safe_csv_cell  # noqa: E402
from src.adapters.bigdata.pump_commands import PumpCommandConflict, PumpCommandService  # noqa: E402
from src.adapters.cloud.actuators.water_pump import WaterPumpController  # noqa: E402
from src.core.ports import DependencyUnavailable  # noqa: E402


def make_hs256_jwt(user_id: str, role: str, secret: str, token_type: str = "access", ttl_s: int = 3600) -> str:
    def b64(data: dict) -> str:
        raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    header = b64({"alg": "HS256", "typ": "JWT"})
    now = int(time.time())
    payload = b64({"sub": user_id, "role": role, "type": token_type, "iat": now, "nbf": now - 10, "exp": now + ttl_s})
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = base64.urlsafe_b64encode(hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()).decode("ascii").rstrip("=")
    return f"{header}.{payload}.{sig}"


class FakeRedis:
    """In-memory Redis đủ lệnh hash/zset/pipeline và Lua script của PumpCommandService, ActuatorFeedback, PumpAuditStore."""

    def __init__(self):
        self._lock = threading.RLock()
        self.hashes = {}
        self.zsets = {}
        self.fail_audit = False

    def _kv_to_dict(self, pairs):
        out = {}
        for i in range(0, len(pairs), 2):
            out[str(pairs[i])] = str(pairs[i + 1])
        return out

    def exists(self, key):
        with self._lock:
            return int(key in self.hashes)

    def hget(self, key, field):
        with self._lock:
            return self.hashes.get(key, {}).get(field)

    def hmget(self, key, *fields):
        with self._lock:
            h = self.hashes.get(key, {})
            return [h.get(f) for f in fields]

    def hgetall(self, key):
        with self._lock:
            return dict(self.hashes.get(key, {}))

    def hset(self, key, field=None, value=None, mapping=None):
        with self._lock:
            if self.fail_audit and key.startswith("audit:"):
                raise RuntimeError("audit redis down")
            bucket = self.hashes.setdefault(key, {})
            if mapping:
                for k, v in mapping.items():
                    bucket[str(k)] = str(v)
            if field is not None:
                bucket[str(field)] = str(value)
            return 1

    def delete(self, key):
        with self._lock:
            self.hashes.pop(key, None)
            self.zsets.pop(key, None)
            return 1

    def scan_iter(self, match="*", count=200):
        with self._lock:
            prefix = match[:-1] if match.endswith("*") else match
            return [k for k in list(self.hashes) if k.startswith(prefix)]

    def zadd(self, key, score, member):
        with self._lock:
            self.zsets.setdefault(key, {})[str(member)] = int(score)

    def zrem(self, key, member):
        with self._lock:
            if key in self.zsets:
                self.zsets[key].pop(str(member), None)

    def zcard(self, key):
        with self._lock:
            return len(self.zsets.get(key, {}))

    def zrange(self, key, start, end):
        with self._lock:
            items = sorted(self.zsets.get(key, {}).items(), key=lambda kv: (kv[1], kv[0]))
            stop = None if end == -1 else end + 1
            return [k for k, _ in items[start:stop]]

    def zrangebyscore(self, key, min_score, max_score):
        with self._lock:
            lo = float("-inf") if min_score == "-inf" else float(min_score)
            hi = float(max_score)
            items = [(k, s) for k, s in self.zsets.get(key, {}).items() if lo <= s <= hi]
            items.sort(key=lambda kv: (kv[1], kv[0]))
            return [k for k, _ in items]

    def zrevrangebyscore(self, key, max_score, min_score, start=0, num=None, withscores=False):
        with self._lock:
            lo = float(min_score)
            hi = float(max_score)
            items = [(k, s) for k, s in self.zsets.get(key, {}).items() if lo <= s <= hi]
            items.sort(key=lambda kv: (kv[1], kv[0]), reverse=True)
            sliced = items[start:] if num is None else items[start:start + num]
            return sliced if withscores else [k for k, _ in sliced]

    def pipeline(self, transaction=False):
        redis = self

        class _Pipe:
            def __init__(self):
                self._ops = []

            def hgetall(self, k):
                self._ops.append(k)
                return self

            def execute(self):
                return [redis.hgetall(k) for k in self._ops]

        return _Pipe()

    def register_script(self, source):
        redis = self

        def _exec(keys=(), args=()):
            with redis._lock:
                # 1. PumpCommandService ACQUIRE
                if "return {'held'" in source:
                    ctrl_k, cmd_k = keys
                    if cmd_k in redis.hashes:
                        return ["exists"]
                    holder = redis.hashes.get(ctrl_k, {}).get("actor")
                    cur_prio = int(redis.hashes.get(ctrl_k, {}).get("priority", "0"))
                    if holder and holder != args[0] and int(args[1]) < cur_prio:
                        ch = redis.hashes[ctrl_k]
                        return ["held", holder, ch.get("until", ""), ch.get("command_id", "")]
                    prev = []
                    for k, v in redis.hashes.get(ctrl_k, {}).items():
                        prev.extend([k, v])
                    redis.hashes[cmd_k] = redis._kv_to_dict(args[7:])
                    redis.hashes.pop(ctrl_k, None)
                    if args[6] != "1":
                        redis.hashes[ctrl_k] = {
                            "actor": args[0], "priority": args[1], "command_id": args[2],
                            "action": args[3], "until": args[4], "until_ms": args[5],
                        }
                    return ["ok"] + prev

                # 2. PumpCommandService RESTORE
                if "local current = redis.call('HGET', KEYS[1], 'command_id')" in source:
                    ctrl_k, cmd_k = keys
                    redis.hashes.pop(cmd_k, None)
                    cur = redis.hashes.get(ctrl_k, {}).get("command_id")
                    if cur and cur != args[0]:
                        return 0
                    redis.hashes.pop(ctrl_k, None)
                    if len(args) > 1:
                        redis.hashes[ctrl_k] = redis._kv_to_dict(args[1:])
                    return 1

                # 3. ActuatorFeedback APPLY_RESULT
                if "rejection_reason') == 'no_result'" in source:
                    ck = keys[0]
                    status = redis.hashes.get(ck, {}).get("status")
                    if not status:
                        return -1
                    if status != "pending" and not (status == "failed" and redis.hashes[ck].get("rejection_reason") == "no_result"):
                        return 0
                    redis.hashes[ck].update(status=args[0], rejection_reason=args[1], updated_at=args[2])
                    return 1

                # 4. ActuatorFeedback APPLY_STATE
                if "current_seq = tonumber(redis.call('HGET'" in source:
                    sk = keys[0]
                    cur_ev = redis.hashes.get(sk, {}).get("event_time")
                    if cur_ev:
                        if args[0] < cur_ev:
                            return 0
                        if args[0] == cur_ev and int(args[1]) <= int(redis.hashes[sk].get("seq", "-1")):
                            return 0
                    redis.hashes[sk] = redis._kv_to_dict(args[2:])
                    return 1

                # 5. ActuatorFeedback RELEASE_IF_OWNER
                if "if redis.call('HGET', KEYS[1], 'command_id') == ARGV[1]" in source:
                    ctrl_k = keys[0]
                    if redis.hashes.get(ctrl_k, {}).get("command_id") == args[0]:
                        redis.hashes.pop(ctrl_k, None)
                        return 1
                    return 0

                # 6. ActuatorFeedback EXPIRE_PENDING
                if "rejection_reason', 'no_result'" in source:
                    ck = keys[0]
                    if redis.hashes.get(ck, {}).get("status") != "pending":
                        return 0
                    redis.hashes[ck].update(status="failed", rejection_reason="no_result", updated_at=args[0])
                    return 1

                # 7. Audit RECORD_CMD_LUA
                if "meta_recorded" in source and "preserve_if_terminal" not in source and "only_if_pending" not in source and "new_state" not in source and "result_event_time', ARGV[6]" not in source:
                    if redis.fail_audit:
                        raise RuntimeError("audit redis down")
                    ck, idx_all, idx_gh, idx_zone = keys
                    audit_id, score_ms, preserve = args[0], int(args[1]), args[2] == "1"
                    incoming = redis._kv_to_dict(args[3:])
                    if ck in redis.hashes:
                        if redis.hashes[ck].get("meta_recorded") == "1":
                            return 0
                        cur = redis.hashes[ck].get("status", "")
                        is_term = cur in ("applied", "rejected", "expired", "failed")
                        for k, v in incoming.items():
                            if k in ("status", "reason", "reason_detail", "updated_at") and preserve and is_term:
                                continue
                            redis.hashes[ck][k] = v
                        redis.hashes[ck]["meta_recorded"] = "1"
                    else:
                        incoming["meta_recorded"] = "1"
                        redis.hashes[ck] = incoming
                    redis.zadd(idx_all, score_ms, audit_id)
                    gh = redis.hashes[ck].get("greenhouse_id", "")
                    z = redis.hashes[ck].get("zone_id", "")
                    if gh:
                        redis.zadd(idx_gh, score_ms, audit_id)
                    if gh and z:
                        redis.zadd(idx_zone, score_ms, audit_id)
                    return 1

                # 8. Audit APPLY_RESULT_LUA
                if "result_event_time', ARGV[6]" in source:
                    if redis.fail_audit:
                        raise RuntimeError("audit redis down")
                    ck, idx_all, idx_gh, idx_zone = keys
                    cmd_id, status, reason, upd_at, upd_ms, res_iso, gh, zone, only_pending = (
                        args[0], args[1], args[2], args[3], int(args[4]), args[5], args[6], args[7], args[8] == "1"
                    )
                    if ck in redis.hashes:
                        cur = redis.hashes[ck].get("status", "")
                        cur_reason = redis.hashes[ck].get("reason", "")
                        if only_pending and cur != "pending":
                            return 0
                        if not only_pending and cur not in ("pending", "") and not (cur == "failed" and cur_reason == "no_result"):
                            return 0
                        redis.hashes[ck].update(status=status, reason=reason, updated_at=upd_at)
                        if res_iso:
                            redis.hashes[ck]["result_event_time"] = res_iso
                        return 1
                    if only_pending:
                        return -1
                    redis.hashes[ck] = {
                        "audit_id": cmd_id, "command_id": cmd_id, "greenhouse_id": gh, "zone_id": zone,
                        "source": "unknown", "user_id": "", "actor": "", "action": "",
                        "requested_duration_s": "", "requested_at": upd_at, "requested_at_ms": str(upd_ms),
                        "status": status, "reason": reason, "reason_detail": "", "updated_at": upd_at,
                        "result_event_time": res_iso, "blocking_command_id": "", "run_id": "",
                        "run_role": "", "boot_id": "", "meta_recorded": "0",
                    }
                    redis.zadd(idx_all, upd_ms, cmd_id)
                    if gh:
                        redis.zadd(idx_gh, upd_ms, cmd_id)
                    if gh and zone:
                        redis.zadd(idx_zone, upd_ms, cmd_id)
                    return 2

                # 9. Audit RECORD_STATE_LUA
                if "active_run_id" in source:
                    if redis.fail_audit:
                        raise RuntimeError("audit redis down")
                    cur_k, idx_all, idx_gh, idx_zone, run_idx = keys
                    gh, zone, new_state, ev_iso, ev_ms, boot_id, seq, cmd_id, new_run_id, local_id, upd_at = (
                        args[0], args[1], args[2], args[3], int(args[4]), args[5], int(args[6]), args[7], args[8], args[9], args[10]
                    )
                    cur = redis.hashes.get(cur_k, {})
                    prev_state = cur.get("state", "")
                    prev_ev = cur.get("last_event_time", "")
                    prev_boot = cur.get("boot_id", "")
                    prev_seq = int(cur.get("last_seq", "-1"))
                    active_run_id = cur.get("active_run_id", "")
                    if prev_ev:
                        if ev_iso < prev_ev:
                            return ["stale"]
                        if ev_iso == prev_ev and boot_id == prev_boot and seq <= prev_seq:
                            return ["dup"]
                    boot_changed = bool(prev_boot and boot_id != prev_boot)

                    def link(cid, rid, role):
                        if cid and f"audit:cmd:{cid}" in redis.hashes:
                            redis.hashes[f"audit:cmd:{cid}"].update(run_id=rid, run_role=role, boot_id=boot_id)

                    def create_local(aid, act, rid, role, reason_code):
                        redis.hashes[f"audit:cmd:{aid}"] = {
                            "audit_id": aid, "command_id": "", "greenhouse_id": gh, "zone_id": zone,
                            "source": "local", "user_id": "", "actor": "", "action": act,
                            "requested_duration_s": "", "requested_at": ev_iso, "requested_at_ms": str(ev_ms),
                            "status": "applied", "reason": reason_code, "reason_detail": "",
                            "updated_at": upd_at, "result_event_time": ev_iso, "blocking_command_id": "",
                            "run_id": rid, "run_role": role, "boot_id": boot_id, "meta_recorded": "1",
                        }
                        redis.zadd(idx_all, ev_ms, aid)
                        redis.zadd(idx_gh, ev_ms, aid)
                        redis.zadd(idx_zone, ev_ms, aid)

                    if boot_changed and active_run_id:
                        rk = f"audit:run:{active_run_id}"
                        if rk in redis.hashes:
                            redis.hashes[rk].update(
                                status="unknown_duration", stop_reason="boot_changed",
                                actual_duration_s="", stop_observed_at=ev_iso, updated_at=upd_at,
                            )
                        active_run_id = ""

                    outcome = "state_recorded"
                    result_run = active_run_id
                    if new_state == "on":
                        if active_run_id:
                            link(cmd_id, active_run_id, "while_running")
                            outcome = "already_running"
                        else:
                            uncertain = (prev_state != "off" or boot_changed)
                            ch = redis.hashes.get(f"audit:cmd:{cmd_id}", {}) if cmd_id else {}
                            if cmd_id:
                                start_src = ch.get("source", "unknown") if ch else "unknown"
                                start_uid = ch.get("user_id", "") if ch else ""
                                req_dur = ch.get("requested_duration_s", "") if ch else ""
                            else:
                                start_src, start_uid, req_dur = "local", "", ""
                            redis.hashes[f"audit:run:{new_run_id}"] = {
                                "run_id": new_run_id, "greenhouse_id": gh, "zone_id": zone,
                                "status": "running_uncertain" if uncertain else "running",
                                "start_uncertain": "1" if uncertain else "0",
                                "started_at": "" if uncertain else ev_iso,
                                "started_at_ms": "" if uncertain else str(ev_ms),
                                "first_seen_at": ev_iso, "stopped_at": "", "stopped_at_ms": "",
                                "stop_observed_at": "", "requested_duration_s": req_dur,
                                "actual_duration_s": "", "start_command_id": cmd_id,
                                "start_source": start_src, "start_user_id": start_uid,
                                "stop_command_id": "", "stop_source": "", "stop_user_id": "",
                                "stop_reason": "", "boot_id": boot_id, "updated_at": upd_at,
                            }
                            redis.zadd(run_idx, ev_ms, new_run_id)
                            if cmd_id:
                                link(cmd_id, new_run_id, "start")
                            elif not uncertain:
                                create_local(local_id, "on", new_run_id, "start", "")
                            active_run_id = new_run_id
                            result_run = new_run_id
                            outcome = "run_started_uncertain" if uncertain else "run_started"
                    else:
                        if active_run_id:
                            rk = f"audit:run:{active_run_id}"
                            rh = redis.hashes.get(rk, {})
                            start_cmd = rh.get("start_command_id", "")
                            start_src = rh.get("start_source", "")
                            start_uid = rh.get("start_user_id", "")
                            start_uncertain = rh.get("start_uncertain", "1")
                            started_ms = rh.get("started_at_ms", "")
                            if not cmd_id:
                                stop_src, stop_uid, stop_reason, role = "local", "", "local_auto_off", "stop"
                            elif start_cmd and cmd_id == start_cmd:
                                stop_src, stop_uid, stop_reason, role = start_src or "unknown", start_uid, "timeout", "start"
                            else:
                                ch = redis.hashes.get(f"audit:cmd:{cmd_id}", {})
                                stop_src = ch.get("source", "unknown") if ch else "unknown"
                                stop_uid = ch.get("user_id", "") if ch else ""
                                stop_reason, role = "early_stop", "stop"
                            if rk in redis.hashes:
                                if start_uncertain == "1" or not started_ms:
                                    redis.hashes[rk].update(
                                        status="unknown_duration", stopped_at=ev_iso, stopped_at_ms=str(ev_ms),
                                        actual_duration_s="", stop_command_id=cmd_id, stop_source=stop_src,
                                        stop_user_id=stop_uid, stop_reason="missing_start", updated_at=upd_at,
                                    )
                                else:
                                    dur_s = max(0, (ev_ms - int(started_ms)) // 1000)
                                    redis.hashes[rk].update(
                                        status="completed", stopped_at=ev_iso, stopped_at_ms=str(ev_ms),
                                        actual_duration_s=str(dur_s), stop_command_id=cmd_id, stop_source=stop_src,
                                        stop_user_id=stop_uid, stop_reason=stop_reason, updated_at=upd_at,
                                    )
                            if cmd_id:
                                link(cmd_id, active_run_id, role)
                            else:
                                create_local(local_id, "off", active_run_id, "stop", "local_auto_off")
                            result_run = active_run_id
                            active_run_id = ""
                            outcome = "run_stopped"
                        else:
                            result_run = ""
                            outcome = "off_idle"

                    redis.hashes[cur_k] = {
                        "state": new_state, "last_event_time": ev_iso,
                        "boot_id": boot_id, "last_seq": str(seq), "active_run_id": active_run_id,
                    }
                    return [outcome, result_run]

                raise AssertionError(f"Unhandled lua script: {source[:80]}")

        return _exec


class FakeProducer:
    def __init__(self, error=None):
        self.error = error
        self.produced = []

    def produce(self, topic, key, value, on_delivery):
        self.produced.append((topic, key, json.loads(value.decode("utf-8"))))
        self._cb = on_delivery

    def flush(self, timeout):
        self._cb(self.error, None)


def make_envelope(gh: str, zone: str, kind: str, payload: dict, retain: bool = True) -> bytes:
    return json.dumps({
        "envelope_version": 1,
        "ingest_time": payload["event_time"],
        "ingest_channel": "mqtt",
        "bridge_id": "bridge-1",
        "mqtt_topic": f"greenhouse/{gh}/{zone}/actuator/pump/{kind}",
        "mqtt_qos": 1,
        "mqtt_retain": retain,
        "mqtt_dup": False,
        "key": f"{gh}-{zone}",
        "key_source": "topic",
        "parse_error": None,
        "payload_encoding": "text",
        "payload_bytes": 100,
        "payload_truncated": False,
        "payload": json.dumps(payload),
    }).encode("utf-8")


def ts_vn(hour: int, minute: int, second: int, day: int = 21) -> datetime:
    """Giờ Asia/Ho_Chi_Minh (+07:00) chuyển về UTC."""
    return datetime(2026, 12, day, hour, minute, second, tzinfo=timezone(timedelta(hours=7))).astimezone(timezone.utc)


class AuditLogAcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        self.now = ts_vn(7, 59, 0)
        self.seq = [0]
        self.producer = FakeProducer()
        self.audit = PumpAuditStore(self.redis, retention_days=90, max_entries=50000)
        self.cmd_ids = []
        self.svc = PumpCommandService(
            self.redis,
            self.producer,
            clock=lambda: self.now,
            new_id=lambda: (self.cmd_ids.pop(0) if self.cmd_ids else f"cmd-{len(self.producer.produced) + 1}"),
            audit_store=self.audit,
        )
        self.feedback = ActuatorFeedback(self.redis, clock=lambda: self.now, audit_store=self.audit)

    def _state(self, gh, zone, state, when, cmd_id=None, boot_id="b1", retain=True):
        self.seq[0] += 1
        self.now = when
        payload = {
            "command_id": cmd_id,
            "state": state,
            "event_time": when.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "boot_id": boot_id,
            "seq": self.seq[0],
        }
        return self.feedback.handle(make_envelope(gh, zone, "state", payload, retain=retain))

    def _result(self, gh, zone, cmd_id, result, when, reason=None, boot_id="b1"):
        self.seq[0] += 1
        self.now = when
        payload = {
            "command_id": cmd_id,
            "result": result,
            "reason": reason,
            "event_time": when.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "boot_id": boot_id,
            "seq": self.seq[0],
        }
        return self.feedback.handle(make_envelope(gh, zone, "result", payload, retain=False))

    def test_acceptance_scenario_2m9s_and_conflict_and_expiry_survival(self):
        # Thiết bị gửi trạng thái off ban đầu.
        self._state("gh01", "z2", "off", ts_vn(7, 59, 0))

        # 08:00:00 u01 Telegram bật 5 phút (300s).
        self.now = ts_vn(8, 0, 0)
        res1 = self.svc.send(
            "gh01", "z2", "on", 300, actor="user", idempotency_key="tg-1",
            audit_source="telegram", audit_user_id="u01",
        )
        cmd1 = res1["command_id"]
        # Kiểm tra payload Kafka không bị chèn metadata audit nội bộ.
        self.assertNotIn("audit_source", self.producer.produced[-1][2])
        self.assertNotIn("audit_user_id", self.producer.produced[-1][2])

        self._result("gh01", "z2", cmd1, "applied", ts_vn(8, 0, 1))
        self._state("gh01", "z2", "on", ts_vn(8, 0, 2), cmd_id=cmd1)

        # 08:02:10 u02 Web tắt sớm (cùng actor="user" nhưng nguồn web khác telegram).
        self.now = ts_vn(8, 2, 10)
        res2 = self.svc.send(
            "gh01", "z2", "off", actor="user", idempotency_key="tg-looks-like-telegram",
            audit_source="web", audit_user_id="u02",
        )
        cmd2 = res2["command_id"]
        self._result("gh01", "z2", cmd2, "applied", ts_vn(8, 2, 10))
        self._state("gh01", "z2", "off", ts_vn(8, 2, 11), cmd_id=cmd2)

        # 08:03:00 Lịch tưới bật 1 phút -> bị từ chối do user đang giữ quyền.
        self.now = ts_vn(8, 3, 0)
        with self.assertRaises(PumpCommandConflict):
            self.svc.send("gh01", "z2", "on", 60, actor="schedule", audit_source="schedule")

        # Xóa toàn bộ cmd:* giả lập hết hạn 24h -> nhật ký vẫn còn nguyên!
        for k in [k for k in list(self.redis.hashes) if k.startswith("cmd:")]:
            self.redis.delete(k)

        items, cursor = self.audit.query(start=ts_vn(7, 0, 0), end=ts_vn(9, 0, 0), gh="gh01", zone="z2")
        self.assertIsNone(cursor)
        self.assertEqual(len(items), 3)

        # Mới nhất trước: schedule rejected -> web u02 off -> telegram u01 on.
        sched, web, tg = items
        self.assertEqual((sched["source"], sched["user_id"], sched["status"], sched["reason"]),
                         ("schedule", None, "rejected", "control_held"))
        self.assertIsNone(sched["command_id"])  # Không gán vào cmd2!
        self.assertEqual(sched["blocking_command_id"], cmd2)
        self.assertIsNone(sched["run"])

        # Web không suy nguồn từ prefix "tg-" của idempotency_key!
        self.assertEqual((web["source"], web["user_id"], web["actor"], web["status"]),
                         ("web", "u02", "user", "applied"))
        self.assertEqual((tg["source"], tg["user_id"], tg["actor"], tg["status"]),
                         ("telegram", "u01", "user", "applied"))

        # Chi tiết lần tưới: 2 phút 9 giây (129 s), giữ riêng yêu cầu 300 s, chỉ rõ u02 tắt sớm.
        run = tg["run"]
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["actual_duration_s"], 129)
        self.assertEqual(run["requested_duration_s"], 300)
        self.assertEqual((run["start_source"], run["start_user_id"]), ("telegram", "u01"))
        self.assertEqual((run["stop_source"], run["stop_user_id"]), ("web", "u02"))
        self.assertEqual(run["stop_reason"], "early_stop")
        self.assertEqual(web["run"]["run_id"], run["run_id"])

    def test_timeout_local_duplicate_on_boot_change_and_retained_on(self):
        # 1. Tự tắt khi hết giờ dùng lại mã lệnh bật.
        self._state("gh01", "z1", "off", ts_vn(9, 0, 0))
        self.now = ts_vn(9, 0, 1)
        c1 = self.svc.send("gh01", "z1", "on", 60, actor="auto")["command_id"]
        self._result("gh01", "z1", c1, "applied", ts_vn(9, 0, 2))
        self._state("gh01", "z1", "on", ts_vn(9, 0, 3), cmd_id=c1)
        # Nhận thêm ON trong lúc đang chạy -> không tạo lần chạy mới.
        c_extra = self.svc.send("gh01", "z1", "on", 30, actor="user", audit_source="web", audit_user_id="u01")["command_id"]
        self._state("gh01", "z1", "on", ts_vn(9, 0, 20), cmd_id=c_extra)
        # Sự kiện trùng bị bỏ qua.
        self.assertEqual(self.audit.record_pump_state("gh01", "z1", "on", ts_vn(9, 0, 20), "b1", self.seq[0], c_extra, ts_vn(9, 0, 20)), "dup")
        # Tự tắt dùng lại c1.
        self._state("gh01", "z1", "off", ts_vn(9, 1, 3), cmd_id=c1)
        items, _ = self.audit.query(start=ts_vn(8, 59, 0), end=ts_vn(9, 5, 0), gh="gh01", zone="z1")
        by_cmd = {i["command_id"]: i for i in items}
        self.assertEqual(by_cmd[c1]["run"]["actual_duration_s"], 60)
        self.assertEqual(by_cmd[c1]["run"]["stop_reason"], "timeout")
        self.assertEqual(by_cmd[c_extra]["run_id"], by_cmd[c1]["run_id"])
        self.assertEqual(by_cmd[c_extra]["run_role"], "while_running")

        # 2. Thiết bị tự tưới cục bộ (local, không có command_id).
        self._state("gh01", "z3", "off", ts_vn(9, 10, 0))
        self._state("gh01", "z3", "on", ts_vn(9, 11, 0), cmd_id=None)
        self._state("gh01", "z3", "off", ts_vn(9, 12, 30), cmd_id=None)
        local_items, _ = self.audit.query(start=ts_vn(9, 9, 0), end=ts_vn(9, 15, 0), gh="gh01", zone="z3", source="local")
        self.assertEqual(len(local_items), 2)
        self.assertEqual(local_items[0]["run"]["actual_duration_s"], 90)
        self.assertIsNone(local_items[0]["user_id"])

        # 3. Trạng thái giữ lại on khi chưa có off trước đó -> chưa xác định mốc bắt đầu.
        self._state("gh02", "z1", "on", ts_vn(9, 20, 0), cmd_id=None, retain=True)
        self._state("gh02", "z1", "off", ts_vn(9, 21, 0), cmd_id=None)
        run_keys = [k for k in self.redis.hashes if k.startswith("audit:run:") and self.redis.hashes[k]["greenhouse_id"] == "gh02"]
        self.assertEqual(self.redis.hashes[run_keys[0]]["status"], "unknown_duration")
        self.assertEqual(self.redis.hashes[run_keys[0]]["actual_duration_s"], "")

        # 4. Đổi boot_id khi đang chạy -> đóng run cũ unknown_duration, mở run mới uncertain.
        self._state("gh02", "z2", "off", ts_vn(9, 30, 0), boot_id="boot-A")
        self._state("gh02", "z2", "on", ts_vn(9, 31, 0), boot_id="boot-A")
        self._state("gh02", "z2", "on", ts_vn(9, 32, 0), boot_id="boot-B")
        z2_runs = [self.redis.hashes[k] for k in self.redis.hashes if k.startswith("audit:run:") and self.redis.hashes[k]["zone_id"] == "z2"]
        statuses = {r["boot_id"]: r["status"] for r in z2_runs}
        self.assertEqual(statuses["boot-A"], "unknown_duration")
        self.assertEqual(statuses["boot-B"], "running_uncertain")

    def test_early_feedback_kafka_error_sweep_idempotency_and_off_resilience(self):
        # Phản hồi đến trước khi send() ghi pending -> không bị hạ về pending.
        self.now = ts_vn(10, 0, 0)
        self._result("gh01", "z4", "early-1", "applied", ts_vn(10, 0, 1))
        self.audit.record_command(
            audit_id="early-1", command_id="early-1", greenhouse_id="gh01", zone_id="z4",
            source="web", user_id="u09", actor="user", action="on", requested_duration_s=60,
            requested_at=ts_vn(10, 0, 0), status="pending",
        )
        items, _ = self.audit.query(start=ts_vn(9, 59, 0), end=ts_vn(10, 5, 0), gh="gh01", zone="z4")
        self.assertEqual(items[0]["status"], "applied")
        self.assertEqual((items[0]["source"], items[0]["user_id"]), ("web", "u09"))

        # Kafka gửi lỗi -> failed/kafka_error, giữ nguyên command_id.
        self.producer.error = RuntimeError("broker down")
        self.cmd_ids.append("kafka-fail-1")
        with self.assertRaises(DependencyUnavailable):
            self.svc.send("gh01", "z4", "on", 60, actor="user", audit_source="web", audit_user_id="u02")
        self.producer.error = None
        items, _ = self.audit.query(start=ts_vn(9, 59, 0), end=ts_vn(10, 5, 0), gh="gh01", zone="z4", status="failed")
        self.assertEqual(items[0]["command_id"], "kafka-fail-1")
        self.assertEqual(items[0]["reason"], "kafka_error")

        # Gửi trùng idempotency_key không tạo dòng thứ 2; khác tham số tạo dòng rejected riêng.
        r1 = self.svc.send("gh03", "z1", "on", 60, actor="user", idempotency_key="idem-1", audit_source="web", audit_user_id="u01")
        r2 = self.svc.send("gh03", "z1", "on", 60, actor="user", idempotency_key="idem-1", audit_source="web", audit_user_id="u01")
        self.assertTrue(r2["replayed"])
        with self.assertRaises(PumpCommandConflict):
            self.svc.send("gh03", "z1", "on", 120, actor="user", idempotency_key="idem-1", audit_source="web", audit_user_id="u01")
        gh03_items, _ = self.audit.query(start=ts_vn(9, 59, 0), end=ts_vn(10, 5, 0), gh="gh03", zone="z1")
        self.assertEqual(len(gh03_items), 2)
        # Hai dòng cùng mốc requested_at nên thứ tự giữa chúng không xác định (Redis xếp điểm trùng theo audit_id,
        # mà dòng bị từ chối có audit_id ngẫu nhiên): tìm theo trạng thái, không theo vị trí.
        by_status = {item["status"]: item for item in gh03_items}
        self.assertEqual(set(by_status), {"pending", "rejected"})
        self.assertEqual(by_status["pending"]["command_id"], r1["command_id"])
        rejected = by_status["rejected"]
        self.assertEqual(rejected["reason"], "idempotency_conflict")
        self.assertIsNone(rejected["command_id"])
        self.assertEqual(rejected["blocking_command_id"], r1["command_id"])

        # Sweep đánh dấu quá hạn -> failed/no_result.
        self.now = ts_vn(10, 5, 0)
        self.assertEqual(self.feedback.sweep(), 1)
        gh03_items, _ = self.audit.query(start=ts_vn(9, 59, 0), end=ts_vn(10, 10, 0), gh="gh03", zone="z1", status="pending")
        self.assertEqual(gh03_items, [])

        # Redis audit lỗi không được chặn lệnh tắt bơm khẩn cấp.
        self.redis.fail_audit = True
        off_res = self.svc.send("gh03", "z1", "off", actor="user", audit_source="web", audit_user_id="u02")
        self.assertEqual(off_res["status"], "pending")
        self.assertGreaterEqual(self.audit.error_count, 1)

    def test_pagination_same_timestamp_midnight_filter_csv_escaping_and_controller_sources(self):
        # 5 bản ghi cùng chính xác timestamp (qua nửa đêm Asia/Ho_Chi_Minh).
        same_ts = ts_vn(0, 15, 0, day=22)
        for i in range(5):
            self.audit.record_command(
                audit_id=f"same-{i}", command_id=f"same-{i}", greenhouse_id="gh01", zone_id="z1",
                source="web", user_id="=SUM(1,1)" if i == 0 else "u01", actor="user", action="on",
                requested_duration_s=60, requested_at=same_ts, status="applied",
                reason_detail='Có dấu "nháy"\nvà xuống dòng' if i == 1 else "",
            )

        seen_ids = []
        cursor = None
        while True:
            page, cursor = self.audit.query(
                start=ts_vn(23, 50, 0, day=21), end=ts_vn(0, 30, 0, day=22),
                limit=2, cursor=cursor,
            )
            seen_ids.extend(i["audit_id"] for i in page)
            if not cursor:
                break
        self.assertEqual(len(seen_ids), 5)
        self.assertEqual(len(set(seen_ids)), 5)

        # CSV có UTF-8 BOM, đủ 5 dòng qua nhiều trang, escape nháy/xuống dòng và formula injection.
        csv_text = self.audit.export_csv(start=ts_vn(23, 50, 0, day=21), end=ts_vn(0, 30, 0, day=22))
        self.assertTrue(csv_text.startswith("\ufeff"))
        rows = list(csv.reader(io.StringIO(csv_text.lstrip("\ufeff"))))
        self.assertEqual(len(rows), 6)  # header + 5 rows
        self.assertTrue(any("'=SUM(1,1)" in row for row in rows[1:]))
        self.assertTrue(any('Có dấu "nháy"\nvà xuống dòng' in row for row in rows[1:]))
        self.assertEqual(safe_csv_cell("@cmd"), "'@cmd")
        self.assertEqual(safe_csv_cell("-1"), "'-1")

        # Adapter / WaterPumpController chuyển tiếp đúng nguồn system/schedule/auto.
        svc = MagicMock()
        svc.send.return_value = {"command_id": "c-ad"}
        adapter = BigDataDeviceAdapter(repository=MagicMock(), command_service_provider=lambda: svc)
        adapter.turn_actuator_off(actor="user", audit_source="system")
        svc.send.assert_called_with("gh01", "z1", "off", None, "user", audit_source="system")

        ctrl = object.__new__(WaterPumpController)
        ctrl.feed_key = "water_pump"
        ctrl.max_runtime = 1800
        ctrl.min_interval = 0
        ctrl.water_rate = 0.5
        ctrl._current_state = {"is_on": False, "start_time": None, "scheduled_stop_time": None,
                               "last_on_time": None, "last_off_time": None, "total_runtime_seconds": 0,
                               "total_water_used": 0.0, "source": None}
        ctrl.actuator = MagicMock()
        ctrl.actuator.get_actuator_state.return_value = False
        ctrl.actuator.turn_actuator_on.return_value = True
        ctrl._save_state = lambda: True
        ctrl.turn_on(duration=60, source="schedule")
        ctrl.actuator.turn_actuator_on.assert_called_with("water_pump", duration_s=60, actor="schedule",
                                                          audit_source="schedule", audit_user_id=None)

        # Prune xóa bản ghi quá hạn lưu trữ.
        self.audit.record_command(
            audit_id="old-1", command_id="old-1", greenhouse_id="gh01", zone_id="z1",
            source="auto", user_id=None, actor="auto", action="on", requested_duration_s=60,
            requested_at=ts_vn(0, 0, 0, day=1) - timedelta(days=120), status="applied",
        )
        self.assertGreaterEqual(self.audit.prune(ts_vn(0, 0, 0, day=22)), 1)
        self.assertNotIn("audit:cmd:old-1", self.redis.hashes)


class AuditRoutesAuthTest(unittest.TestCase):
    def setUp(self):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi chưa cài")
        import os
        from src.api.routes import audit_routes, bigdata_routes

        self._orig_env = {k: os.environ.get(k) for k in ("JWT_SECRET", "CORE_GATEWAY_SECRET", "CORE_WRITE_ROLES")}
        os.environ["JWT_SECRET"] = "unit-test-jwt-secret-must-be-long-enough"
        os.environ["CORE_GATEWAY_SECRET"] = "unit-test-gw-secret"
        os.environ["CORE_WRITE_ROLES"] = "admin,manager"

        self.redis = FakeRedis()
        self.producer = FakeProducer()
        self.audit = PumpAuditStore(self.redis)
        self.svc = PumpCommandService(self.redis, self.producer, clock=lambda: ts_vn(8, 0, 0), audit_store=self.audit)
        self.factory = type(
            "Factory",
            (),
            {
                "create_redis_client": lambda s: type("W", (), {"redis": self.redis})(),
                "create_pump_command_service": lambda s: self.svc,
            },
        )()
        self._orig_audit_factory = audit_routes.get_service_factory
        self._orig_bigdata_factory = bigdata_routes.get_service_factory
        audit_routes.get_service_factory = lambda: self.factory
        bigdata_routes.get_service_factory = lambda: self.factory
        self.audit_routes = audit_routes
        self.bigdata_routes = bigdata_routes

        app = FastAPI()
        app.include_router(audit_routes.router, prefix="/api/audit-log")
        app.include_router(bigdata_routes.router, prefix="/api/bigdata")
        self.client = TestClient(app)

    def tearDown(self):
        import os

        self.audit_routes.get_service_factory = self._orig_audit_factory
        self.bigdata_routes.get_service_factory = self._orig_bigdata_factory
        for k, v in self._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_auth_spoofing_rbac_and_web_identity_recording(self):
        # 1. Thiếu xác thực hoặc header giả mạo -> 401 trên cả xem và xuất CSV.
        for path in ("/api/audit-log", "/api/audit-log/export"):
            r1 = self.client.get(path)
            self.assertEqual(r1.status_code, 401)
            r2 = self.client.get(path, headers={"X-Auth-User-ID": "u01", "X-Auth-User-Role": "admin"})
            self.assertEqual(r2.status_code, 401)

        # 2. Tài khoản thường (role=user) -> 403 trên cả xem và xuất CSV.
        user_jwt = make_hs256_jwt("u-normal", "user", "unit-test-jwt-secret-must-be-long-enough")
        for path in ("/api/audit-log", "/api/audit-log/export"):
            r = self.client.get(path, headers={"Authorization": f"Bearer {user_jwt}"})
            self.assertEqual(r.status_code, 403)

        # 3. POST bơm có header giả mạo (không JWT/gateway secret) -> ghi unknown, KHÔNG ghi user giả.
        spoof = self.client.post(
            "/api/bigdata/zones/gh01/z2/pump/on",
            json={"duration_s": 60},
            headers={"X-Auth-User-ID": "fake-admin", "X-Auth-User-Role": "admin"},
        )
        self.assertEqual(spoof.status_code, 202)

        # 4. POST bơm với JWT manager thật -> ghi đúng source="web", user_id="u02".
        mgr_jwt = make_hs256_jwt("u02", "manager", "unit-test-jwt-secret-must-be-long-enough")
        ok_post = self.client.post(
            "/api/bigdata/zones/gh01/z2/pump/off",
            headers={"Authorization": f"Bearer {mgr_jwt}"},
        )
        self.assertEqual(ok_post.status_code, 202)

        # 5. Đọc API và xuất CSV bằng JWT manager và bằng CORE_GATEWAY_SECRET đều 200.
        from_iso = ts_vn(7, 50, 0).isoformat().replace("+00:00", "Z")
        to_iso = ts_vn(8, 10, 0).isoformat().replace("+00:00", "Z")
        listing = self.client.get(
            f"/api/audit-log?gh=gh01&zone=z2&from={from_iso}&to={to_iso}",
            headers={"Authorization": f"Bearer {mgr_jwt}"},
        )
        self.assertEqual(listing.status_code, 200)
        items = listing.json()["items"]
        self.assertEqual(len(items), 2)
        sources = {(i["action"], i["source"], i["user_id"]) for i in items}
        self.assertEqual(sources, {("on", "unknown", None), ("off", "web", "u02")})

        exported = self.client.get(
            f"/api/audit-log/export?gh=gh01&zone=z2&from={from_iso}&to={to_iso}",
            headers={"X-Gateway-Auth-Secret": "unit-test-gw-secret", "X-Auth-User-ID": "u01", "X-Auth-User-Role": "admin"},
        )
        self.assertEqual(exported.status_code, 200)
        self.assertTrue(exported.content.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(mgr_jwt, exported.text)


if __name__ == "__main__":
    unittest.main()
