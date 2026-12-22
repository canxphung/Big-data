"""End-to-end FastAPI TestClient tests against real GreenhouseAIService + SQLite + Fake CoreOps."""
from datetime import datetime, timedelta, timezone
import os
import sys
import tempfile
import unittest
from fastapi.testclient import TestClient

AI_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if AI_ROOT not in sys.path:
    sys.path.insert(0, AI_ROOT)

from src.api.app import app  # noqa: E402
from src.api.dependencies import get_greenhouse_service, reset_greenhouse_service  # noqa: E402
from src.core.catalog import get_all_sensor_types, get_sensors_by_type  # noqa: E402
from src.database import init_db, reconfigure_engine  # noqa: E402


class FakeCoreOpsIntegration:
    """In-memory deterministic Big Data pipeline stub for E2E tests."""

    def __init__(self):
        self.water_level_by_gh = {"gh01": 72.0, "gh02": 10.0, "gh03": None}
        self.zone_values = {
            ("gh01", "z1"): {
                "temperature": 29.0, "humidity": 55.0, "light": 4200.0, "soil_moisture": 24.0,
                "co2": 650.0, "soil_temperature": 23.0, "soil_ph": 5.2, "soil_ec": 3.4,
                "water_flow": 0.0,
            },
            ("gh01", "z2"): {
                "temperature": 27.0, "humidity": 62.0, "light": 3800.0, "soil_moisture": 65.0,
                "co2": 610.0, "soil_temperature": 22.0, "soil_ph": 6.4, "soil_ec": 1.9,
                "water_flow": 0.0,
            },
            ("gh01", "z3"): {
                "temperature": 28.0, "humidity": 60.0, "light": 3900.0, "soil_moisture": 28.0,
                "co2": 620.0, "soil_temperature": 22.5, "soil_ph": 6.5, "soil_ec": 2.0,
                "water_flow": 0.0,
            },
            ("gh01", "z4"): {
                "temperature": 26.5, "humidity": 64.0, "light": 3600.0, "soil_moisture": 70.0,
                "co2": 600.0, "soil_temperature": 21.5, "soil_ph": 6.3, "soil_ec": 1.8,
                "water_flow": 0.0,
            },
            ("gh02", "z1"): {
                "temperature": 31.0, "humidity": 48.0, "light": 5000.0, "soil_moisture": 20.0,
                "co2": 700.0, "soil_temperature": 24.0, "soil_ph": 6.2, "soil_ec": 2.1,
                "water_flow": 0.0,
            },
        }
        self.alerts = [
            {
                "alert_id": "a-1",
                "started_at": "2026-12-21T05:00:00.000Z",
                "zone_id": "z1",
                "sensor_type": "water_flow",
                "rule": "leak",
                "severity": "warning",
                "message": "Rò rỉ nhẹ khi bơm tắt",
                "resolved": False,
            }
        ]
        self.sent_payloads = []
        self.now = datetime(2026, 12, 21, 6, 0, 0, tzinfo=timezone.utc)

    async def close(self):
        return None

    async def get_zones(self, auth_header=None):
        return {
            "greenhouses": [
                {
                    "greenhouse_id": "gh01",
                    "water_level": {"value": 72.0, "unit": "%", "status": "normal", "is_stale": False, "event_time": self.now.isoformat()},
                    "zones": [
                        {"zone_id": f"z{i}", "last_seen": self.now.isoformat(), "is_stale": False, "pump_state": "off", "pump_mode": "core" if i == 1 else "local"}
                        for i in range(1, 5)
                    ],
                }
            ],
            "stale_after_s": 15,
            "server_time": self.now.isoformat(),
        }

    async def get_zone_latest(self, gh="gh01", zone="z1", auth_header=None):
        sensors_meta = get_sensors_by_type()
        vals = dict(self.zone_values.get((gh, zone), {}))
        wl = self.water_level_by_gh.get(gh)
        if wl is not None and vals:
            vals["water_level"] = wl

        readings = {}
        flat = {}
        for s in get_all_sensor_types():
            v = vals.get(s)
            flat[s] = v
            if v is None:
                readings[s] = None
            else:
                readings[s] = {
                    "value": v,
                    "unit": sensors_meta[s]["unit"],
                    "status": "normal",
                    "quality": "valid",
                    "scope": sensors_meta[s]["scope"],
                    "event_time": self.now.isoformat(),
                    "age_s": 2.0,
                    "is_stale": False,
                    "source": "simulator",
                }
        has_data = any(v is not None for v in flat.values())
        zone_alerts = [a for a in self.alerts if gh == "gh01" and a.get("zone_id") in (zone, None)]
        return {
            "greenhouse_id": gh,
            "zone_id": zone,
            "has_data": has_data,
            "readings": readings,
            "pump": {"state": "off", "mode": "core" if (gh, zone) == ("gh01", "z1") else "local", "control": None},
            "active_alerts": zone_alerts,
            "flat_values": flat,
            **flat,
            "timestamp": self.now.isoformat() if has_data else None,
        }

    async def get_alerts(self, gh, status="all", start_dt=None, end_dt=None, limit=200, auth_header=None):
        return list(self.alerts) if gh == "gh01" else []

    async def get_daily_stats(self, gh, sensor_type, zone=None, days=7, from_day=None, to_day=None, auth_header=None):
        if gh != "gh01":
            return []
        base = {"soil_moisture": 42.0, "temperature": 27.0, "humidity": 60.0, "light": 4000.0, "water_level": 72.0}.get(sensor_type, 10.0)
        return [
            {
                "day": "2026-12-20",
                "zone_id": None if sensor_type == "water_level" else zone,
                "min": base - 3,
                "max": base + 3,
                "avg": base,
                "p95": base + 2.5,
                "completeness": 0.99,
                "pct_in_range": 95.0,
                "count": 100,
            },
            {
                "day": "2026-12-21",
                "zone_id": None if sensor_type == "water_level" else zone,
                "min": base - 2,
                "max": base + 4,
                "avg": base + 1,
                "p95": base + 3.0,
                "completeness": 0.98,
                "pct_in_range": 96.0,
                "count": 90,
            },
        ]

    async def get_aggregates(self, gh, sensor_type, start_dt, end_dt, zone=None, max_items=4000, auth_header=None):
        if gh != "gh01":
            return []
        # Create 6 deterministic 1-minute buckets with genuine linear relationships
        items = []
        for i in range(6):
            ts = (self.now - timedelta(minutes=(5 - i) * 15)).isoformat().replace("+00:00", "Z")
            if sensor_type == "soil_moisture":
                val = 36.0 - i * 2.0  # decreasing -8%/h -> 36, 34, 32, 30, 28, 26
            elif sensor_type == "temperature":
                val = 25.0 + i * 1.5  # inverse correlation with soil_moisture (r = -1.0)
            elif sensor_type == "humidity":
                val = 65.0 - i * 2.0  # positive correlation with soil_moisture (r = +1.0)
            elif sensor_type == "water_level":
                val = 75.0 - i * 0.5
            else:
                val = 10.0 + i * 0.5
            items.append({"window_start": ts, "avg": val, "min": val - 0.5, "max": val + 0.5, "count": 6})
        return items

    async def get_readings(self, gh, sensor_type, start_dt, end_dt, zone=None, limit=1000, auth_header=None):
        return []

    async def fetch_sensor_data(self, gh="gh01", zone="z1", hours_back=24, **kwargs):
        return [{"timestamp": self.now.isoformat(), "soil_moisture": 24.0, "temperature": 29.0, "humidity": 55.0}]

    async def get_irrigation_history(self, gh="gh01", zone=None, days_back=14, **kwargs):
        if gh != "gh01":
            return []
        return [
            {
                "start_time": "2026-12-20T06:00:00Z",
                "duration_minutes": 8,
                "soil_moisture_before": 28.0,
                "soil_moisture_after": 54.0,
            }
        ]

    async def send_recommendation(self, recommendation_data, priority="normal", auth_header=None):
        self.sent_payloads.append((recommendation_data, priority, auth_header))
        return {
            "success": True,
            "accepted": True,
            "action_taken": "immediate_irrigation" if priority == "high" else "queued",
            "command_ids": ["cmd-e2e-1"],
        }


