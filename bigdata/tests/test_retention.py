import pathlib
import sys
import unittest
from datetime import date
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))

from batch import retention  # noqa: E402


class RetentionTest(unittest.TestCase):
    def test_only_valid_old_date_partitions_expire(self):
        names = ["date=2026-12-01", "date=2026-12-05", "date=2026-12-06", "date=not-a-date", "_spark_metadata"]
        self.assertEqual(retention.expired_dates(names, date(2026, 12, 5)), ["2026-12-01"])

    def test_retention_below_the_minimum_is_rejected(self):
        self.assertEqual(retention.check_days("BRONZE_RETENTION_DAYS", 0), 0)
        self.assertEqual(retention.check_days("BRONZE_RETENTION_DAYS", retention.MIN_DAYS), retention.MIN_DAYS)
        for bad in (-1, 1, retention.MIN_DAYS - 1):
            with self.assertRaises(ValueError):
                retention.check_days("SILVER_RETENTION_DAYS", bad)
        with self.assertRaises(ValueError):           # chặn trước khi khởi động Spark
            retention.main(["--bronze-days", "7", "--today", "2026-12-07"])

    def test_zero_disables_dataset(self):
        result = retention.clean_dataset(None, "hdfs://lake/silver", 0, date(2026, 12, 7))
        self.assertFalse(result["enabled"])
        self.assertEqual(result["deleted"], [])

    @patch("batch.retention.partition_dates", return_value=["date=2026-12-01", "date=2026-12-06"])
    @patch("batch.retention.lake.delete", return_value=True)
    def test_dry_run_does_not_delete(self, delete, partitions):
        result = retention.clean_dataset(None, "hdfs://lake/bronze/sensor_readings", 5, date(2026, 12, 7), True)
        self.assertEqual(result["deleted"], [])
        self.assertEqual(result["would_delete"], ["hdfs://lake/bronze/sensor_readings/date=2026-12-01"])
        delete.assert_not_called()

    @patch("batch.retention.partition_dates", return_value=["date=2026-12-01", "date=2026-12-06"])
    @patch("batch.retention.lake.delete", return_value=True)
    def test_delete_is_scoped_to_expired_partition(self, delete, partitions):
        result = retention.clean_dataset(None, "hdfs://lake/bronze/sensor_readings", 5, date(2026, 12, 7))
        self.assertEqual(result["deleted"], ["hdfs://lake/bronze/sensor_readings/date=2026-12-01"])
        delete.assert_called_once_with(None, "hdfs://lake/bronze/sensor_readings/date=2026-12-01", recursive=True)


if __name__ == "__main__":
    unittest.main()
