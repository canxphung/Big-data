"""Đường dẫn lake (packages/contracts/lake.json) và thao tác file qua Hadoop FileSystem của Spark.

Phần đường dẫn là Python thuần (test không cần Spark); các hàm nhận `spark` gọi JVM qua py4j, dùng được với mọi
scheme Hadoop hỗ trợ (hdfs://, file://, s3a:// nếu có connector).
"""
import json
import os
import re
from pathlib import Path
from typing import Dict, Mapping

DEFAULT_LAKE_URI = "hdfs://namenode:8020/iot"
_HERE = Path(__file__).resolve()


def load_contract(env: Mapping[str, str] = os.environ) -> dict:
    """packages/contracts/lake.json: LAKE_CONTRACT_PATH, bản trong image, rồi bản trong repo."""
    candidates = [Path(env["LAKE_CONTRACT_PATH"])] if env.get("LAKE_CONTRACT_PATH") else []
    candidates.append(Path("/opt/app/contracts/lake.json"))
    if len(_HERE.parents) > 3:
        candidates.append(_HERE.parents[3] / "packages" / "contracts" / "lake.json")
    for path in candidates:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    raise FileNotFoundError("Không tìm thấy lake.json; đặt LAKE_CONTRACT_PATH. Đã thử: "
                            + ", ".join(str(p) for p in candidates))


def lake_uri(env: Mapping[str, str] = os.environ) -> str:
    return (env.get("LAKE_URI") or DEFAULT_LAKE_URI).rstrip("/")


def bronze_path(uri: str) -> str:
    return f"{uri}/bronze/sensor_readings"


def silver_path(uri: str) -> str:
    return f"{uri}/silver/sensor_readings"


def silver_manifest_path(uri: str, day) -> str:
    return f"{uri}/silver/_manifests/sensor_readings/date={day}.json"


def backfill_root(uri: str, run_id: str) -> str:
    """Gốc lake của một lượt backfill: cùng cây bronze/silver/gold, tách khỏi realtime (lake.json
    backfills/{run_id})."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", run_id or ""):
        raise ValueError(f"run_id {run_id!r} không hợp lệ: chữ thường, số, gạch ngang, ≤ 40 ký tự")
    return f"{uri}/backfills/{run_id}"


def gold_path(uri: str, table: str) -> str:
    return f"{uri}/gold/{table}"


def b2_report_path(uri: str, day) -> str:
    return f"{uri}/gold/_reports/b2/day={day}.json"


def model_path(uri: str, name: str, version: str) -> str:
    """Một phiên bản model (lake.json models/{name}/{version})."""
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._-]{0,63}", version or ""):
        raise ValueError(f"version {version!r} không hợp lệ")
    return f"{uri}/models/{name}/{version}"


def _fs(spark, path: str):
    jvm = spark.sparkContext._jvm
    p = jvm.org.apache.hadoop.fs.Path(path)
    return p, p.getFileSystem(spark.sparkContext._jsc.hadoopConfiguration())


def exists(spark, path: str) -> bool:
    p, fs = _fs(spark, path)
    return bool(fs.exists(p))


def read_text(spark, path: str):
    """Nội dung file UTF-8, hoặc None nếu chưa có."""
    p, fs = _fs(spark, path)
    if not fs.exists(p):
        return None
    stream = fs.open(p)
    try:
        return spark.sparkContext._jvm.org.apache.commons.io.IOUtils.toString(stream, "UTF-8")
    finally:
        stream.close()


def write_text(spark, path: str, text: str) -> None:
    """Ghi đè cả file: ghi ra file tạm cạnh đó rồi đổi tên, người đọc không thấy file dở."""
    p, fs = _fs(spark, path)
    tmp = spark.sparkContext._jvm.org.apache.hadoop.fs.Path(f"{path}.tmp")
    out = fs.create(tmp, True)
    try:
        out.write(bytearray(text.encode("utf-8")))
    finally:
        out.close()
    if fs.exists(p):
        fs.delete(p, False)
    if not fs.rename(tmp, p):
        raise IOError(f"không đổi tên được {tmp} → {path}")


def list_files(spark, root: str, suffix: str = ".parquet") -> Dict[str, int]:
    """Mọi file đuôi `suffix` dưới `root` (đệ quy, bỏ `_spark_metadata`): đường dẫn đầy đủ → mtime (ms)."""
    p, fs = _fs(spark, root)
    if not fs.exists(p):
        return {}
    files = {}
    it = fs.listFiles(p, True)
    while it.hasNext():
        status = it.next()
        name = status.getPath().toString()
        if "/_spark_metadata/" not in name and name.endswith(suffix):
            files[name] = int(status.getModificationTime())
    return files


def has_files(spark, root: str, suffix: str = ".parquet") -> bool:
    """Có ít nhất một file đuôi `suffix` dưới `root` (dừng ở file đầu tiên). Thư mục rỗng hoặc chỉ có `_SUCCESS`
    (lake mới, ghi DataFrame rỗng) thì False: `spark.read.parquet` trên đó lỗi UNABLE_TO_INFER_SCHEMA."""
    p, fs = _fs(spark, root)
    if not fs.exists(p):
        return False
    it = fs.listFiles(p, True)
    while it.hasNext():
        name = it.next().getPath().toString()
        if "/_spark_metadata/" not in name and name.endswith(suffix):
            return True
    return False


def delete(spark, path: str, recursive: bool = False) -> bool:
    p, fs = _fs(spark, path)
    return bool(fs.delete(p, recursive))


def size_of(spark, path: str) -> Dict[str, int]:
    p, fs = _fs(spark, path)
    if not fs.exists(p):
        return {"files": 0, "bytes": 0}
    summary = fs.getContentSummary(p)
    return {"files": int(summary.getFileCount()), "bytes": int(summary.getLength())}
