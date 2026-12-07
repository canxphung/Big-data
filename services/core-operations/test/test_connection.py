"""Connection integration/live tests; không chạy vào service của ngưởi dùng mặc định."""
import os
import pathlib
import unittest
import uuid


@unittest.skipUnless(os.getenv("REDIS_TEST_URL"), "Đặt REDIS_TEST_URL tới Redis test riêng")
class RedisConnectionTest(unittest.TestCase):
    def test_set_get_delete(self):
        import redis
        client = redis.Redis.from_url(os.environ["REDIS_TEST_URL"], decode_responses=True)
        key = "test:connection:" + uuid.uuid4().hex
        try:
            self.assertTrue(client.set(key, "connected", ex=30))
            self.assertEqual(client.get(key), "connected")
        finally:
            client.delete(key)


@unittest.skipUnless(os.getenv("RUN_LIVE_TESTS") == "1", "Live cloud test cần RUN_LIVE_TESTS=1")
class CloudConnectionTest(unittest.TestCase):
    def test_firebase_connection(self):
        from src.infrastructure.database import FirebaseClient
        path = os.getenv("FIREBASE_CREDENTIALS_PATH", "")
        self.assertTrue(path and pathlib.Path(path).is_file(), "Thiếu Firebase credentials")
        client = FirebaseClient("test")
        path = "test/connection/" + uuid.uuid4().hex
        try:
            client.set(path, {"status": "connected"})
            self.assertEqual(client.get(path)["status"], "connected")
        finally:
            client.delete(path)

    def test_adafruit_connection(self):
        from src.adapters.cloud.adafruit import AdafruitIOClient
        username = os.getenv("ADAFRUIT_IO_USERNAME", "")
        key = os.getenv("ADAFRUIT_IO_KEY", "")
        self.assertTrue(username and key, "Thiếu Adafruit credentials")
        client = AdafruitIOClient(username, key)
        self.assertIsInstance(client.client.feeds(), list)


if __name__ == "__main__":
    unittest.main()