class ApiE2ETest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.prev_model_dir = os.environ.get("MODEL_STORAGE_PATH")
        self.prev_cache_dir = os.environ.get("CACHE_STORAGE_PATH")
        os.environ["MODEL_STORAGE_PATH"] = os.path.join(self.tmpdir.name, "models")
        os.environ["CACHE_STORAGE_PATH"] = os.path.join(self.tmpdir.name, "cache")
        reconfigure_engine(f"sqlite:///{os.path.join(self.tmpdir.name, 'e2e.db')}")
        init_db()
        reset_greenhouse_service()

        svc = get_greenhouse_service()
        self.fake_core = FakeCoreOpsIntegration()
        svc.core_ops_integration = self.fake_core
        self.client_cm = TestClient(app)
        self.client = self.client_cm.__enter__()

    def tearDown(self):
        self.client_cm.__exit__(None, None, None)
        reset_greenhouse_service()
        if self.prev_model_dir is None:
            os.environ.pop("MODEL_STORAGE_PATH", None)
        else:
            os.environ["MODEL_STORAGE_PATH"] = self.prev_model_dir
        if self.prev_cache_dir is None:
            os.environ.pop("CACHE_STORAGE_PATH", None)
        else:
            os.environ["CACHE_STORAGE_PATH"] = self.prev_cache_dir
        self.tmpdir.cleanup()

    def test_health_and_sensor_endpoints(self):
        h = self.client.get("/health").json()
        self.assertEqual(h["status"], "healthy")
        self.assertEqual(h["catalog_version"], "1.1.0")
        self.assertTrue(h["stats"]["db_connected"])

        cat = self.client.get("/api/sensors/catalog").json()
        self.assertEqual(len(cat["sensors"]), 10)
        self.assertIn("strawberry", cat["plant_profiles"])

        zones = self.client.get("/api/sensors/zones").json()
        self.assertEqual(len(zones["greenhouses"][0]["zones"]), 4)

        cur = self.client.get("/api/sensors/current?gh=gh01&zone=z1").json()
        self.assertTrue(cur["has_data"])
        self.assertEqual(cur["soil_moisture"], 24.0)
        self.assertEqual(cur["water_level"], 72.0)

        # Missing pipeline data does NOT raise 404
        empty_cur = self.client.get("/api/sensors/current?gh=gh03&zone=z4").json()
        self.assertFalse(empty_cur["has_data"])
        self.assertIsNone(empty_cur["soil_moisture"])

        # POST /api/sensors/data saves to DB and runs DecisionEngine
        post_res = self.client.post("/api/sensors/data", json={
            "greenhouse_id": "gh03",
            "zone_id": "z2",
            "temperature": 31.5,
            "humidity": 48.0,
            "light": 4500.0,
            "soil_moisture": 22.0,
            "soil_ph": 4.8,
            "water_level": 60.0,
        }).json()
        self.assertEqual(post_res["greenhouse_id"], "gh03")
        self.assertTrue(post_res["decision"]["should_irrigate"])
        self.assertTrue(any(a["sensor_type"] == "soil_ph" for a in post_res["advisories"]))

    def test_chat_intents_with_real_10_sensors(self):
        # Status query
        r1 = self.client.post("/api/chat/message", json={"text": "Cho biết tình trạng hiện tại", "greenhouse_id": "gh01", "zone_id": "z1"}).json()
        self.assertEqual(r1["intent"], "get_status")
        self.assertIn("24.0", r1["text"])

        # Specific sensor query with entity override (gh01 z2)
        r2 = self.client.post("/api/chat/message", json={"text": "Độ pH đất ở gh01 z2 là bao nhiêu?"}).json()
        self.assertEqual(r2["intent"], "query_soil_ph")
        self.assertEqual(r2["zone_id"], "z2")
        self.assertIn("6.4", r2["text"])

        # Compare 4 zones
        r3 = self.client.post("/api/chat/message", json={"text": "So sánh 4 zone của gh01"}).json()
        self.assertEqual(r3["intent"], "compare_zones")
        self.assertIn("z1", r3["text"])

        # Create recommendation via chat
        r4 = self.client.post("/api/chat/message", json={"text": "Có nên tưới cho gh01 z1 không?"}).json()
        self.assertEqual(r4["intent"], "recommend_irrigation")
        self.assertIsNotNone(r4["recommendation_id"])

    def test_recommendation_lifecycle_1zone_4zone_tank_empty_and_missing(self):
        # 1. Single zone recommendation (z1 dry -> should irrigate)
        rec1 = self.client.post("/api/recommendation/create", json={
            "greenhouse_id": "gh01",
            "zone_id": "z1",
            "plant_types": ["tomato"],
        }).json()
        self.assertTrue(rec1["should_irrigate"])
        self.assertEqual(len(rec1["zones"]), 1)
        self.assertGreater(rec1["duration_minutes"], 0)

        # 2. All 4 zones in gh01
        rec4 = self.client.post("/api/recommendation/create", json={
            "greenhouse_id": "gh01",
            "zone_id": "all",
            "plant_types": ["tomato"],
        }).json()
        self.assertEqual(len(rec4["zones"]), 4)
        self.assertTrue(rec4["should_irrigate"])

        # 3. Tank critically low (gh02 water_level=10% -> blocked!)
        rec_tank = self.client.post("/api/recommendation/create", json={
            "greenhouse_id": "gh02",
            "zone_id": "z1",
            "plant_types": ["tomato"],
        }).json()
        self.assertFalse(rec_tank["should_irrigate"])
        self.assertEqual(rec_tank["blocked_reason"], "water_tank_critical_low")

        # 4. Missing data (gh03 z4)
        rec_missing = self.client.post("/api/recommendation/create", json={
            "greenhouse_id": "gh03",
            "zone_id": "z4",
            "plant_types": ["tomato"],
        }).json()
        self.assertFalse(rec_missing["should_irrigate"])
        self.assertEqual(rec_missing["blocked_reason"], "missing_sensor_data")
        self.assertEqual(rec_missing["status"], "skipped")

        # 5. History & send to core with auth forwarding
        hist = self.client.get("/api/recommendation/history?gh=gh01&limit=10").json()
        self.assertGreaterEqual(len(hist), 2)

        send_res = self.client.post(
            f"/api/recommendation/{rec1['id']}/send?priority=high",
            headers={"Authorization": "Bearer test-jwt"},
        ).json()
        self.assertTrue(send_res["success"])
        self.assertEqual(send_res["core_command_id"], "cmd-e2e-1")
        self.assertEqual(self.fake_core.sent_payloads[-1][2], "Bearer test-jwt")

        fetched = self.client.get(f"/api/recommendation/{rec1['id']}").json()
        self.assertTrue(fetched["sent_to_core"])
        self.assertEqual(fetched["core_command_id"], "cmd-e2e-1")

        # 6. Optimize schedule supports both days and analysis_period_days
        s1 = self.client.get("/api/recommendation/optimize/schedule?gh=gh01&zone=z1&days=7").json()
        s2 = self.client.get("/api/recommendation/optimize/schedule?gh=gh01&zone=z1&analysis_period_days=21").json()
        self.assertEqual(s1["analysis_period_days"], 7)
        self.assertEqual(s2["analysis_period_days"], 21)
        self.assertEqual(len(s1["schedule"]), 7)

    def test_analytics_history_correlation_forecast_and_model_performance(self):
        hist = self.client.get("/api/analytics/history?gh=gh01&zone=z1&days=7").json()
        self.assertTrue(hist["has_data"])
        self.assertIn("soil_moisture", hist["sensor_stats"])
        self.assertEqual(hist["alerts_summary"]["total"], 1)
        self.assertEqual(hist["irrigation_events"], 1)

        # Missing data returns 200 has_data=False
        empty_hist = self.client.get("/api/analytics/history?gh=gh03&zone=z4&days=7").json()
        self.assertFalse(empty_hist["has_data"])
        self.assertEqual(empty_hist["sensor_stats"], {})

        # Real Pearson correlation
        corr = self.client.get("/api/analytics/correlation?gh=gh01&zone=z1&target_sensor=soil_moisture").json()
        self.assertTrue(corr["has_data"])
        self.assertEqual(corr["sample_buckets"], 6)
        by_sensor = {c["sensor_type"]: c for c in corr["correlations"]}
        self.assertAlmostEqual(by_sensor["temperature"]["r"], -1.0, places=3)
        self.assertAlmostEqual(by_sensor["humidity"]["r"], 1.0, places=3)

        # Short-term forecast
        fc = self.client.get("/api/analytics/forecast?gh=gh01&zone=z1&sensor_type=soil_moisture&horizon_minutes=120").json()
        self.assertTrue(fc["has_data"])
        self.assertLess(fc["trend_per_hour"], 0)
        self.assertEqual(len(fc["forecast_points"]), 8)  # 120 / 15
        self.assertIsNotNone(fc["hours_until_critical"])

        # Missing data forecast
        empty_fc = self.client.get("/api/analytics/forecast?gh=gh03&zone=z4&sensor_type=soil_moisture").json()
        self.assertFalse(empty_fc["has_data"])
        self.assertEqual(empty_fc["forecast_points"], [])

        # Model performance
        perf = self.client.get("/api/analytics/model-performance").json()
        self.assertEqual(perf["catalog_version"], "1.1.0")
        self.assertEqual(len(perf["irrigation"]["sensors"]), 10)
        self.assertEqual(len(perf["irrigation"]["feature_importance"]), 13)
        self.assertGreaterEqual(len(perf["chatbot"]["intents"]), 15)


if __name__ == "__main__":
    unittest.main()
