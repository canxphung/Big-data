"""B0 bronze → silver (ADR-0007): chỉ bản valid, mỗi message_id một dòng, ghi đè đúng ngày, bỏ qua ngày không đổi,
xóa file mồ côi cũ; B1 đọc silver.

Cần pyspark; chạy trong image Spark:
    docker run --rm -v "$PWD":/repo:ro -w /repo da_cnpm_242-spark:local \
        python3 -m unittest discover -s bigdata/tests -p 'test_spark*.py' -v
Bronze được tạo bằng chính bronze_rows của Q1 từ Kafka record giả (build_envelope của bridge).
"""
import json
import os
import pathlib
import shutil
import sys
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))
sys.path.insert(0, str(HERE))

try:
    from pyspark.sql import SparkSession
except ImportError:
    SparkSession = None

from test_spark_bronze import INGEST, KAFKA_SCHEMA, TOPIC, event, record  # noqa: E402

CATALOG = json.loads((ROOT / "packages/contracts/sensor_catalog.json").read_text(encoding="utf-8"))
LAKE = json.loads((ROOT / "packages/contracts/lake.json").read_text(encoding="utf-8"))
TZ = CATALOG["topology"]["timezone"]
DAY = date(2026, 12, 6)
TANK = "greenhouse/gh02/_greenhouse/sensor/water_level"


def tank(message_id, **over):
    return event(message_id, device_id="gh02-water_level", greenhouse_id="gh02", zone_id=None, scope="greenhouse",
                 sensor_type="water_level", value=70.0, unit="%", **over)


