"""Nạp backfill (ADR-0011) trên Spark: bản tin do chính bên sinh tạo (producer giả thay Kafka) → bronze, B0 → silver,
mọi kiểm tra so với manifest đều đạt; nạp lại cho cùng kết quả; thiếu một bản tin thì kiểm tra báo lệch.

Cần pyspark; chạy trong image Spark:
    docker run --rm -v "$PWD":/repo:ro -w /repo da_cnpm_242-spark:local \\
        python3 -m unittest discover -s bigdata/tests -p 'test_spark*.py' -v
"""
import json
import pathlib
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for sub in ("bigdata/spark", "bigdata/simulator", "bigdata/ingestion"):
    sys.path.insert(0, str(ROOT / sub))
sys.path.insert(0, str(HERE))

try:
    from pyspark.sql import SparkSession
except ImportError:
    SparkSession = None

CATALOG_JSON = json.loads((ROOT / "packages/contracts/sensor_catalog.json").read_text(encoding="utf-8"))
KAFKA_SCHEMA = ("key binary, value binary, topic string, partition int, offset long, timestamp timestamp, "
                "timestampType int")


def short_run():
    """Lượt 8 giờ (00:00–08:00 giờ VN, qua nửa đêm UTC), 1 nhà kính × 1 zone, chèn lỗi dày."""
    from greenhouse_sim import backfill as gen
    from greenhouse_sim.catalog import load_catalog
    from greenhouse_sim.faults import FaultConfig
    from mqtt_bridge import backfill as writer
    from test_backfill import FakeProducer

    class ShortSpec(gen.BackfillSpec):
        def window(self, catalog):
            start, _ = super().window(catalog)
            return start, start + timedelta(hours=8)

    faults = FaultConfig(random_enabled=True, commands_enabled=False, spike_rate=0.01, duplicate_rate=0.01,
                         late_rate=0.01, malformed_rate=0.01, stuck_per_day=12, dropout_per_day=12)
    spec = ShortSpec(run_id="bf-test", start_day=date(2026, 11, 16), days=1, greenhouses=1, zones_per_greenhouse=1,
                     seed=3, faults=faults)
    producer = FakeProducer()
    manifest = writer.write_run(spec, load_catalog(ROOT / "packages/contracts/sensor_catalog.json"), producer)
    ts = datetime(2026, 12, 6, 12, 0)
    rows = {kind: [(key, value, topic, partition, offset, ts, 0) for topic, partition, offset, key, value
                   in producer.records if topic == name] for kind, name in gen.topics("bf-test").items()}
    return manifest, rows


@unittest.skipIf(SparkSession is None, "cần pyspark (chạy trong image da_cnpm_242-spark)")
class BackfillIngestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spark = (SparkSession.builder.master("local[2]").appName("backfill-test")
                     .config("spark.sql.session.timeZone", "UTC")
                     .config("spark.sql.shuffle.partitions", "2")
                     .config("spark.ui.enabled", "false")
                     .getOrCreate())
        cls.spark.sparkContext.setLogLevel("ERROR")
        cls.manifest, cls.rows = short_run()

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = f"file://{self.tmp}/iot/backfills/bf-test"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def frames(self, drop_sensor_offset=None):
        sensor = [r for r in self.rows["sensor"] if not (r[3] == 0 and r[4] == drop_sensor_offset)]
        return (self.spark.createDataFrame(sensor, KAFKA_SCHEMA),
                self.spark.createDataFrame(self.rows["ground_truth"], KAFKA_SCHEMA))

    def test_ingest_matches_manifest_and_is_repeatable(self):
        from batch.backfill_ingest import ingest

        result = ingest(self.spark, *self.frames(), self.manifest, self.root, CATALOG_JSON, "1.4.0")
        failed = [c for c in result["checks"] if not c["ok"]]
        self.assertEqual(failed, [])
        counts = self.manifest["counts"]
        self.assertEqual(result["bronze"]["rows"], counts["sensor_records"])
        self.assertEqual(result["silver"]["rows_by_date"], counts["expected_silver_by_date"])
        self.assertEqual(sorted(result["silver"]["rows_by_date"]), ["2026-11-15", "2026-11-16"])
        self.assertGreater(result["silver"]["duplicates_removed"], 0)
        self.assertEqual(set(result["bronze"]["invalid_by_reason"]),
                         {"invalid_json", "invalid_schema", "unit_mismatch", "out_of_range"})
        silver = self.spark.read.parquet(f"{self.root}/silver/sensor_readings")
        self.assertEqual(silver.count(), counts["expected_silver_rows"])
        self.assertEqual({r[0] for r in silver.select("dataset_id").distinct().collect()}, {"backfill-bf-test"})

        again = ingest(self.spark, *self.frames(), self.manifest, self.root, CATALOG_JSON, "1.4.0")
        self.assertTrue(again["ok"])
        self.assertEqual(self.spark.read.parquet(f"{self.root}/bronze/sensor_readings").count(),
                         counts["sensor_records"])
        self.assertEqual(self.spark.read.parquet(f"{self.root}/silver/sensor_readings").count(),
                         counts["expected_silver_rows"])

    def test_missing_record_fails_checks(self):
        from batch.backfill_ingest import ingest

        result = ingest(self.spark, *self.frames(drop_sensor_offset=5), self.manifest, self.root, CATALOG_JSON,
                        "1.4.0")
        failed = {c["name"] for c in result["checks"] if not c["ok"]}
        self.assertFalse(result["ok"])
        self.assertTrue({"kafka_offsets_sensor", "bronze_rows"} <= failed)


if __name__ == "__main__":
    unittest.main()
