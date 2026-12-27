"""USCRN (E8) trên Spark: file trạm dạng gốc → bản tin đúng contract → bronze, B0 → silver, B1; mọi số đếm khớp file nguồn.

Cần pyspark; chạy trong image Spark như test_spark_backfill.py.
"""
import json
import pathlib
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "bigdata/spark"))
sys.path.insert(0, str(HERE))

try:
    from pyspark.sql import SparkSession
except ImportError:
    SparkSession = None
try:
    import jsonschema
except ImportError:
    jsonschema = None

from test_uscrn import uscrn_line, write_station  # noqa: E402

CATALOG = json.loads((ROOT / "packages/contracts/sensor_catalog.json").read_text(encoding="utf-8"))
SCHEMAS = ROOT / "packages/contracts/schemas"
UTC = timezone.utc
START, END = datetime(2024, 6, 1, tzinfo=UTC), datetime(2024, 6, 3, tzinfo=UTC)
NOW = "2026-12-27T00:00:00.000Z"


@unittest.skipIf(SparkSession is None, "cần pyspark (chạy trong image da_cnpm_242-spark)")
class UscrnLoadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spark = (SparkSession.builder.master("local[2]").appName("uscrn-test")
                     .config("spark.sql.session.timeZone", "UTC").config("spark.sql.shuffle.partitions", "2")
                     .config("spark.ui.enabled", "false").getOrCreate())
        cls.spark.sparkContext.setLogLevel("ERROR")
        cls.tmp = pathlib.Path(tempfile.mkdtemp())
        cls.data, cls.root = cls.tmp / "data", f"file://{cls.tmp}/iot/backfills/uscrn-test"
        steps = [datetime(2024, 5, 31, 23, 55) + timedelta(minutes=5 * i) for i in range(2 * 288 + 3)]
        noon = datetime(2024, 6, 1, 18, 0)
        special = {noon: {"solar": "900"},                                        # 109.800 lux > 65.535
                   noon + timedelta(minutes=5): {"solar": "500", "solar_flag": "3"},  # có cờ lỗi: vẫn gửi
                   noon + timedelta(minutes=10): {"air": "-9999.0", "solar": "-99999", "humidity": "-9999"}}  # thiếu cả ba
        write_station(cls.data, 2024, "KY_Versailles_3_NNW", [uscrn_line("63838", t, **special.get(t, {})) for t in steps])
        write_station(cls.data, 2024, "TX_Monahans_6_ENE", [uscrn_line("03047", t, air="31.2") for t in steps[:200]])
        from batch import uscrn_load
        cls.files = uscrn_load.select_files(cls.data, START.date(), END.date())
        cls.result = uscrn_load.load(cls.spark, cls.files, "uscrn-test", START, END, cls.root, CATALOG, "1.6.0", NOW)

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_every_source_reading_is_accounted_for(self):
        self.assertEqual([c for c in self.result["checks"] if not c["ok"]], [])
        # Trạm 1: 576 mốc trong [1/6, 3/6), một mốc thiếu cả ba; trạm 2: 199 mốc (mốc 31/5 23:55 nằm ngoài).
        self.assertEqual(self.result["bronze"]["by_sensor"], {s: 575 + 199 for s in ("temperature", "humidity", "light")})
        self.assertEqual(self.result["bronze"]["invalid_by_reason"], {"out_of_range": 1})
        self.assertEqual(self.result["silver"]["rows"], 3 * (575 + 199) - 1)
        self.assertEqual(self.result["source"]["flagged"], {"temperature": 0, "humidity": 0, "light": 1})
        self.assertEqual(self.result["source"]["zones"]["03047"],
                         {"greenhouse_id": "gh31", "zone_id": "z1", "files": ["2024/CRNS0101-05-2024-TX_Monahans_6_ENE.txt.gz"]})

    def test_messages_follow_the_contract_and_keep_the_source_values(self):
        rows = [r.asDict() for r in self.spark.read.parquet(f"{self.root}/bronze/sensor_readings").collect()]
        at = lambda sensor, moment: next(r for r in rows if r["device_id"] == f"gh31-z2-{sensor}"  # noqa: E731
                                         and r["event_time"] == moment)
        self.assertEqual(at("temperature", datetime(2024, 6, 1, 0, 0))["value"], -0.5)
        self.assertEqual(at("light", datetime(2024, 6, 1, 18, 0))["value"], 109800.0)
        self.assertEqual(at("light", datetime(2024, 6, 1, 18, 5))["value"], 61000.0)
        self.assertEqual(len({r["message_id"] for r in rows}), len(rows))
        self.assertEqual(len({(r["kafka_topic"], r["kafka_partition"], r["kafka_offset"]) for r in rows}), len(rows))
        self.assertEqual({r["kafka_topic"] for r in rows}, {"file:CRNS0101-05-2024-KY_Versailles_3_NNW.txt",
                                                            "file:CRNS0101-05-2024-TX_Monahans_6_ENE.txt"})
        if jsonschema is not None:
            envelope, event = (jsonschema.Draft202012Validator(json.loads((SCHEMAS / name).read_text(encoding="utf-8")))
                               for name in ("raw_envelope.v1.schema.json", "sensor_event.v1.schema.json"))
            for r in rows[:300]:
                doc = json.loads(bytes(r["raw_value"]))
                self.assertEqual([e.message for e in envelope.iter_errors(doc)], [])
                self.assertEqual(doc["payload_bytes"], len(doc["payload"].encode()))
                self.assertEqual([e.message for e in event.iter_errors(json.loads(doc["payload"]))], [])

    def test_reload_gives_the_same_silver(self):
        from batch import uscrn_load

        columns = ("message_id", "device_id", "event_time", "value", "status", "seq", "date", "greenhouse_id")
        read = lambda root: sorted(self.spark.read.parquet(f"{root}/silver/sensor_readings")  # noqa: E731
                                   .select(*columns).collect())
        other = f"file://{self.tmp}/iot/backfills/again"
        uscrn_load.load(self.spark, self.files, "uscrn-test", START, END, other, CATALOG, "1.6.0", "2026-12-28T00:00:00.000Z")
        self.assertEqual(read(other), read(self.root))

    def test_daily_stats_match_silver(self):
        from batch import uscrn_daily_stats

        manifest = {"start": "2024-06-01T00:00:00.000Z", "end": "2024-06-03T00:00:00.000Z", **self.result}
        out = uscrn_daily_stats.rebuild(self.spark, self.root, manifest, "Asia/Ho_Chi_Minh", datetime(2026, 12, 27, tzinfo=UTC))
        self.assertTrue(out["ok"], out)
        self.assertEqual([d["day"] for d in out["days"]], ["2024-06-02"])  # ngày VN duy nhất trọn trong khoảng
        rows = {(r["zone_id"], r["sensor_type"]): r for r in
                self.spark.read.parquet(f"{self.root}/gold/sensor_daily_stats").collect()}
        self.assertEqual(len(rows), 6)
        full = rows[("z2", "temperature")]  # 24 giờ × 12 mốc, trừ mốc 18:10Z thiếu
        self.assertEqual((full["count"], full["expected_count"], full["avg_value"]), (287, 288, -0.5))
        self.assertEqual(rows[("z1", "temperature")]["count"], 0)  # trạm 2 dừng lúc 16:30Z, trước 0 giờ VN
        self.assertEqual(rows[("z2", "light")]["count"], 286)  # thêm một mốc out_of_range


if __name__ == "__main__":
    unittest.main()
