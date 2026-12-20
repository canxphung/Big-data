"""Lake trên object storage tương thích S3 (ADR-0014): Q1 ghi bronze kèm checkpoint, B0, retention và ghi manifest qua s3a://
cho cùng kết quả như trên HDFS.

Cần pyspark (image Spark) và một endpoint S3 dùng để thử; thiếu một trong hai thì bỏ qua:
    LAKE_S3_TEST_ENDPOINT   http://127.0.0.1:5000 (moto_server, MinIO) hoặc https://<account>.r2.cloudflarestorage.com
    LAKE_S3_TEST_BUCKET     bucket đã có sẵn; test chỉ ghi dưới thư mục riêng `it-<uuid>/` và xóa khi xong
    LAKE_S3_TEST_ACCESS_KEY_ID, LAKE_S3_TEST_SECRET_ACCESS_KEY
"""
import json
import os
import pathlib
import shutil
import sys
import tempfile
import time
import unittest
import uuid
from datetime import date

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))
sys.path.insert(0, str(HERE))

try:
    from pyspark.sql import SparkSession
except ImportError:
    SparkSession = None

from test_spark_bronze import KAFKA_SCHEMA, event, record  # noqa: E402

CATALOG = json.loads((ROOT / "packages/contracts/sensor_catalog.json").read_text(encoding="utf-8"))
TZ = CATALOG["topology"]["timezone"]
DAY = date(2026, 12, 6)
ENDPOINT = os.environ.get("LAKE_S3_TEST_ENDPOINT", "")


class KafkaStub:
    """Đứng thay `spark` trong start_q1: mọi option của nguồn Kafka bị bỏ qua, `load()` trả stream đọc thư mục Parquet có
    đúng schema của nguồn Kafka. Phần sau nguồn (bronze_rows, file sink, checkpoint) là code thật."""

    def __init__(self, spark, directory):
        self.spark, self.directory = spark, directory
        self.readStream = self

    def format(self, _name):
        return self

    def options(self, **_options):
        return self

    def option(self, _key, _value):
        return self

    def load(self):
        return self.spark.readStream.schema(KAFKA_SCHEMA).parquet(self.directory)


@unittest.skipIf(SparkSession is None, "cần pyspark (chạy trong image da_cnpm_242-spark)")
@unittest.skipUnless(ENDPOINT, "cần LAKE_S3_TEST_ENDPOINT trỏ tới kho S3 dùng để thử")
class S3LakeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from common import lake
        from common.transforms import catalog_frame

        cls.env = {"LAKE_URI": f"s3a://{os.environ['LAKE_S3_TEST_BUCKET']}/it-{uuid.uuid4().hex[:12]}/iot",
                   "LAKE_S3_ENDPOINT": ENDPOINT,
                   "LAKE_S3_ACCESS_KEY_ID": os.environ["LAKE_S3_TEST_ACCESS_KEY_ID"],
                   "LAKE_S3_SECRET_ACCESS_KEY": os.environ["LAKE_S3_TEST_SECRET_ACCESS_KEY"]}
        cls.uri = cls.env["LAKE_URI"]
        builder = (SparkSession.builder.master("local[2]").appName("s3-lake-test")
                   .config("spark.sql.session.timeZone", "UTC")
                   .config("spark.sql.shuffle.partitions", "2")
                   .config("spark.ui.enabled", "false"))
        cls.spark = lake.configure(builder, cls.env).getOrCreate()
        cls.spark.sparkContext.setLogLevel("ERROR")
        cls.catalog = catalog_frame(cls.spark, CATALOG).cache()

    @classmethod
    def tearDownClass(cls):
        from common import lake

        lake.delete(cls.spark, cls.uri.rsplit("/", 1)[0], recursive=True)
        cls.spark.stop()

    def run_q1(self, source):
        """Chạy Q1 tới khi đọc hết nguồn rồi dừng, như một lần khởi động lại container."""
        from streaming.bronze_stream import config_from_env, start_q1

        cfg = config_from_env(CATALOG, {**self.env, "Q1_TRIGGER_INTERVAL": "1 second"})
        query = start_q1(KafkaStub(self.spark, source), cfg, self.catalog)
        try:
            query.processAllAvailable()
        finally:
            query.stop()
        return query

    def compact(self, force=False):
        from batch.compact_and_clean import committed_bronze, run_date
        from common import lake

        committed = committed_bronze(self.spark, lake.bronze_path(self.uri))
        return committed, run_date(self.spark, self.uri, DAY, committed, "_greenhouse", force, 0, "test")

    def test_q1_checkpoint_b0_and_retention(self):
        from batch.compact_and_clean import read_bronze
        from batch.retention import clean_dataset
        from common import lake

        source = tempfile.mkdtemp(prefix="kafka-stub-")
        self.addCleanup(shutil.rmtree, source, True)

        def publish(records):
            self.spark.createDataFrame(records, KAFKA_SCHEMA).coalesce(1).write.mode("append").parquet(source)

        publish([record(0, event("m-1")), record(1, event("m-1")), record(2, event("m-2", value=999.0)),
                 record(3, b'{"broken')])
        self.run_q1(source)
        bronze = lake.bronze_path(self.uri)
        self.assertEqual(read_bronze(self.spark, bronze).count(), 4)

        # Khởi động lại từ checkpoint trên S3: chỉ đọc phần mới, không ghi lại phần cũ.
        publish([record(4, event("m-3"))])
        self.run_q1(source)
        self.run_q1(source)
        offsets = sorted(r["kafka_offset"] for r in read_bronze(self.spark, bronze).select("kafka_offset").collect())
        self.assertEqual(offsets, [0, 1, 2, 3, 4])

        # B0 với ngưỡng mồ côi 0 giây: file đã commit không bao giờ bị coi là mồ côi (đường dẫn khớp tuyệt đối với
        # `_spark_metadata`), còn file lạ thì bị xóa.
        stray = f"{bronze}/date={DAY}/sensor_type=temperature/part-stray.snappy.parquet"
        lake.write_text(self.spark, stray, "not parquet")
        time.sleep(1.1)  # mtime của S3 chỉ chính xác tới giây
        committed, result = self.compact()
        self.assertEqual((result["status"], result["rows"], result["orphans_removed"]), ("written", 2, 1))
        self.assertEqual(set(lake.list_files(self.spark, bronze)), committed)
        self.assertFalse(lake.exists(self.spark, stray))
        self.assertEqual(self.compact()[1]["status"], "unchanged")  # đọc lại được manifest đã ghi

        silver = lake.silver_path(self.uri)
        publish([record(5, event("m-4"))])
        self.run_q1(source)
        self.assertEqual(self.compact()[1]["rows"], 3)
        self.assertEqual(self.compact(force=True)[1]["status"], "written")  # ghi đè động không nhân đôi dòng
        self.assertEqual(sorted(r["message_id"] for r in self.spark.read.parquet(silver).collect()),
                         ["m-1", "m-3", "m-4"])
        self.assertEqual(lake.size_of(self.spark, silver)["files"] > 0, True)

        deleted = clean_dataset(self.spark, silver, 30, date(2027, 6, 1))["deleted"]
        self.assertEqual(len(deleted), 1)
        self.assertFalse(lake.has_files(self.spark, silver))


if __name__ == "__main__":
    unittest.main()
