"""Q3 streaming: watermark và restart của `aggregate_1m` (gate G2 "watermark/restart tests").

`test_aggregate_1m_counts_each_message_once` dùng DataFrame tĩnh nên đi nhánh `dropDuplicates`. Ở đây chạy đúng nhánh
streaming (`withWatermark` + `dropDuplicatesWithinWatermark`) với foreachBatch, append mode và checkpoint như
`start_q3`; mỗi file trong thư mục nguồn là một micro-batch Kafka value. Kiểm:
- bản trùng `message_id` trong watermark chỉ đếm một lần, kể cả khi bản trùng tới sau khi query restart từ checkpoint;
- cửa sổ chỉ phát khi watermark qua cuối cửa sổ và phát đúng một lần, state cửa sổ còn sau restart;
- bản ghi tới sau watermark bị bỏ (Spark đếm numRowsDroppedByWatermark), không mở lại cửa sổ đã phát;
- checkpoint của phiên bản cũ (state loại trùng chỉ theo `message_id`) vẫn chạy tiếp được sau khi nâng cấp.

Cần pyspark; chạy trong image Spark (`make test-spark`).
"""
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from test_spark_transforms import CATALOG, TZ, SparkSession, event, kafka_value  # noqa: E402

WATERMARK = "2 minutes"  # mặc định Q3_WATERMARK của stream_processor


def reading(message_id, hhmmss, value):
    return event(message_id=message_id, event_time=f"2026-11-05T{hhmmss}Z", value=value)


@unittest.skipIf(SparkSession is None, "cần pyspark (chạy trong image da_cnpm_242-spark)")
class AggregateWatermarkRestartTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from common.transforms import catalog_frame

        cls.spark = (SparkSession.builder.master("local[1]").appName("q3-watermark-test")
                     .config("spark.sql.session.timeZone", "UTC")
                     .config("spark.sql.shuffle.partitions", "1")
                     .config("spark.ui.enabled", "false")
                     .getOrCreate())
        cls.spark.sparkContext.setLogLevel("ERROR")
        cls.catalog = catalog_frame(cls.spark, CATALOG)

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="q3-watermark-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.source, self.checkpoint = os.path.join(self.tmp, "in"), os.path.join(self.tmp, "checkpoint")
        os.makedirs(self.source)
        self.emitted = []  # dòng sensor_agg_1m foreachBatch nhận được, theo thứ tự batch

    def feed(self, *events):
        """Một file = một micro-batch. Ghi ngoài thư mục nguồn rồi rename để file source không đọc file đang ghi."""
        lines = [kafka_value(e) for e in events]
        self.assertTrue(all("\n" not in line for line in lines))
        name = f"{uuid.uuid4().hex}.txt"
        with open(os.path.join(self.tmp, name), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.rename(os.path.join(self.tmp, name), os.path.join(self.source, name))

    def start(self, aggregate=None):
        """Như start_q3: append mode, foreachBatch nhận agg_rows, checkpoint giữ offset, watermark và state."""
        from common.transforms import agg_rows, aggregate_1m, parse_readings

        def process(batch_df, batch_id):
            self.emitted.extend(r.asDict() for r in agg_rows(batch_df).collect())

        aggregate = aggregate or aggregate_1m

        readings = parse_readings(self.spark.readStream.text(self.source), self.catalog, TZ)
        return (aggregate(readings, "_greenhouse", WATERMARK).writeStream
                .outputMode("append")
                .foreachBatch(process)
                .option("checkpointLocation", self.checkpoint)
                .start())

    def windows(self, start):
        return [r for r in self.emitted if r["window_start"].isoformat() == f"2026-11-05T{start}"]

    def test_dedup_and_window_state_survive_restart_and_late_rows_are_dropped(self):
        duplicated = reading("m-a", "10:00:10", 20.0)

        # Lần chạy 1: bản trùng trong cùng batch. Watermark = 10:00:40 − 2 phút, chưa cửa sổ nào chốt.
        query = self.start()
        try:
            self.feed(duplicated, duplicated, reading("m-b", "10:00:40", 24.0))
            query.processAllAvailable()
        finally:
            query.stop()
        self.assertEqual(self.emitted, [])

        # Restart từ checkpoint, Kafka phát lại m-a (vẫn trong watermark): state dedup phải còn nên không đếm lại;
        # state cửa sổ phải còn m-b. m-d đẩy watermark lên 10:03:00 nên cửa sổ 10:00 chốt.
        query = self.start()
        try:
            self.feed(duplicated, reading("m-c", "10:00:50", 26.0), reading("m-d", "10:05:00", 30.0))
            query.processAllAvailable()
            [first] = self.windows("10:00:00")
            self.assertEqual((first["count"], first["min_value"], first["max_value"], first["is_final"]),
                             (3, 20.0, 26.0, True))
            self.assertAlmostEqual(first["avg_value"], 70.0 / 3)
            self.assertEqual(self.windows("10:05:00"), [])  # cửa sổ 10:05 chưa qua watermark

            # m-e (10:00:20) tới sau watermark 10:03:00: bị bỏ, cửa sổ 10:00 không phát lại.
            # m-f đẩy watermark lên 10:06:30 nên cửa sổ 10:05 chốt.
            self.feed(reading("m-e", "10:00:20", 22.0), reading("m-f", "10:08:30", 28.0))
            query.processAllAvailable()
            dropped = sum(op.get("numRowsDroppedByWatermark", 0)
                          for progress in query.recentProgress for op in progress.get("stateOperators", []))
        finally:
            query.stop()

        self.assertEqual(len(self.windows("10:00:00")), 1)
        [later] = self.windows("10:05:00")
        self.assertEqual((later["count"], later["avg_value"]), (1, 30.0))
        self.assertGreaterEqual(dropped, 1)
        self.assertEqual(self.windows("10:08:00"), [])  # chưa qua watermark, không phát sớm

    def test_resumes_from_checkpoint_that_deduplicated_by_message_id_only(self):
        """VM đang giữ checkpoint Q3 của bản cũ. Khóa state đổi kiểu thì Spark từ chối chạy tiếp và Q3 dừng hẳn."""
        from pyspark.sql import functions as F

        def aggregate_before_1_6(readings, scope_key, watermark):
            valid = (readings.filter(F.col("quality") == "valid").withWatermark("event_ts", watermark)
                     .dropDuplicatesWithinWatermark(["message_id"]))
            return (valid.groupBy(F.window("event_ts", "1 minute").alias("w"), F.col("greenhouse_id"),
                                  F.coalesce(F.col("zone_id"), F.lit(scope_key)).alias("zone_id"), F.col("sensor_type"))
                    .agg(F.avg("value").alias("avg_value"), F.min("value").alias("min_value"),
                         F.max("value").alias("max_value"), F.stddev_samp("value").alias("stddev_value"),
                         F.count(F.lit(1)).alias("count")))

        query = self.start(aggregate_before_1_6)
        try:
            self.feed(reading("1", "10:00:10", 20.0), reading("2", "10:00:20", 22.0))
            query.processAllAvailable()
        finally:
            query.stop()

        query = self.start()
        try:
            restarted = {**reading("1", "10:00:40", 24.0), "boot_id": "b2"}  # thiết bị khởi động lại, đếm lại từ 1
            self.feed(restarted, restarted, reading("3", "10:05:00", 30.0))
            query.processAllAvailable()
        finally:
            query.stop()
        [first] = self.windows("10:00:00")
        self.assertEqual((first["count"], first["avg_value"]), (3, 22.0))  # giữ cửa sổ dở của bản cũ, thêm đúng một bản


if __name__ == "__main__":
    unittest.main()
