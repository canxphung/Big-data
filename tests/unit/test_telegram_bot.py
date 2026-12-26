"""Unit test cho telegram_bot.py: lease, offset, lệnh/@botname, phân quyền, xác nhận một lần và phản hồi thiết bị."""
import inspect
import pathlib
import sys
import threading
import time
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / "services" / "core-operations"
sys.path.insert(0, str(CORE_PATH))

from src.adapters.bigdata.pump_commands import PumpCommandService  # noqa: E402
from src.adapters.telegram_access import TelegramAccessChecker  # noqa: E402
from src.adapters.telegram_bot import (  # noqa: E402
    CONFIRM_PREFIX,
    LEASE_KEY,
    LINK_GUIDE_PREFIX,
    OFFSET_KEY,
    TelegramBotRunner,
    alert_keyboard,
    parse_bot_command,
)
from src.adapters.telegram_queries import SENSORS  # noqa: E402
from src.core.ports import SensorPoint  # noqa: E402


def wait_until(predicate, timeout_s=3.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class FakeClock:
    def __init__(self, start=None):
        self._lock = threading.Lock()
        self.current = start or datetime(2026, 12, 21, 2, 0, 0, tzinfo=timezone.utc)

    def __call__(self):
        with self._lock:
            return self.current

    def advance(self, seconds):
        with self._lock:
            self.current += timedelta(seconds=seconds)


class FakeRedis:
    """Fake Redis an toàn luồng, hỗ trợ các lệnh và Lua script mà TelegramBotRunner dùng."""

    def __init__(self, clock=None):
        self._lock = threading.Lock()
        self._clock = clock or time.monotonic
        self.strings = {}
        self.hashes = {}
        self.sets = {}
        self.expires = {}

    def _is_expired(self, key):
        exp = self.expires.get(key)
        if exp is not None and self._clock() >= exp:
            self.strings.pop(key, None)
            self.hashes.pop(key, None)
            self.expires.pop(key, None)
            return True
        return False

    def set(self, key, value, nx=False, ex=None, px=None):
        with self._lock:
            self._is_expired(key)
            if nx and (key in self.strings or key in self.hashes):
                return False
            self.strings[key] = str(value)
            if px is not None:
                self.expires[key] = self._clock() + px / 1000.0
            elif ex is not None:
                self.expires[key] = self._clock() + float(ex)
            else:
                self.expires.pop(key, None)
            return True

    def get(self, key):
        with self._lock:
            self._is_expired(key)
            return self.strings.get(key)

    def delete(self, key):
        with self._lock:
            removed = int(key in self.strings or key in self.hashes)
            self.strings.pop(key, None)
            self.hashes.pop(key, None)
            self.expires.pop(key, None)
            return removed

    def hset(self, key, mapping=None, **kwargs):
        with self._lock:
            self._is_expired(key)
            bucket = self.hashes.setdefault(key, {})
            if mapping:
                for k, v in mapping.items():
                    bucket[str(k)] = str(v)
            for k, v in kwargs.items():
                bucket[str(k)] = str(v)
            return 1

    def hgetall(self, key):
        with self._lock:
            self._is_expired(key)
            return dict(self.hashes.get(key, {}))

    def expire(self, key, seconds):
        with self._lock:
            if key in self.strings or key in self.hashes:
                self.expires[key] = self._clock() + float(seconds)
                return True
            return False

    def scan_iter(self, match="*", count=None):
        with self._lock:
            if match == "gh:*:active_zones":
                return [k for k in self.sets if k.startswith("gh:") and k.endswith(":active_zones")]
            return []

    def smembers(self, key):
        with self._lock:
            return set(self.sets.get(key, set()))

    def pipeline(self, transaction=False):
        redis = self

        class _Pipe:
            def __init__(self):
                self._ops = []

            def hget(self, k, f):
                self._ops.append((k, f))
                return self

            def execute(self):
                with redis._lock:
                    return [redis.hashes.get(k, {}).get(f) for k, f in self._ops]

        return _Pipe()

    def register_script(self, lua_source):
        redis = self

        def _exec(keys=(), args=()):
            with redis._lock:
                k = keys[0]
                redis._is_expired(k)
                if "PEXPIRE" in lua_source:
                    if redis.strings.get(k) == args[0]:
                        redis.expires[k] = redis._clock() + int(args[1]) / 1000.0
                        return 1
                    return 0
                if "return redis.call('DEL', KEYS[1])" in lua_source and "status" not in lua_source:
                    if redis.strings.get(k) == args[0]:
                        redis.strings.pop(k, None)
                        redis.expires.pop(k, None)
                        return 1
                    return 0
                if "tonumber(ARGV[1]) > tonumber(cur)" in lua_source:
                    cur = redis.strings.get(k)
                    if cur is None or int(args[0]) > int(cur):
                        redis.strings[k] = str(args[0])
                        return 1
                    return 0
                if "idempotency_key" in lua_source:
                    if k not in redis.hashes:
                        return ["missing"]
                    h = redis.hashes[k]
                    if h.get("telegram_user_id") != args[0] or h.get("chat_id") != args[1]:
                        return ["mismatch"]
                    if h.get("status") != "pending":
                        return ["already_used"]
                    if float(args[7]) > float(h.get("expires_at") or "0"):
                        redis.hashes.pop(k, None)
                        redis.expires.pop(k, None)
                        return ["expired"]
                    if (
                        h.get("app_user_id") != args[2]
                        or h.get("greenhouse_id") != args[3]
                        or h.get("zone_id") != args[4]
                        or h.get("action") != args[5]
                        or h.get("duration_s", "") != args[6]
                    ):
                        return ["mismatch"]
                    h["status"] = "used"
                    redis.expires[k] = redis._clock() + float(args[8])
                    return ["ok", h.get("idempotency_key", "")]
                if "status" in lua_source and "DEL" in lua_source:
                    if k not in redis.hashes:
                        return ["missing"]
                    h = redis.hashes[k]
                    if h.get("telegram_user_id") != args[0] or h.get("chat_id") != args[1]:
                        return ["mismatch"]
                    if h.get("status") != "pending":
                        return ["already_used"]
                    redis.hashes.pop(k, None)
                    redis.expires.pop(k, None)
                    return ["ok"]
                raise AssertionError(f"Unhandled lua script: {lua_source}")

        return _exec


class FakeTelegramClient:
    def __init__(self, updates_queue=None):
        self._lock = threading.Lock()
        self.updates_queue = list(updates_queue or [])
        self.poll_calls = []
        self.sent = []
        self.answers = []
        self.poll_error = None

    def enqueue(self, *updates):
        with self._lock:
            self.updates_queue.extend(updates)

    def get_updates(self, offset, timeout_s=20):
        with self._lock:
            self.poll_calls.append((offset, timeout_s))
            if self.poll_error is not None:
                err = self.poll_error
                self.poll_error = None
                raise err
            if not self.updates_queue:
                batch = []
            else:
                batch = self.updates_queue
                self.updates_queue = []
        if not batch:
            time.sleep(0.02)
        return batch

    def send_message(self, chat_id, text, reply_markup=None):
        with self._lock:
            self.sent.append({"chat_id": str(chat_id), "text": text, "reply_markup": reply_markup})
            return {"message_id": len(self.sent)}

    def answer_callback_query(self, callback_query_id, text):
        with self._lock:
            self.answers.append({"id": callback_query_id, "text": text})
            return True


class FakePumpService:
    def __init__(self, reader):
        self.reader = reader
        self.calls = []
        self.error = None

    def send(self, gh, zone, action, duration_s=None, actor="user", idempotency_key=None,
             audit_source=None, audit_user_id=None):
        self.calls.append(
            {
                "gh": gh,
                "zone": zone,
                "action": action,
                "duration_s": duration_s,
                "actor": actor,
                "idempotency_key": idempotency_key,
                "audit_source": audit_source,
                "audit_user_id": audit_user_id,
            }
        )
        if self.error:
            raise self.error
        cmd_id = f"cmd-{len(self.calls)}"
        self.reader.commands[cmd_id] = {
            "command_id": cmd_id,
            "greenhouse_id": gh,
            "zone_id": zone,
            "action": action,
            "duration_s": duration_s,
            "status": "pending",
            "reason": None,
        }
        return {"command_id": cmd_id, "status": "pending"}


class FakeCommandReader:
    def __init__(self, redis):
        self.redis = redis
        self.commands = {}
        self.controls = {}

    def get(self, command_id):
        cmd = self.commands.get(command_id)
        return dict(cmd) if cmd is not None else None

    def control(self, gh, zone):
        return self.controls.get((gh, zone))


class FakeTsRepo:
    def __init__(self, points):
        self.points = points

    def get_latest(self, gh, zone, sensor):
        return self.points.get((gh, None if sensor == "water_level" else zone, sensor))


class FakeAlertsRepo:
    def __init__(self, items=None):
        self.items = items or []

    def query(self, gh, start, end, severity=None, rule=None, status="all", limit=100, cursor=None):
        return list(self.items), None


class FakeDailyRepo:
    def __init__(self, stats=None):
        self.stats = stats or {}

    def query(self, gh, sensor, from_day, to_day, zone_id=None):
        return list(self.stats.get((gh, sensor), []))


class FakeFactory:
    def __init__(self, redis, clock):
        self.redis = redis
        self.clock = clock
        self.reader = FakeCommandReader(redis)
        self.pump_service = FakePumpService(self.reader)
        self.points = self._healthy_points()
        self.alerts_repo = FakeAlertsRepo()
        self.daily_repo = FakeDailyRepo()

    def _healthy_points(self):
        now = self.clock()
        pts = {
            ("gh01", None, "water_level"): SensorPoint(
                "gh01", None, "water_level", 72.0, "%", now - timedelta(seconds=3), "normal", "valid"
            )
        }
        for name, definition in SENSORS.items():
            if definition["scope"] == "zone":
                pts[("gh01", "z1", name)] = SensorPoint(
                    "gh01", "z1", name, 0.0 if name == "water_flow" else 24.0,
                    definition["unit"], now - timedelta(seconds=2), "normal", "valid"
                )
        return pts

    def create_redis_client(self):
        return type("Wrap", (), {"redis": self.redis})()

    def create_time_series_repository(self):
        return FakeTsRepo(self.points)

    def create_alerts_repository(self):
        return self.alerts_repo

    def create_daily_stats_repository(self):
        return self.daily_repo

    def create_pump_command_service(self):
        return self.pump_service

    def command_status_reader(self):
        return self.reader


class AlertKeyboardAndCommandParsingTest(unittest.TestCase):
    def test_alert_keyboard_scope_and_safety(self):
        # Toàn nhà kính: không có nút bơm.
        gh_kb = alert_keyboard("gh01", None)
        cbs = [b["callback_data"] for row in gh_kb["inline_keyboard"] for b in row]
        self.assertIn("cmd:status:gh01", cbs)
        self.assertIn("cmd:alerts:gh01", cbs)
        self.assertFalse(any(cb.startswith("pmp:") for cb in cbs))

        # Zone: không gắn sẵn nút BẬT bơm, có nút Xem chi tiết và Tắt bơm.
        z_kb = alert_keyboard("gh01", "z1")
        z_cbs = [b["callback_data"] for row in z_kb["inline_keyboard"] for b in row]
        self.assertIn("cmd:zone:gh01:z1", z_cbs)
        self.assertIn("pmp:ask:gh01:z1:off:0", z_cbs)
        self.assertFalse(any(":on:" in cb for cb in z_cbs))

        # Mã sai -> None.
        self.assertIsNone(alert_keyboard("bad", "z1"))
        self.assertIsNone(alert_keyboard("gh01", "bad"))

    def test_parse_bot_command_handles_group_suffix(self):
        self.assertEqual(parse_bot_command("/status@SmartWaterBot gh01", "SmartWaterBot"), ("/status", ["gh01"]))
        self.assertEqual(parse_bot_command("/zone@smartwaterbot gh01 z1", "@SmartWaterBot"), ("/zone", ["gh01", "z1"]))
        self.assertIsNone(parse_bot_command("/status@OtherBot gh01", "SmartWaterBot"))
        self.assertEqual(parse_bot_command("/alerts gh01", "SmartWaterBot"), ("/alerts", ["gh01"]))
        self.assertIsNone(parse_bot_command("hello", "SmartWaterBot"))


class TelegramBotRunnerTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.redis = FakeRedis(clock=lambda: self.clock().timestamp())
        self.redis.sets["gh:gh01:active_zones"] = {"z1"}
        self.redis.hashes["gh:gh01:z:z1:latest:temperature"] = {"event_time": "2026-12-21T01:59:55.000Z"}
        self.redis.hashes["gh:gh01:z:z1:actuator:pump:state"] = {"state": "off", "event_time": "2026-12-21T01:59:00.000Z"}
        self.redis.hashes["pipeline:metrics:latest"] = {
            "updated_at": "2026-12-21T01:59:55.000Z",
            "ingest_rate_1m": "16.7",
            "processing_rate_1m": "300.0",
            "p50_latency_ms": "900",
            "p95_latency_ms": "1500",
            "latency_samples": "50",
            "spark_lag_events": "0",
            "total_ingested": "100",
            "total_valid": "99",
            "total_invalid": "1",
        }
        self.factory = FakeFactory(self.redis, self.clock)
        self.factory.daily_repo.stats[("gh01", "temperature")] = [
            {
                "day": "2026-12-21",
                "zone_id": "z1",
                "avg": 25.0,
                "min": 22.0,
                "max": 28.0,
                "count": 100,
                "expected_count": 17280,
                "completeness": 100 / 17280,
                "is_partial": True,
            }
        ]
        self.accounts = {
            "u-manager": {"isActive": True, "role": "manager"},
            "u-manager-2": {"isActive": True, "role": "manager"},
            "u-user": {"isActive": True, "role": "user"},
            "u-locked": {"isActive": False, "role": "admin"},
        }
        self.access = TelegramAccessChecker(
            user_map={"101": "u-manager", "102": "u-manager-2", "103": "u-user", "104": "u-locked"},
            auth_lookup=lambda app_id: self.accounts.get(app_id),
        )
        self.settings_state = {"enabled": True, "chat_id": "-1001"}
        self.client = FakeTelegramClient()

    def make_runner(self, client=None, worker_id=None, **extra):
        return TelegramBotRunner(
            client=client or self.client,
            redis=self.redis,
            factory=self.factory,
            settings=lambda: dict(self.settings_state),
            access_checker=self.access,
            bot_username="SmartWaterBot",
            poll_timeout_s=1,
            lease_ttl_s=5.0,
            lease_renew_interval_s=1.0,
            lease_retry_s=0.03,
            disabled_poll_s=0.03,
            feedback_poll_interval_s=0.02,
            feedback_wait_s=0.5,
            worker_id=worker_id,
            clock=self.clock,
            **extra,
        )

    def msg_update(self, update_id, text, user_id=101, chat_id=-1001, age_s=0):
        return {
            "update_id": update_id,
            "message": {
                "chat": {"id": chat_id},
                "from": {"id": user_id, "is_bot": False},
                "date": int((self.clock() - timedelta(seconds=age_s)).timestamp()),
                "text": text,
            },
        }

    def cb_update(self, update_id, cb_id, data, user_id=101, chat_id=-1001):
        return {
            "update_id": update_id,
            "callback_query": {
                "id": cb_id,
                "from": {"id": user_id, "is_bot": False},
                "message": {"chat": {"id": chat_id}, "date": int((self.clock() - timedelta(hours=2)).timestamp())},
                "data": data,
            },
        }

    def _extract_confirm_nonce(self):
        for msg in reversed(self.client.sent):
            markup = msg.get("reply_markup") or {}
            for row in markup.get("inline_keyboard", []):
                for btn in row:
                    cb = btn.get("callback_data", "")
                    if cb.startswith("pmp:ok:"):
                        return cb[len("pmp:ok:"):]
        return None

    def test_all_five_commands_and_group_suffix(self):
        runner = self.make_runner(worker_id="w1")
        runner._acquire_lease()
        try:
            updates = [
                self.msg_update(1, "/status@SmartWaterBot gh01"),
                self.msg_update(2, "/zone@SmartWaterBot gh01 z1"),
                self.msg_update(3, "/alerts gh01"),
                self.msg_update(4, "/pipeline"),
                self.msg_update(5, "/report gh01"),
                self.msg_update(6, "/status@OtherBot gh01"),
            ]
            for u in updates:
                runner._process_update(u, "-1001")
        finally:
            runner._release_lease()

        texts = [m["text"] for m in self.client.sent]
        self.assertEqual(len(texts), 5)
        self.assertIn("Trạng thái nhà kính", texts[0])
        self.assertIn("Chi tiết gh01/z1", texts[1])
        self.assertIn("Cảnh báo đang mở", texts[2])
        self.assertIn("Pipeline Spark", texts[3])
        self.assertIn("Báo cáo ngày 2026-12-21", texts[4])
        self.assertEqual(self.redis.get(OFFSET_KEY), "7")

    def test_rejects_wrong_chat_locked_account_stale_and_duplicate_updates(self):
        runner = self.make_runner(worker_id="w1")
        runner._acquire_lease()
        try:
            runner._process_update(self.msg_update(10, "/status", user_id=101, chat_id=-9999), "-1001")
            runner._process_update(self.msg_update(11, "/status", user_id=104, chat_id=-1001), "-1001")
            runner._process_update(self.msg_update(12, "/status", user_id=101, chat_id=-1001, age_s=300), "-1001")
            # Lặp lại update_id cũ.
            runner._process_update(self.msg_update(12, "/status", user_id=101, chat_id=-1001, age_s=0), "-1001")
            runner._process_update(self.msg_update(9, "/status", user_id=101, chat_id=-1001, age_s=0), "-1001")
        finally:
            runner._release_lease()

        # Chỉ có 1 tin từ chối tài khoản bị khóa; không tin nào từ wrong_chat/stale/duplicate.
        self.assertEqual(len(self.client.sent), 1)
        self.assertIn("bị khóa", self.client.sent[0]["text"])
        self.assertEqual(self.factory.pump_service.calls, [])

    def private_update(self, update_id, text, user_id=555, chat_type="private", chat_id=None, is_bot=False):
        return {
            "update_id": update_id,
            "message": {
                "chat": {"id": user_id if chat_id is None else chat_id, "type": chat_type},
                "from": {"id": user_id, "is_bot": is_bot},
                "date": int(self.clock().timestamp()),
                "text": text,
            },
        }

    def test_unlinked_private_start_gets_link_guide_once_per_minute(self):
        runner = self.make_runner(worker_id="w1")
        runner._acquire_lease()
        try:
            runner._process_update(self.private_update(20, "/start"), "-1001")
            runner._process_update(self.private_update(21, "/help@SmartWaterBot"), "-1001")  # trong 60 s: không gửi lại
            runner._process_update(self.private_update(22, "/status"), "-1001")  # lệnh khác: vẫn im lặng
            runner._process_update(self.private_update(23, "/start", user_id=556), "-1001")  # chat riêng khác
            self.clock.advance(61)
            runner._process_update(self.private_update(24, "/help"), "-1001")
        finally:
            runner._release_lease()

        sent = [(m["chat_id"], m["text"]) for m in self.client.sent]
        self.assertEqual([chat for chat, _ in sent], ["555", "556", "555"])
        for _, text in sent:
            self.assertIn("chưa liên kết", text)
            self.assertIn("/link <MÃ>", text)
            self.assertIn("Tạo mã liên kết", text)
        self.assertEqual(self.factory.pump_service.calls, [])

    def test_link_guide_skips_groups_bots_channels_and_redis_errors(self):
        runner = self.make_runner(worker_id="w1")
        runner._acquire_lease()
        try:
            runner._process_update(self.private_update(30, "/start", user_id=557, chat_type="group", chat_id=-4242), "-1001")
            runner._process_update(self.private_update(31, "/start", user_id=558, chat_type="supergroup", chat_id=-1004242), "-1001")
            runner._process_update(self.private_update(32, "/start", user_id=559, is_bot=True), "-1001")
            channel_post = self.private_update(33, "/start", user_id=560)
            channel_post["message"]["sender_chat"] = {"id": -100777, "type": "channel"}
            runner._process_update(channel_post, "-1001")
            real_set = self.redis.set

            def failing_guide_set(key, *args, **kwargs):
                if key.startswith(LINK_GUIDE_PREFIX):
                    raise RuntimeError("redis down")
                return real_set(key, *args, **kwargs)

            with mock.patch.object(self.redis, "set", side_effect=failing_guide_set):
                runner._process_update(self.private_update(34, "/start", user_id=561), "-1001")
            runner._process_update(self.private_update(35, "/start", user_id=562), "-1001")  # Redis lành: có gửi
        finally:
            runner._release_lease()

        guides = [m["chat_id"] for m in self.client.sent if "chưa liên kết" in m["text"]]
        self.assertEqual(guides, ["562"])
        # Nhóm chưa liên kết vẫn im lặng; bot và tin dưới danh nghĩa kênh giữ lời từ chối ⛔ như trước.
        self.assertFalse(any(m["chat_id"] in ("-4242", "-1004242") for m in self.client.sent))
        others = {m["chat_id"]: m["text"] for m in self.client.sent if m["chat_id"] in ("559", "560")}
        self.assertIn("tài khoản bot", others["559"])
        self.assertIn("danh nghĩa kênh", others["560"])

    def test_pump_confirm_binding_wrong_user_expiry_double_click_and_final_feedback(self):
        runner = self.make_runner(worker_id="w1")
        runner._acquire_lease()
        try:
            # Bước 1: manager 101 chọn bật 1 phút.
            runner._process_update(self.cb_update(20, "cb-ask", "pmp:ask:gh01:z1:on:60", user_id=101), "-1001")
            nonce = self._extract_confirm_nonce()
            self.assertIsNotNone(nonce)

            # Người khác (manager 102) bấm Xác nhận -> bị từ chối và KHÔNG làm hỏng mã của 101.
            runner._process_update(self.cb_update(21, "cb-wrong-user", f"pmp:ok:{nonce}", user_id=102), "-1001")
            self.assertEqual(len(self.factory.pump_service.calls), 0)
            self.assertEqual(self.redis.hgetall(f"{CONFIRM_PREFIX}{nonce}").get("status"), "pending")

            # Manager 101 xác nhận lần 1 -> sinh đúng 1 lệnh với actor="user" và idempotency_key ổn định.
            runner._process_update(self.cb_update(22, "cb-ok-1", f"pmp:ok:{nonce}", user_id=101), "-1001")
            self.assertEqual(len(self.factory.pump_service.calls), 1)
            call = self.factory.pump_service.calls[0]
            self.assertEqual((call["gh"], call["zone"], call["action"], call["duration_s"], call["actor"]), ("gh01", "z1", "on", 60, "user"))
            self.assertEqual(call["idempotency_key"], f"tg-{nonce}")
            # Audit Log: kênh Telegram và tài khoản ứng dụng đã ánh xạ của người xác nhận, không phải ID Telegram.
            self.assertEqual((call["audit_source"], call["audit_user_id"]), ("telegram", "u-manager"))
            # Đúng các tham số mà PumpCommandService.send thật nhận (fake không được lệch chữ ký hàm thật).
            inspect.signature(PumpCommandService.send).bind(
                None, call["gh"], call["zone"], call["action"], call["duration_s"], actor=call["actor"],
                idempotency_key=call["idempotency_key"], audit_source=call["audit_source"],
                audit_user_id=call["audit_user_id"])

            # Bấm xác nhận lần 2 (update_id mới) -> vẫn chỉ 1 lệnh duy nhất.
            runner._process_update(self.cb_update(23, "cb-ok-2", f"pmp:ok:{nonce}", user_id=101), "-1001")
            self.assertEqual(len(self.factory.pump_service.calls), 1)

            # Vòng polling không bị chặn; watcher báo kết quả cuối khi thiết bị phản hồi.
            self.factory.reader.commands["cmd-1"]["status"] = "applied"
            ok = wait_until(lambda: any("Đã thực hiện" in m["text"] for m in self.client.sent))
            self.assertTrue(ok)
            runner.join(timeout=1.0)
        finally:
            runner.stop()
            runner._release_lease()

        # Kiểm tra xác nhận quá hạn (> 60s).
        runner2 = self.make_runner(worker_id="w2")
        runner2._acquire_lease()
        try:
            runner2._process_update(self.cb_update(30, "cb-ask-exp", "pmp:ask:gh01:z1:off:0", user_id=101), "-1001")
            nonce2 = self._extract_confirm_nonce()
            self.clock.advance(61)
            runner2._process_update(self.cb_update(31, "cb-ok-exp", f"pmp:ok:{nonce2}", user_id=101), "-1001")
            self.assertEqual(len(self.factory.pump_service.calls), 1)
            self.assertTrue(any("quá hạn" in a["text"] or "hết hạn" in a["text"] for a in self.client.answers))
        finally:
            runner2._release_lease()

    def test_revoked_permission_and_leak_alert_between_ask_and_confirm(self):
        runner = self.make_runner(worker_id="w1")
        runner._acquire_lease()
        try:
            # Mất quyền giữa hai lần bấm.
            runner._process_update(self.cb_update(40, "cb-a1", "pmp:ask:gh01:z1:on:300", user_id=101), "-1001")
            nonce = self._extract_confirm_nonce()
            self.accounts["u-manager"] = {"isActive": True, "role": "user"}
            runner._process_update(self.cb_update(41, "cb-c1", f"pmp:ok:{nonce}", user_id=101), "-1001")
            self.assertEqual(self.factory.pump_service.calls, [])

            # Khôi phục quyền, nhưng có cảnh báo rò rỉ xuất hiện lúc xác nhận -> chặn bật bơm.
            self.accounts["u-manager"] = {"isActive": True, "role": "manager"}
            runner._process_update(self.cb_update(42, "cb-a2", "pmp:ask:gh01:z1:on:60", user_id=101), "-1001")
            nonce2 = self._extract_confirm_nonce()
            self.factory.alerts_repo.items = [{"rule": "leak", "zone_id": "z1", "sensor_type": "water_flow", "severity": "critical", "resolved": False}]
            runner._process_update(self.cb_update(43, "cb-c2", f"pmp:ok:{nonce2}", user_id=101), "-1001")
            self.assertEqual(self.factory.pump_service.calls, [])
            self.assertTrue(any("Đã chặn lệnh bật bơm" in m["text"] for m in self.client.sent))

            # Tắt bơm vẫn được phép khi có cảnh báo rò rỉ.
            runner._process_update(self.cb_update(44, "cb-a3", "pmp:ask:gh01:z1:off:0", user_id=101), "-1001")
            nonce3 = self._extract_confirm_nonce()
            runner._process_update(self.cb_update(45, "cb-c3", f"pmp:ok:{nonce3}", user_id=101), "-1001")
            self.assertEqual(len(self.factory.pump_service.calls), 1)
            self.assertEqual(self.factory.pump_service.calls[0]["action"], "off")
            self.factory.reader.commands["cmd-1"].update(status="rejected", reason="local_controller")
            self.assertTrue(wait_until(lambda: any("Bị từ chối" in m["text"] for m in self.client.sent)))
        finally:
            runner.stop()
            runner._release_lease()

    def test_lease_transfer_between_two_workers_and_disable_stops_polling(self):
        client1 = FakeTelegramClient()
        client2 = FakeTelegramClient()
        w1 = self.make_runner(client=client1, worker_id="worker-1")
        w2 = self.make_runner(client=client2, worker_id="worker-2")

        client1.enqueue(self.msg_update(100, "/pipeline"))
        w1.start()
        self.assertTrue(wait_until(lambda: len(client1.sent) == 1))

        # Trong lúc worker-1 giữ lease, worker-2 không được gọi get_updates.
        w2.start()
        time.sleep(0.12)
        self.assertEqual(len(client2.poll_calls), 0)
        self.assertEqual(self.redis.get(LEASE_KEY), "worker-1")

        # Dừng worker-1 -> lease được giải phóng, worker-2 nhận lease và tiếp tục từ offset 101.
        w1.stop()
        w1.join(timeout=2.0)
        self.assertTrue(wait_until(lambda: self.redis.get(LEASE_KEY) == "worker-2"))
        client2.enqueue(self.msg_update(101, "/pipeline"))
        self.assertTrue(wait_until(lambda: len(client2.sent) == 1))
        self.assertEqual(client2.poll_calls[0][0], 101)

        # Tắt tính năng -> dừng poll và nhả lease.
        self.settings_state["enabled"] = False
        self.assertTrue(wait_until(lambda: self.redis.get(LEASE_KEY) is None))
        polls_before = len(client2.poll_calls)
        time.sleep(0.12)
        self.assertEqual(len(client2.poll_calls), polls_before)

        w2.stop()
        w2.join(timeout=2.0)

    def test_lease_hijacked_stops_worker_without_deleting_new_owner(self):
        client = FakeTelegramClient()
        w1 = self.make_runner(client=client, worker_id="worker-1")
        w1.start()
        self.assertTrue(wait_until(lambda: self.redis.get(LEASE_KEY) == "worker-1"))
        # Worker khác chiếm lease (giả lập lease của worker-1 hết hạn/bị ghi đè).
        self.redis.set(LEASE_KEY, "worker-2", px=10000)
        self.assertTrue(wait_until(lambda: not w1._has_lease))
        polls_after_loss = len(client.poll_calls)
        time.sleep(0.1)
        self.assertEqual(len(client.poll_calls), polls_after_loss)
        self.assertEqual(self.redis.get(LEASE_KEY), "worker-2")
        w1.stop()
        w1.join(timeout=2.0)
        # Khi worker-1 dừng vẫn không xóa lease của worker-2.
        self.assertEqual(self.redis.get(LEASE_KEY), "worker-2")

    def test_cancel_binding_query_callbacks_and_all_terminal_statuses(self):
        runner = self.make_runner(worker_id="w1")
        runner._acquire_lease()
        try:
            # Query callback dùng lại hàm tra cứu và phản hồi callback.
            for idx, cb in enumerate(("cmd:status:gh01", "cmd:zone:gh01:z1", "cmd:alerts:gh01", "cmd:pipeline", "cmd:report:gh01"), start=50):
                runner._process_update(self.cb_update(idx, f"q-{idx}", cb, user_id=101), "-1001")
            self.assertEqual(len(self.client.sent), 5)
            self.assertEqual(len(self.client.answers), 5)

            # Callback trùng update_id không gửi thêm tin nhưng vẫn answer callback.
            runner._process_update(self.cb_update(50, "q-dup", "pmp:ask:gh01:z1:off:0", user_id=101), "-1001")
            self.assertEqual(len(self.client.sent), 5)
            self.assertEqual(len(self.client.answers), 6)

            # Hủy sai người bị từ chối; hủy đúng người xóa mã xác nhận.
            runner._process_update(self.cb_update(60, "cb-ask", "pmp:ask:gh01:z1:off:0", user_id=101), "-1001")
            nonce = self._extract_confirm_nonce()
            runner._process_update(self.cb_update(61, "cb-cancel-wrong", f"pmp:no:{nonce}", user_id=102), "-1001")
            self.assertEqual(self.redis.hgetall(f"{CONFIRM_PREFIX}{nonce}").get("status"), "pending")
            runner._process_update(self.cb_update(62, "cb-cancel-ok", f"pmp:no:{nonce}", user_id=101), "-1001")
            self.assertEqual(self.redis.hgetall(f"{CONFIRM_PREFIX}{nonce}"), {})
            runner._process_update(self.cb_update(63, "cb-ok-after-cancel", f"pmp:ok:{nonce}", user_id=101), "-1001")
            self.assertEqual(self.factory.pump_service.calls, [])

            # Kiểm tra các trạng thái kết thúc expired và failed từ thiết bị.
            for idx, (status, reason, marker) in enumerate(
                (("expired", None, "Đã hết hạn"), ("failed", "no_result", "Thất bại")),
                start=1,
            ):
                base_uid = 70 + idx * 10
                runner._process_update(self.cb_update(base_uid, f"a-{idx}", "pmp:ask:gh01:z1:off:0", user_id=101), "-1001")
                n = self._extract_confirm_nonce()
                runner._process_update(self.cb_update(base_uid + 1, f"o-{idx}", f"pmp:ok:{n}", user_id=101), "-1001")
                cmd_id = f"cmd-{idx}"
                self.factory.reader.commands[cmd_id].update(status=status, reason=reason)
                self.assertTrue(wait_until(lambda m=marker: any(m in msg["text"] for msg in self.client.sent)))
        finally:
            runner.stop()
            runner.join(timeout=1.0)
            runner._release_lease()

    def test_poll_error_with_retry_after_recovers_without_advancing_offset(self):
        class FakeTelegramError(RuntimeError):
            retry_after_s = 0.05
            retryable = True

        client = FakeTelegramClient()
        client.poll_error = FakeTelegramError("rate limited (redacted)")
        client.enqueue(self.msg_update(200, "/pipeline"))
        w = self.make_runner(client=client, worker_id="w-retry")
        w.start()
        try:
            self.assertTrue(wait_until(lambda: len(client.sent) == 1))
            self.assertEqual(self.redis.get(OFFSET_KEY), "201")
        finally:
            w.stop()
            w.join(timeout=2.0)

    def test_rejects_user_role_pump_attempt_and_ignores_fake_telegram_role(self):
        runner = self.make_runner(worker_id="w-rbac")
        runner._acquire_lease()
        try:
            update = self.cb_update(300, "cb-user", "pmp:ask:gh01:z1:on:60", user_id=103)
            update["callback_query"]["from"]["role"] = "admin"
            runner._process_update(update, "-1001")
            self.assertEqual(self.factory.pump_service.calls, [])
            self.assertIn("quyền xem", self.client.answers[-1]["text"])
        finally:
            runner._release_lease()


if __name__ == "__main__":
    unittest.main()
