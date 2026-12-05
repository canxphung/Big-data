"""Q5 serving: key/field theo redis_keys.json và cập nhật nguyên tử không lùi thời gian.

Phần Lua cần Redis thật và chỉ chạy khi có REDIS_TEST_URL trỏ tới Redis dùng một lần, ví dụ:
    docker run --rm -d -p 127.0.0.1:16379:6379 --name redis-test redis:7.2.4
    REDIS_TEST_URL=redis://127.0.0.1:16379/15 python3 -m unittest discover -s bigdata/tests -v
Test xóa sạch DB đó (FLUSHDB) trước mỗi ca: không trỏ vào Redis đang dùng.
"""
import json
import os
import pathlib
import sys
import unittest
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))

from streaming.redis_latest import (LATEST_HASH_FIELDS, RedisLatestWriter, active_zones_key,  # noqa: E402
                                    hash_fields, latest_key)

CONTRACT = json.loads((ROOT / "packages/contracts/redis_keys.json").read_text(encoding="utf-8"))
SERVED = datetime(2026, 12, 5, 1, 0, 0, tzinfo=timezone.utc)


def reading(**over):
    row = {"greenhouse_id": "gh01", "zone_id": "z1", "scope": "zone", "sensor_type": "temperature",
           "value": 25.5, "unit": "°C", "event_time": "2026-12-05T00:59:58.120Z", "seq": 10, "boot_id": "b1",
           "source": "simulator", "message_id": "m-10", "status": "normal", "quality": "valid"}
    row.update(over)
    return row


class KeyAndFieldTest(unittest.TestCase):
    def test_keys_match_contract_patterns(self):
        patterns = {k["pattern"] for k in CONTRACT["keys"]}
        self.assertIn("gh:{gh}:z:{zone}:latest:{sensor_type}", patterns)
        self.assertEqual(latest_key("gh01", "z1", "temperature", "zone"), "gh:gh01:z:z1:latest:temperature")
        self.assertIn("gh:{gh}:water_level:latest", patterns)
        self.assertEqual(latest_key("gh01", None, "water_level", "greenhouse"), "gh:gh01:water_level:latest")
        self.assertIn("gh:{gh}:active_zones", patterns)
        self.assertEqual(active_zones_key("gh02"), "gh:gh02:active_zones")
        with self.assertRaises(ValueError):
            latest_key("gh01", None, "temperature", "zone")

    def test_hash_fields_are_exactly_the_contract_fields(self):
        contract = next(k for k in CONTRACT["keys"] if k["pattern"] == "gh:{gh}:z:{zone}:latest:{sensor_type}")
        self.assertEqual(set(LATEST_HASH_FIELDS), set(contract["fields"]))
        fields = hash_fields(reading(), "2026-12-05T01:00:00.000Z")
        self.assertEqual(set(fields), set(contract["fields"]))
        self.assertTrue(all(isinstance(v, str) for v in fields.values()))
        self.assertEqual((fields["value"], fields["seq"], fields["status"]), ("25.5", "10", "normal"))
        self.assertEqual(hash_fields(reading(status=None), "x")["status"], "unknown")


@unittest.skipUnless(os.getenv("REDIS_TEST_URL"), "cần REDIS_TEST_URL trỏ tới Redis dùng một lần")
class RedisLuaTest(unittest.TestCase):
    def setUp(self):
        import redis

        self.client = redis.Redis.from_url(os.environ["REDIS_TEST_URL"])
        self.client.flushdb()
        self.writer = RedisLatestWriter(self.client)
        self.key = "gh:gh01:z:z1:latest:temperature"

    def stored(self, key=None):
        return {k.decode(): v.decode() for k, v in self.client.hgetall(key or self.key).items()}

    def test_newer_overwrites_older_is_ignored(self):
        self.assertEqual(self.writer.write([reading()], SERVED).updated, 1)
        newer = reading(event_time="2026-12-05T00:59:59.000Z", seq=11, value=26.0, message_id="m-11")
        older = reading(event_time="2026-12-05T00:59:50.000Z", seq=99, value=1.0, message_id="m-old")
        self.assertEqual(self.writer.write([newer], SERVED).updated, 1)
        result = self.writer.write([older], SERVED)  # bản tin trễ / replay
        self.assertEqual((result.updated, result.stale), (0, 1))
        self.assertEqual((self.stored()["value"], self.stored()["message_id"]), ("26.0", "m-11"))

    def test_same_event_time_uses_seq(self):
        self.writer.write([reading(seq=10)], SERVED)
        self.assertEqual(self.writer.write([reading(seq=10, value=99.0)], SERVED).updated, 0)  # chạy lại batch
        self.assertEqual(self.writer.write([reading(seq=9, value=98.0)], SERVED).updated, 0)
        self.assertEqual(self.writer.write([reading(seq=11, value=27.0)], SERVED).updated, 1)
        self.assertEqual(self.stored()["value"], "27.0")

    def test_water_level_and_active_zones(self):
        rows = [reading(), reading(zone_id="z2", message_id="m-z2"),
                reading(zone_id=None, scope="greenhouse", sensor_type="water_level", unit="%", value=72.0)]
        self.assertEqual(self.writer.write(rows, SERVED).updated, 3)
        self.assertEqual(self.stored("gh:gh01:water_level:latest")["unit"], "%")
        self.assertEqual(self.client.smembers("gh:gh01:active_zones"), {b"z1", b"z2"})
        self.assertEqual(self.client.ttl(self.key), -1)  # contract: key không có TTL

    def test_core_repository_reads_what_q5_writes(self):
        sys.path.insert(0, str(ROOT / "services" / "core-operations"))
        from src.adapters.bigdata.redis_latest_repository import RedisLatestRepository

        self.writer.write([reading(), reading(zone_id=None, scope="greenhouse", sensor_type="water_level",
                                              unit="%", value=72.0, status="normal")], SERVED)
        repo = RedisLatestRepository(lambda: self.client)
        point = repo.get_latest("gh01", "z1", "temperature")
        self.assertEqual((point.value, point.unit, point.status, point.quality, point.source),
                         (25.5, "°C", "normal", "valid", "simulator"))
        self.assertEqual(point.event_time, datetime(2026, 12, 5, 0, 59, 58, 120000, tzinfo=timezone.utc))
        self.assertEqual(point.served_at, SERVED)
        tank = repo.get_latest("gh01", "z3", "water_level")  # scope nhà kính: zone bị bỏ qua
        self.assertEqual((tank.value, tank.zone_id), (72.0, None))


if __name__ == "__main__":
    unittest.main()
