"""HTTP integration tests cho core; CORE_TEST_URL phải trỏ stack test, không mặc định production."""
import os
import unittest
from datetime import datetime

import requests

BASE_URL = os.getenv("CORE_TEST_URL", "").rstrip("/")


@unittest.skipUnless(BASE_URL, "Đặt CORE_TEST_URL tới core test riêng")
class CoreHttpTest(unittest.TestCase):
    def request(self, method, path, expected=200, **kwargs):
        response = requests.request(method, BASE_URL + path, timeout=15, **kwargs)
        self.assertEqual(response.status_code, expected, response.text[:500])
        return response.json()

    def test_api_health(self):
        data = self.request("GET", "/health")
        self.assertEqual(data["status"], "healthy")

    def test_read_only_endpoints(self):
        for path in ("/api/sensors", "/api/sensors/snapshot", "/api/sensors/analyze",
                     "/api/control/status", "/api/control/history", "/api/control/schedules",
                     "/api/control/auto", "/api/system/info", "/api/system/config", "/version"):
            with self.subTest(path=path):
                response = self.request("GET", path)
                self.assertIsInstance(response, (dict, list))

    def test_schedule_management(self):
        initial = self.request("GET", "/api/control/schedules").get("schedules", [])
        schedule = {"name": "Integration test", "days": ["monday", "wednesday", "friday"],
                    "start_time": datetime.now().strftime("%H:%M"), "duration": 10}
        created = self.request("POST", "/api/control/schedules", json=schedule)["schedule"]
        schedule_id = created["id"]
        self.assertTrue(schedule_id)
        try:
            updated = self.request("PUT", f"/api/control/schedules/{schedule_id}",
                                   json={"name": "Updated integration test", "duration": 15})
            self.assertTrue(updated["success"])
        finally:
            self.request("DELETE", f"/api/control/schedules/{schedule_id}")
        final = self.request("GET", "/api/control/schedules").get("schedules", [])
        self.assertEqual(len(final), len(initial))

    @unittest.skipUnless(os.getenv("RUN_PUMP_LIVE_TESTS") == "1",
                         "Bật bơm thật cần RUN_PUMP_LIVE_TESTS=1 trên stack test")
    def test_pump_control(self):
        status = self.request("GET", "/api/control/pump/status")
        if status.get("is_on"):
            self.request("POST", "/api/control/pump/off")
        self.request("POST", "/api/control/pump/on?duration=5")
        self.assertTrue(self.request("GET", "/api/control/pump/status")["is_on"])
        import time
        time.sleep(7)
        self.assertFalse(self.request("GET", "/api/control/pump/status")["is_on"])


if __name__ == "__main__":
    unittest.main()