@unittest.skipIf(SparkSession is None, "cần pyspark (chạy trong image da_cnpm_242-spark)")
class CompactTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from common.transforms import catalog_frame

        cls.spark = (SparkSession.builder.master("local[2]").appName("b0-test")
                     .config("spark.sql.session.timeZone", "UTC")
                     .config("spark.sql.shuffle.partitions", "2")
                     .config("spark.ui.enabled", "false")
                     .getOrCreate())
        cls.spark.sparkContext.setLogLevel("ERROR")
        cls.catalog = catalog_frame(cls.spark, CATALOG)

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.uri = f"file://{self.tmp}/iot"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def bronze(self, records):
        from common.transforms import BRONZE_COLUMNS, bronze_rows

        return bronze_rows(self.spark.createDataFrame(records, KAFKA_SCHEMA), self.catalog, TZ).select(*BRONZE_COLUMNS)

    def write_bronze(self, records):
        from common import lake

        self.bronze(records).write.mode("append").partitionBy("date", "sensor_type").parquet(lake.bronze_path(self.uri))

    def sample(self):
        later = INGEST + timedelta(seconds=5)
        return [
            record(0, event("m-1")),                                       # valid
            record(5, event("m-1"), ingest=later),                         # bản trùng, nhận sau
            record(1, event("m-2", value=21.0)),                           # cùng message_id, khác nội dung
            record(2, event("m-2", value=22.0), partition=1),
            record(3, event("m-3", value=999.0)),                          # invalid: ngoài khoảng
            record(4, b'{"broken'),                                        # JSON hỏng
            record(6, tank("m-4"), topic=TANK),                            # scope nhà kính
            record(7, event("m-5", event_time="2026-12-05T23:00:00.000Z")),  # trễ, thuộc ngày trước
            record(8, event("m-6", source=None)),                          # thiếu source
        ]

    def test_silver_keeps_first_valid_copy_per_message(self):
        from batch.compact_and_clean import SILVER_COLUMNS, silver_frame

        rows = {r["message_id"]: r.asDict() for r in silver_frame(self.bronze(self.sample()), "_greenhouse").collect()}
        self.assertEqual(set(rows), {"m-1", "m-2", "m-4", "m-5", "m-6"})  # m-3 invalid, JSON hỏng không có message_id
        self.assertEqual((rows["m-1"]["copies"], rows["m-1"]["kafka_offset"], rows["m-1"]["variants"]), (2, 0, 1))
        # Cùng thiết bị, cùng lần khởi động, cùng message_id mà khác nội dung: vẫn một dòng (lần nhận đầu), đếm là xung đột.
        self.assertEqual((rows["m-2"]["copies"], rows["m-2"]["value"], rows["m-2"]["variants"]), (2, 21.0, 2))
        self.assertEqual((rows["m-4"]["zone_id"], rows["m-4"]["greenhouse_id"]), ("_greenhouse", "gh02"))
        self.assertEqual(rows["m-5"]["date"], date(2026, 12, 5))
        self.assertEqual(rows["m-6"]["source"], "device")
        self.assertEqual(tuple(c for c in rows["m-1"] if c != "variants"), SILVER_COLUMNS)

    def test_silver_keeps_devices_that_share_a_message_id(self):
        from batch.compact_and_clean import silver_frame

        gh07 = event("1", greenhouse_id="gh07", device_id="gh07-z1-temperature", value=35.0)
        rows = silver_frame(self.bronze([
            record(0, event("1", value=22.0)),
            record(1, gh07, topic="greenhouse/gh07/z1/sensor/temperature"),
            record(2, event("1", value=23.0, boot_id="b2")),               # thiết bị khởi động lại, đếm lại từ 1
            record(3, event("1", value=22.0)),                             # gửi lại: bản trùng thật
            record(4, event("9", value=40.0), topic="greenhouse/gh07/z1/sensor/temperature"),  # khai sai nhà kính
        ]), "_greenhouse").collect()
        self.assertEqual({(r["greenhouse_id"], r["boot_id"]): (r["value"], r["copies"], r["variants"]) for r in rows},
                         {("gh01", "b1"): (22.0, 2, 1), ("gh07", "b1"): (35.0, 1, 1), ("gh01", "b2"): (23.0, 1, 1)})

    def test_b0_runs_after_retention_drops_the_oldest_day_of_the_file_sink(self):
        """Q1 là file sink: retention xóa thư mục `date=` nhưng `_spark_metadata` vẫn liệt kê file của nó. Nếu để Spark
        suy schema từ footer, nó mở file đầu danh sách (ngày cũ nhất, đã xóa) và B0 lỗi; B0 đọc bằng schema cố định."""
        from batch.compact_and_clean import committed_bronze, run_date
        from common import lake
        from common.transforms import bronze_schema

        staged, bronze = f"{self.tmp}/staged", lake.bronze_path(self.uri)
        sample = self.sample()
        old = [r for r in sample if r[4] == 7]                               # m-5 (offset 7): partition 05/12
        for batch in (old, [r for r in sample if r not in old]):             # ngày cũ ở batch đầu của file sink
            self.bronze(batch).write.mode("append").parquet(staged)
            (self.spark.readStream.schema(bronze_schema(self.spark, CATALOG)).parquet(staged)
             .writeStream.format("parquet").option("path", bronze).option("checkpointLocation", f"{self.tmp}/ckpt")
             .partitionBy("date", "sensor_type").trigger(once=True).start().awaitTermination())
        self.assertTrue(lake.delete(self.spark, f"{bronze}/date=2026-12-05", recursive=True))

        committed = committed_bronze(self.spark, bronze)
        self.assertTrue(any("/date=2026-12-05/" in f for f in committed))   # metadata vẫn liệt kê file đã xóa
        result = run_date(self.spark, self.uri, DAY, committed, "_greenhouse", False, -1, "test")
        self.assertEqual((result["status"], result["rows"]), ("written", 4))

    def test_schema_matches_contract(self):
        from batch.compact_and_clean import SILVER_COLUMNS, SILVER_PARTITIONS, silver_frame

        silver = LAKE["datasets"]["silver/sensor_readings"]
        contract = [(c["name"], c["type"]) for c in silver["columns"]]
        self.assertEqual(tuple(n for n, _ in contract), SILVER_COLUMNS)
        self.assertEqual(tuple(silver["partition_by"]), SILVER_PARTITIONS)
        df = silver_frame(self.bronze(self.sample()), "_greenhouse").select(*SILVER_COLUMNS)
        self.assertEqual([(f.name, f.dataType.simpleString()) for f in df.schema], contract)

    def test_run_date_is_idempotent_skips_unchanged_and_picks_up_late_data(self):
        from batch.compact_and_clean import committed_bronze, run_date
        from common import lake

        self.write_bronze(self.sample())
        bronze, silver = lake.bronze_path(self.uri), lake.silver_path(self.uri)

        def run(force=False, min_age=3600):
            return run_date(self.spark, self.uri, DAY, committed_bronze(self.spark, bronze), "_greenhouse", force,
                            min_age, "test")

        first = run()
        self.assertEqual((first["status"], first["rows"], first["removed_duplicates"], first["invalid"],
                          first["conflicts"]), ("written", 4, 2, 2, 1))
        # Mỗi (date, greenhouse_id) một file.
        self.assertEqual(sorted(str(p.relative_to(pathlib.Path(self.tmp, "iot/silver/sensor_readings")))
                                for p in pathlib.Path(self.tmp, "iot/silver/sensor_readings").rglob("*.parquet")
                                if p.name.startswith("part-"))[0].split("/")[:2],
                         ["date=2026-12-06", "greenhouse_id=gh01"])
        manifest = json.loads(lake.read_text(self.spark, lake.silver_manifest_path(self.uri, DAY.isoformat())))
        self.assertEqual((manifest["silver"]["rows"], manifest["dedup"]["removed"], manifest["bronze"]["rows"]),
                         (4, 2, 8))
        self.assertEqual(run()["status"], "unchanged")
        self.assertEqual(run(force=True)["rows"], 4)  # ghi lại cho cùng kết quả
        self.assertEqual(self.spark.read.parquet(silver).filter(f"date = '{DAY}'").count(), 4)

        # Ngày trước có dữ liệu riêng; ghi đè ngày DAY không được đụng tới nó.
        self.assertEqual(run_date(self.spark, self.uri, date(2026, 12, 5), committed_bronze(self.spark, bronze),
                                  "_greenhouse", False, 3600, "test")["rows"], 1)
        # Bản tới trễ (file bronze mới của DAY): B0 thấy chữ ký đổi và ghi lại DAY.
        self.write_bronze([record(9, event("m-7"), ingest=INGEST + timedelta(hours=3))])
        late = run()
        self.assertEqual((late["status"], late["rows"]), ("written", 5))
        self.assertEqual(self.spark.read.parquet(silver).filter("date = '2026-12-05'").count(), 1)
        self.assertEqual(run_date(self.spark, self.uri, date(2026, 12, 7), committed_bronze(self.spark, bronze),
                                  "_greenhouse", False, 3600, "test")["status"], "empty")

    def test_old_orphans_are_removed_before_reading(self):
        from batch.compact_and_clean import committed_bronze, run_date
        from common import lake

        self.write_bronze(self.sample())
        bronze = lake.bronze_path(self.uri)
        committed = committed_bronze(self.spark, bronze)
        # File mồ côi: bản sao một file đã commit, không có trong danh sách commit, cũ 2 giờ.
        source = sorted(pathlib.Path(self.tmp, "iot/bronze").rglob("date=2026-12-06/sensor_type=temperature/*.parquet"))[0]
        orphan = source.with_name("part-99999-orphan.c000.snappy.parquet")
        shutil.copy(source, orphan)
        old = time.time() - 7200
        os.utime(orphan, (old, old))
        result = run_date(self.spark, self.uri, DAY, committed, "_greenhouse", False, 3600, "test")
        self.assertEqual(result["orphans_removed"], 1)
        self.assertFalse(orphan.exists())
        self.assertEqual(result["rows"], 4)  # không đọc bản trùng trong file mồ côi

    def test_daily_stats_reads_silver(self):
        from batch.compact_and_clean import committed_bronze, run_date
        from batch.daily_stats import day_window, read_silver, topology_keys
        from common import lake

        self.write_bronze(self.sample())
        committed = committed_bronze(self.spark, lake.bronze_path(self.uri))
        for day in (date(2026, 12, 5), DAY):
            run_date(self.spark, self.uri, day, committed, "_greenhouse", False, 3600, "test")
        start, end = day_window(DAY, TZ)  # 05/12 17:00Z – 06/12 17:00Z: gồm cả bản 05/12 23:00Z
        rows = read_silver(self.spark, lake.silver_path(self.uri), topology_keys(CATALOG), start, end).collect()
        self.assertEqual(sorted(r["message_id"] for r in rows), ["m-1", "m-2", "m-4", "m-5", "m-6"])
        self.assertEqual({r["zone_id"] for r in rows if r["sensor_type"] == "water_level"}, {"_greenhouse"})


if __name__ == "__main__":
    unittest.main()
