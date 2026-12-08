"""Connection integration/live tests; không chạy vào service của ngưởi dùng mặc định."""
import os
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


if __name__ == "__main__":
    unittest.main()
