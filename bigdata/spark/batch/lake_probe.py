"""Kiểm tra lake ghi/đọc/liệt kê/xóa được, bằng đúng cấu hình Spark của các job (thay hdfs_init khi lake ở cloud).

    spark-submit --master 'local[1]' batch/lake_probe.py

Ghi một file thử `{LAKE_URI}/.probe-<uuid>`, đọc lại, liệt kê, xóa; với s3a:// kiểm thêm trình quản lý checkpoint ghi được
object nguyên tử. Lỗi thì thoát 1 để Q1 và batch không khởi động trên một lake hỏng. Không in khóa truy cập.
"""
import logging
import pathlib
import sys
import uuid

if __package__ in (None, ""):  # chạy bằng spark-submit đường dẫn file
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from common import lake  # noqa: E402

log = logging.getLogger("lake_probe")


def probe(spark, uri: str) -> None:
    path, content = f"{uri}/.probe-{uuid.uuid4().hex}", "ghi thử"
    lake.write_text(spark, path, content)
    try:
        if lake.read_text(spark, path) != content:
            raise IOError(f"đọc lại {path} khác nội dung đã ghi")
        if path not in lake.list_files(spark, uri, suffix=path.rsplit("/", 1)[-1]):
            raise IOError(f"không thấy {path} khi liệt kê")
        if path.startswith("s3a://"):
            probe_checkpoint(spark, f"{path}-checkpoint")
    finally:
        lake.delete(spark, path)
    if lake.exists(spark, path):
        raise IOError(f"{path} vẫn còn sau khi xóa")


def probe_checkpoint(spark, path: str) -> None:
    """Cùng đường ghi với checkpoint và `_spark_metadata`: object chỉ hiện ra sau khi đóng stream."""
    jvm = spark.sparkContext._jvm
    target = jvm.org.apache.hadoop.fs.Path(path)
    manager = jvm.org.apache.spark.sql.execution.streaming.CheckpointFileManager.create(
        target.getParent(), spark._jsparkSession.sessionState().newHadoopConf())
    if manager.getClass().getName() != lake.S3_CHECKPOINT_MANAGER:
        raise RuntimeError(f"checkpoint đang dùng {manager.getClass().getName()}, cần {lake.S3_CHECKPOINT_MANAGER}")
    stream = manager.createAtomic(target, False)
    try:
        stream.write(bytearray(b"ok"))
        if manager.exists(target):
            raise IOError("checkpoint hiện ra trước khi ghi xong")
        stream.close()
        if not manager.exists(target):
            raise IOError("checkpoint không hiện ra sau khi đóng stream")
    finally:
        lake.delete(spark, path)


def main() -> int:
    from pyspark.sql import SparkSession

    uri = lake.lake_uri()
    spark = lake.configure(SparkSession.builder.appName("greenhouse-lake-probe")
                           # Sai địa chỉ/khóa thì báo lỗi trong khoảng một phút, không thử lại hàng chục phút.
                           .config("spark.hadoop.fs.s3a.attempts.maximum", "3")
                           .config("spark.hadoop.fs.s3a.retry.limit", "3")
                           .config("spark.ui.enabled", "false")).getOrCreate()
    spark.sparkContext.setLogLevel("ERROR")
    try:
        probe(spark, uri)
    except Exception as exc:  # noqa: BLE001 - lỗi nào cũng là lake chưa dùng được
        log.error("Lake %s chưa dùng được: %s", uri, " ".join(str(exc).split("\n\tat")[0].split()))
        return 1
    finally:
        spark.stop()
    log.info("Lake %s: ghi, đọc, liệt kê, checkpoint, xóa đều được", uri)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sys.exit(main())
