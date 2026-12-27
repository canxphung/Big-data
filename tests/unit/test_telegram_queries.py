"""Unit test cho telegram_queries.py: đủ 5 lệnh tra cứu, thiếu số đo và đánh giá an toàn bơm."""
import json
import pathlib
import sys
import unittest
from datetime import date, datetime, timedelta, timezone

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / "services" / "core-operations"
sys.path.insert(0, str(CORE_PATH))

from src.adapters.telegram_queries import (  # noqa: E402
    SENSORS,
    evaluate_pump_safety,
    format_command_result,
    query_alerts,
    query_pipeline,
    query_report,
    query_status,
    query_zone,
)
from src.core.ports import DependencyUnavailable, SensorPoint  # noqa: E402

NOW = datetime(2026, 12, 21, 2, 0, 0, tzinfo=timezone.utc)  # 09:00 Asia/Ho_Chi_Minh


class FakePipe:
    def __init__(self, redis):
        self._redis = redis
        self._ops = []

    def hget(self, key, field):
        self._ops.append((key, field))
        return self

    def execute(self):
        return [self._redis.hashes.get(k, {}).get(f) for k, f in self._ops]


class FakeRedis:
    def __init__(self):
        self.sets = {}
        self.hashes = {}

    def scan_iter(self, match="*", count=None):
        if match == "gh:*:active_zones":
            return [k for k in self.sets if k.startswith("gh:") and k.endswith(":active_zones")]
        return []

    def smembers(self, key):
        return set(self.sets.get(key, set()))

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def pipeline(self, transaction=False):
        return FakePipe(self)


class FakeTimeSeriesRepo:
    def __init__(self, points):
        self.points = points

    def get_latest(self, gh, zone, sensor):
        if sensor == "water_level":
            return self.points.get((gh, None, sensor))
        return self.points.get((gh, zone, sensor))


class FakeAlertsRepo:
    def __init__(self, items=None, error=None):
        self.items = items or []
        self.error = error
        self.calls = []

    def query(self, gh, start, end, severity=None, rule=None, status="all", limit=100, cursor=None):
        self.calls.append((gh, start, end, status, limit))
        if self.error:
            raise self.error
        return list(self.items), None


class FakeDailyStatsRepo:
    def __init__(self, by_sensor=None, error=None):
        self.by_sensor = by_sensor or {}
        self.error = error
        self.calls = []

    def query(self, gh, sensor, from_day, to_day, zone_id=None):
        self.calls.append((gh, sensor, from_day, to_day, zone_id))
        if self.error:
            raise self.error
        return list(self.by_sensor.get((gh, sensor), []))


class FakeReader:
    def __init__(self, redis, controls=None):
        self.redis = redis
        self.controls = controls or {}

    def control(self, gh, zone):
        return self.controls.get((gh, zone))


class FakeFactory:
    def __init__(self, redis, ts_repo, alerts_repo, daily_repo, reader):
        self._redis = redis
        self._ts_repo = ts_repo
        self._alerts_repo = alerts_repo
        self._daily_repo = daily_repo
        self._reader = reader

    def create_redis_client(self):
        return type("Wrap", (), {"redis": self._redis})()

    def create_time_series_repository(self):
        return self._ts_repo

    def create_alerts_repository(self):
        return self._alerts_repo

    def create_daily_stats_repository(self):
        return self._daily_repo

    def command_status_reader(self):
        return self._reader


def make_point(gh, zone, sensor, value, age_s=2, status="normal", quality="valid"):
    return SensorPoint(
        greenhouse_id=gh,
        zone_id=None if sensor == "water_level" else zone,
        sensor_type=sensor,
        value=value,
        unit=SENSORS[sensor]["unit"],
        event_time=NOW - timedelta(seconds=age_s),
        status=status,
        quality=quality,
        source="simulator",
    )


def healthy_points(gh="gh01", zone="z1"):
    pts = {(gh, None, "water_level"): make_point(gh, None, "water_level", 75.0, age_s=5)}
    for sensor, definition in SENSORS.items():
        if definition["scope"] == "zone":
            val = 0.0 if sensor == "water_flow" else 25.0
            pts[(gh, zone, sensor)] = make_point(gh, zone, sensor, val, age_s=2)
    return pts


def button_callbacks(markup):
    return [btn["callback_data"] for row in (markup or {}).get("inline_keyboard", []) for btn in row]


class TelegramQueriesTest(unittest.TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        self.redis.sets["gh:gh01:active_zones"] = {"z1", "z2"}
        self.redis.hashes["gh:gh01:z:z1:latest:temperature"] = {"event_time": (NOW - timedelta(seconds=3)).isoformat().replace("+00:00", "Z")}
        self.redis.hashes["gh:gh01:z:z2:latest:temperature"] = {"event_time": (NOW - timedelta(seconds=120)).isoformat().replace("+00:00", "Z")}
        self.redis.hashes["gh:gh01:z:z1:actuator:pump:state"] = {"state": "off", "event_time": "2026-12-21T01:58:00.000Z"}
        self.points = healthy_points("gh01", "z1")
        self.alerts_repo = FakeAlertsRepo()
        self.daily_repo = FakeDailyStatsRepo()
        self.reader = FakeReader(self.redis, {("gh01", "z1"): {"actor": "user", "action": "off", "until": "2026-12-21T02:15:00.000Z"}})
        self.factory = FakeFactory(self.redis, FakeTimeSeriesRepo(self.points), self.alerts_repo, self.daily_repo, self.reader)

    def test_status_lists_zones_staleness_pump_and_missing_readings(self):
        result = query_status(self.factory, gh="gh01", now=NOW)
        self.assertIn("gh01", result.text)
        self.assertIn("75%", result.text)
        self.assertIn("z1: hoạt động", result.text)
        self.assertIn("z2: cũ", result.text)
        self.assertIn("Bơm: TẮT", result.text)
        self.assertIn("cmd:status:gh01", button_callbacks(result.reply_markup))
        self.assertIn("cmd:zone:gh01:z1", button_callbacks(result.reply_markup))

        # Thiếu mực nước bồn: hiển thị "thiếu dữ liệu", không phải 0.
        del self.points[("gh01", None, "water_level")]
        missing = query_status(self.factory, now=NOW)
        self.assertIn("thiếu dữ liệu", missing.text)
        self.assertNotIn("Mực nước bồn: 0%", missing.text)

        self.assertIn("ghNN", query_status(self.factory, gh="bad").text)

    def test_zone_shows_all_sensors_and_blocks_on_buttons_when_unsafe(self):
        # Đủ quyền & an toàn -> có bật 1p, bật 5p, tắt và làm mới.
        safe = query_zone(self.factory, "gh01", "z1", can_control=True, now=NOW)
        cbs = button_callbacks(safe.reply_markup)
        self.assertIn("pmp:ask:gh01:z1:on:60", cbs)
        self.assertIn("pmp:ask:gh01:z1:on:300", cbs)
        self.assertIn("pmp:ask:gh01:z1:off:0", cbs)
        self.assertIn("cmd:zone:gh01:z1", cbs)

        # User chỉ xem -> không hiện nút bật/tắt bơm.
        viewer = query_zone(self.factory, "gh01", "z1", can_control=False, now=NOW)
        self.assertFalse(any(cb.startswith("pmp:") for cb in button_callbacks(viewer.reply_markup)))

        # Thiếu nhiệt độ -> hiện "thiếu dữ liệu", không đổi thành 0.
        del self.points[("gh01", "z1", "temperature")]
        missing_temp = query_zone(self.factory, "gh01", "z1", can_control=True, now=NOW)
        self.assertIn("Nhiệt độ không khí: thiếu dữ liệu", missing_temp.text)

        # Cảnh báo leak / pump_no_flow / device_silent -> KHÔNG gợi ý bật bơm.
        for rule in ("leak", "pump_no_flow", "device_silent"):
            self.alerts_repo.items = [{"rule": rule, "zone_id": "z1", "sensor_type": "water_flow", "severity": "critical", "resolved": False}]
            res = query_zone(self.factory, "gh01", "z1", can_control=True, now=NOW)
            cbs = button_callbacks(res.reply_markup)
            self.assertNotIn("pmp:ask:gh01:z1:on:60", cbs, rule)
            self.assertNotIn("pmp:ask:gh01:z1:on:300", cbs, rule)
            self.assertIn("pmp:ask:gh01:z1:off:0", cbs, rule)

    def test_evaluate_pump_safety_blocks_unreliable_telemetry_and_alerts_failure(self):
        readings = {
            "water_level": {"value": 60.0, "quality": "valid", "is_stale": False, "status": "normal", "age_s": 5},
            "water_flow": {"value": 0.0, "quality": "valid", "is_stale": False, "status": "normal", "age_s": 2},
        }
        self.assertTrue(evaluate_pump_safety("gh01", "z1", readings, []).allow_on)
        self.assertFalse(evaluate_pump_safety("gh01", "z1", readings, [], alerts_error="cassandra down").allow_on)

        # Tín hiệu flow cũ hoặc invalid.
        stale = dict(readings, water_flow={"value": 0.0, "quality": "valid", "is_stale": True, "status": "normal", "age_s": 40})
        self.assertFalse(evaluate_pump_safety("gh01", "z1", stale, []).allow_on)
        invalid = dict(readings, water_level={"value": 60.0, "quality": "invalid", "is_stale": False, "status": "normal", "age_s": 2})
        self.assertFalse(evaluate_pump_safety("gh01", "z1", invalid, []).allow_on)
        # Bồn nước cạn nghiêm trọng hoặc thiếu.
        empty = dict(readings, water_level={"value": 10.0, "quality": "valid", "is_stale": False, "status": "critical", "age_s": 2})
        self.assertFalse(evaluate_pump_safety("gh01", "z1", empty, []).allow_on)
        missing = dict(readings, water_flow=None)
        self.assertFalse(evaluate_pump_safety("gh01", "z1", missing, []).allow_on)

        # Cảnh báo toàn nhà kính về rò rỉ chặn bật bơm; cảnh báo ở zone khác không chặn z1.
        self.assertFalse(evaluate_pump_safety("gh01", "z1", readings, [{"rule": "leak", "zone_id": None, "resolved": False}]).allow_on)
        self.assertTrue(evaluate_pump_safety("gh01", "z1", readings, [{"rule": "leak", "zone_id": "z2", "resolved": False}]).allow_on)

    def test_alerts_formats_missing_values_and_omits_buttons_for_greenhouse_scope(self):
        self.alerts_repo.items = [
            {
                "alert_id": "a1",
                "zone_id": None,
                "sensor_type": "water_level",
                "rule": "device_silent",
                "severity": "critical",
                "value": None,
                "threshold": None,
                "started_at": "2026-12-21T01:55:00.000Z",
                "resolved": False,
            },
            {
                "alert_id": "a2",
                "zone_id": "z1",
                "sensor_type": "water_flow",
                "rule": "leak",
                "severity": "critical",
                "value": 3.2,
                "threshold": 0.5,
                "started_at": "2026-12-21T01:56:00.000Z",
                "resolved": False,
            },
            {
                "alert_id": "a3",
                "zone_id": "z2",
                "sensor_type": "temperature",
                "rule": "threshold",
                "severity": "warning",
                "value": 38.0,
                "threshold": 35.0,
                "started_at": "2026-12-21T01:50:00.000Z",
                "resolved": True,
            },
        ]
        res = query_alerts(self.factory, gh="gh01", now=NOW)
        self.assertIn("gh01 (toàn nhà kính)", res.text)
        self.assertIn("Giá trị: thiếu", res.text)
        self.assertIn("Rò rỉ nước", res.text)
        self.assertNotIn("38 °C", res.text)  # cảnh báo resolved bị loại
        cbs = button_callbacks(res.reply_markup)
        self.assertIn("cmd:zone:gh01:z1", cbs)
        self.assertIn("cmd:alerts:gh01", cbs)
        self.assertFalse(any(cb.startswith("pmp:") for cb in cbs))

        # Lỗi Cassandra trả thông báo rõ ràng.
        self.alerts_repo.error = DependencyUnavailable("no cassandra")
        err = query_alerts(self.factory, gh="gh01", now=NOW)
        self.assertIn("Cassandra chưa sẵn sàng", err.text)

    def test_pipeline_reports_ok_stale_missing_and_unavailable(self):
        unavail = query_pipeline(self.factory, now=NOW)
        self.assertIn("unavailable", unavail.text)

        self.redis.hashes["pipeline:metrics:latest"] = {
            "updated_at": "2026-12-21T01:59:50.000Z",
            "ingest_rate_1m": "16.7",
            "processing_rate_1m": "320.0",
            "p50_latency_ms": "1200",
            "p95_latency_ms": "",
            "p95_ingest_latency_ms": "",
            "latency_samples": "900",
            "spark_lag_events": "0",
            "total_ingested": "5000",
            "total_valid": "4990",
            "total_invalid": "10",
            "queries": json.dumps([{"name": "q5_serving", "offsets_behind": 0, "batch_duration_ms": 420}]),
        }
        ok = query_pipeline(self.factory, now=NOW)
        self.assertIn("ổn định (ok)", ok.text)
        self.assertIn("16.7 msg/s", ok.text)
        self.assertIn("320 msg/s", ok.text)
        self.assertIn("1200 ms / thiếu", ok.text)
        self.assertIn("lag): 0", ok.text)
        self.assertIn("5000 (hợp lệ: 4990, lỗi: 10)", ok.text)
        self.assertIn("lag=0, batch=420 ms", ok.text)
        self.assertIn("q5_serving", ok.text)

        stale = query_pipeline(self.factory, now=NOW + timedelta(seconds=90))
        self.assertIn("dữ liệu cũ (stale", stale.text)

    def test_report_uses_greenhouse_timezone_and_marks_partial_and_missing(self):
        # 2026-12-20 20:00 UTC = 2026-12-21 03:00 Asia/Ho_Chi_Minh!
        late_utc = datetime(2026, 12, 20, 20, 0, 0, tzinfo=timezone.utc)
        self.daily_repo.by_sensor[("gh01", "temperature")] = [
            {
                "day": "2026-12-21",
                "zone_id": "z1",
                "avg": 26.5,
                "min": 21.0,
                "max": 31.2,
                "count": 200,
                "expected_count": 17280,
                "completeness": 200 / 17280,
                "is_partial": True,
                "computed_at": "2026-12-20T19:55:00.000Z",
            }
        ]
        self.daily_repo.by_sensor[("gh01", "water_level")] = [
            {
                "day": "2026-12-21",
                "zone_id": None,
                "avg": None,
                "min": None,
                "max": None,
                "count": 0,
                "expected_count": 8640,
                "completeness": None,
                "is_partial": True,
                "computed_at": "2026-12-20T19:55:00.000Z",
            }
        ]
        res = query_report(self.factory, gh="gh01", now=late_utc)
        self.assertIn("2026-12-21 (Asia/Ho_Chi_Minh)", res.text)
        self.assertIn("số tạm", res.text)
        self.assertIn("SỐ TẠM", res.text)
        self.assertIn("toàn nhà kính: TB thiếu | thiếu", res.text)
        self.assertIn("Cảm biến thiếu dữ liệu ngày này:", res.text)
        self.assertTrue(all(call[2] == date(2026, 12, 21) and call[3] == date(2026, 12, 21) for call in self.daily_repo.calls))

    def test_format_command_result_distinguishes_all_five_statuses(self):
        cases = [
            ("pending", None, "Đang chờ thiết bị xác nhận"),
            ("applied", None, "Đã thực hiện"),
            ("rejected", "local_controller", "Bị từ chối"),
            ("expired", None, "Đã hết hạn"),
            ("failed", "no_result", "Thất bại"),
        ]
        for status, reason, expected in cases:
            text = format_command_result(
                {"greenhouse_id": "gh01", "zone_id": "z1", "action": "on", "duration_s": 60, "status": status, "reason": reason},
                command_id="cmd-1",
            )
            self.assertIn(expected, text)
            if reason == "local_controller":
                self.assertIn("bộ điều khiển cục bộ từ chối", text)
            if reason == "no_result":
                self.assertIn("không nhận được phản hồi", text)


if __name__ == "__main__":
    unittest.main()
