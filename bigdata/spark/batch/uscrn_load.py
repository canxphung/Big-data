"""Nạp số đo thật 5 phút của trạm khí hậu USCRN (NOAA) vào `{LAKE_URI}/backfills/{run_id}/` để đo quy mô nhánh lô (E8).

    spark-submit --master 'local[2]' batch/uscrn_load.py --dir .cache/datasets/uscrn --run-id uscrn-2024 \\
        --from 2024-01-01 --to 2025-01-01

Dữ liệu tải bằng `scripts/fetch_uscrn.py`. Đây là số đo NGOÀI TRỜI ở Mỹ, không phải nhà kính: dùng để thử nhánh lô với
nhiều dữ liệu thật, không dùng để kết luận về nhà kính. `status` (ngưỡng cây trồng, giờ Việt Nam) vì thế không có nghĩa.

Khác `backfill_ingest.py`: không qua Kafka (nhánh lô chỉ đọc lake), nên số đo ở đây KHÔNG gồm MQTT/bridge/Kafka. Phần còn
lại là code của hệ thống: mỗi số đo thành một bản tin `sensor_event.v1` trong `raw_envelope.v1` (JSON thật), qua
`bronze_rows` như Q1, rồi B0 (`run_date`) như lịch chạy hằng ngày.

Ánh xạ cột → catalog:
    temperature ← AIR_TEMPERATURE    °C
    humidity    ← RELATIVE_HUMIDITY  %
    light       ← SOLAR_RADIATION    W/m² × 122 → lux (Michael, Johnston & Moreno 2020: 1.000 W/m² nắng ngoài
                  trời ≈ 122 klx). Nắng trên khoảng 537 W/m² vượt 65.535 lux của catalog nên bị đánh `out_of_range`.
Không có số đo đất: cột SOIL_* của sản phẩm 5 phút trống. Ô thiếu (−9999, −99999) thì bỏ, không gửi. Giá trị khác gửi
nguyên văn, kể cả khi NOAA gắn cờ lỗi (flag 3); số ô bị gắn cờ ghi trong manifest.

Định danh:
- Trạm → zone: xếp theo mã WBAN của mọi trạm trong lượt, `ZONES_PER_GREENHOUSE` zone mỗi "nhà kính", từ gh31, để số
  partition (ngày, nhà kính) mỗi ngày gần với hệ thống thật (4 so với 3). Ánh xạ ghi trong manifest.
- `boot_id = backfill-{run_id}`, `dataset_id = uscrn-subhourly01`, `source = replay`, `ingest_channel = backfill`.
- Cột kafka_* của bronze ở đây là chỗ của số đo trong nguồn, không phải Kafka: topic = `file:<tên file>`, partition 0,
  offset = (phút 5 thứ mấy) × số cảm biến + thứ tự cảm biến, timestamp = giờ nạp.

Kỳ vọng đếm riêng từ file nguồn (trước khi tạo bản tin) rồi so với bronze và silver; kết quả và thời gian từng bước ghi
vào `{root}/_manifest.json`. Thoát 0 khi mọi kiểm tra đạt.
"""
import argparse
import gzip
import hashlib
import json
import logging
import math
import os
import pathlib
import sys
import time
from datetime import date, datetime, timedelta, timezone
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

if __package__ in (None, ""):  # chạy bằng spark-submit đường dẫn file
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from batch.backfill_ingest import RECORDS_PER_TASK, build_spark, check, utc_dates

log = logging.getLogger("uscrn_load")

DATASET_ID = "uscrn-subhourly01"
GREENHOUSE_START = 31         # simulator gh01–gh30, Intel Lab gh11–gh13, AGC gh21–gh22
ZONES_PER_GREENHOUSE = 40
STEP_S = 300                  # một dòng mỗi 5 phút
SOLAR_TO_LUX = 122.0
MISSING_BELOW = -9000.0       # −9999.0, −9999, −99999
# File có cột cố định độ rộng (README.txt mục 4; fetch_uscrn.py kiểm độ dài từng dòng): cắt theo vị trí nhanh hơn nhiều
# so với tách theo khoảng trắng. (ký tự đầu, đếm từ 1; số ký tự)
WBAN, UTC_DATE, UTC_TIME = (1, 5), (7, 8), (16, 4)
# (sensor_type, vị trí giá trị, vị trí cờ hoặc None, hệ số nhân)
COLUMNS: Tuple[Tuple[str, Tuple[int, int], Optional[Tuple[int, int]], float], ...] = (
    ("temperature", (58, 7), None, 1.0),
    ("humidity", (95, 5), (101, 1), 1.0),
    ("light", (74, 6), (81, 1), SOLAR_TO_LUX),
)
SENSORS = tuple(c[0] for c in COLUMNS)


# --- Phần thuần Python (test không cần Spark) ------------------------------------------------------

def select_files(directory: pathlib.Path, start: date, end: date) -> List[pathlib.Path]:
    """File trạm của các năm chạm [start, end). Dòng cuối của file năm N là 00:00 ngày 1/1 năm N+1, nên khoảng bắt đầu
    đúng ngày 1/1 thiếu một mốc đầu tiên mỗi trạm; không đọc cả file năm trước chỉ vì mốc đó."""
    years = range(start.year, (end - timedelta(days=1)).year + 1)
    return sorted(p for y in years for p in (directory / str(y)).glob("CRNS0101-05-*.txt.gz"))


def station_of(path: pathlib.Path) -> str:
    """Mã WBAN của trạm: cột đầu, dòng đầu."""
    with gzip.open(path, "rt", encoding="ascii") as handle:
        return handle.readline().split()[0]


def zone_map(wbans: Iterable[str], greenhouse_start: int = GREENHOUSE_START,
             zones: int = ZONES_PER_GREENHOUSE) -> Dict[str, Tuple[str, str]]:
    out = {}
    for i, wban in enumerate(sorted(set(wbans))):
        gh = greenhouse_start + i // zones
        if gh > 99:
            raise ValueError("quá nhiều trạm: mã nhà kính chỉ có hai chữ số")
        out[wban] = (f"gh{gh:02d}", f"z{i % zones + 1}")
    return out


def source_digest(index: Optional[dict], files: Sequence[pathlib.Path]) -> Optional[str]:
    """sha256 của (tên, sha256 nội dung) các file đã dùng, theo INDEX.json. Cùng digest là cùng dữ liệu nguồn."""
    known = (index or {}).get("files", {})
    names = sorted(f"{f.parent.name}/{f.name}" for f in files)
    if any(n not in known for n in names):
        return None
    return hashlib.sha256("\n".join(f"{n} {known[n]['sha256']}" for n in names).encode()).hexdigest()


def iso_ms(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def boot_id(run_id: str) -> str:
    return f"backfill-{run_id}"


def source_checks(expected: Mapping[str, Mapping[str, Mapping[str, int]]], bronze: Mapping[str, Mapping[str, int]],
                  silver: dict) -> List[Dict[str, object]]:
    """`expected`: ngày → cảm biến → {values, out_of_range} đếm từ file nguồn."""
    def total(sensor: str, field: str) -> int:
        return sum(day[sensor][field] for day in expected.values())

    valid = {d: sum(s["values"] - s["out_of_range"] for s in day.values()) for d, day in sorted(expected.items())}
    return [
        check("bronze_rows_by_sensor", {s: total(s, "values") for s in SENSORS if total(s, "values")},
              dict(bronze["by_sensor"])),
        check("bronze_invalid_by_reason",
              {k: v for k, v in {"out_of_range": sum(total(s, "out_of_range") for s in SENSORS)}.items() if v},
              dict(bronze["invalid_by_reason"])),
        check("silver_rows_by_date", {d: n for d, n in valid.items() if n},
              {d: n for d, n in silver["rows_by_date"].items() if n}),
        check("duplicates_removed", 0, silver["duplicates_removed"]),
    ]


# --- Spark -------------------------------------------------------------------------------------------

def source_frame(spark, files: Sequence[pathlib.Path], start: datetime, end: datetime):
    """File trạm → một dòng mỗi trạm mỗi 5 phút: file, wban, event_ts, giá trị (null nếu thiếu) và cờ từng cảm biến."""
    from pyspark.sql import functions as F

    line = F.col("value")
    cell = lambda at: F.trim(F.substring(line, *at))  # noqa: E731
    text = spark.read.text([f"file://{f.resolve()}" for f in files])
    columns = []
    for sensor, at, flag, scale in COLUMNS:
        raw = cell(at).cast("double")
        value = F.when(raw > MISSING_BELOW, F.round(raw * scale, 1) if scale != 1.0 else raw)
        columns.append(value.alias(sensor))
        columns.append((F.coalesce(cell(flag).cast("int"), F.lit(0)) if flag else F.lit(0)).alias(f"{sensor}_flag"))
    # Lọc theo ngày ngay trên chuỗi yyyyMMdd (so sánh chuỗi = so sánh ngày) trước khi đổi kiểu các cột còn lại.
    utc_date = F.substring(line, *UTC_DATE)
    text = text.filter((utc_date >= start.strftime("%Y%m%d")) & (utc_date <= end.strftime("%Y%m%d")))
    df = text.select(
        F.regexp_replace(F.element_at(F.split(F.input_file_name(), "/"), -1), r"\.gz$", "").alias("file"),
        F.substring(line, *WBAN).alias("wban"),
        F.to_timestamp(F.concat(utc_date, F.substring(line, *UTC_TIME)), "yyyyMMddHHmm").alias("event_ts"), *columns)
    return df.filter((F.col("event_ts") >= F.lit(start)) & (F.col("event_ts") < F.lit(end)))


def expected_counts(rows, catalog: dict) -> Tuple[Dict[str, Dict[str, Dict[str, int]]], Dict[str, int]]:
    """Đếm thẳng trên số đo nguồn, không qua bản tin JSON hay `_validate`: (ngày → cảm biến → số đếm, số ô có cờ lỗi)."""
    from pyspark.sql import functions as F

    ranges = {s["sensor_type"]: s["valid_range"] for s in catalog["sensors"]}
    aggs = []
    for s in SENSORS:
        bad = (F.col(s) < ranges[s]["min"]) | (F.col(s) > ranges[s]["max"])
        aggs += [F.count(s).alias(f"{s}_values"), F.count(F.when(bad, 1)).alias(f"{s}_bad"),
                 F.count(F.when(F.col(s).isNotNull() & (F.col(f"{s}_flag") != 0), 1)).alias(f"{s}_flagged")]
    out, flagged = {}, {s: 0 for s in SENSORS}
    for r in rows.groupBy(F.to_date("event_ts").alias("d")).agg(*aggs).collect():
        out[r["d"].isoformat()] = {s: {"values": r[f"{s}_values"], "out_of_range": r[f"{s}_bad"]} for s in SENSORS}
        for s in SENSORS:
            flagged[s] += r[f"{s}_flagged"]
    return out, flagged


def message_frame(rows, zones: Mapping[str, Tuple[str, str]], catalog: dict, run_id: str, ingest_time: str):
    """Số đo nguồn → DataFrame cột nguồn Kafka (`KAFKA_SOURCE_SCHEMA`), value là raw_envelope.v1 bọc sensor_event.v1."""
    from pyspark.sql import functions as F

    from common.transforms import EVENT_TIME_FORMAT

    units = {s["sensor_type"]: s["unit"] for s in catalog["sensors"]}
    lookup = F.create_map(*[F.lit(x) for wban, (gh, z) in zones.items() for x in (wban, f"{gh}-{z}")])
    zone = lookup[F.col("wban")]
    step = F.floor(F.unix_timestamp("event_ts") / STEP_S)
    readings = F.array(*[F.struct(F.lit(i).alias("i"), F.lit(s).alias("sensor_type"), F.lit(units[s]).alias("unit"),
                                  F.col(s).alias("value")) for i, s in enumerate(SENSORS)])
    boot = F.lit(boot_id(run_id))
    df = (rows.select("file", "wban", "event_ts", zone.alias("zone"), step.alias("step"),
                      F.explode(readings).alias("r"))
          .filter(F.col("r.value").isNotNull())
          .select("file", "event_ts", "step", F.split("zone", "-").alias("z"), "r.*",
                  F.concat_ws("-", "zone", "r.sensor_type").alias("device_id"),
                  F.md5(F.concat_ws("/", boot, "wban", F.col("step").cast("string"), "r.sensor_type")).alias("h")))
    # Dạng UUID như bản tin thật (36 ký tự ngẫu nhiên, gần như không nén được), nhưng suy từ nguồn nên nạp lại không đổi.
    message_id = F.concat_ws("-", *[F.substring("h", a, n) for a, n in ((1, 8), (9, 4), (13, 4), (17, 4), (21, 12))])
    payload = F.to_json(F.struct(
        F.lit(1).alias("schema_version"), message_id.alias("message_id"), F.col("device_id"),
        F.col("z")[0].alias("greenhouse_id"), F.col("z")[1].alias("zone_id"), F.lit("zone").alias("scope"),
        F.col("sensor_type"), F.col("value"), F.col("unit"),
        F.date_format("event_ts", EVENT_TIME_FORMAT).alias("event_time"), F.col("step").alias("seq"),
        boot.alias("boot_id"), F.lit(DATASET_ID).alias("dataset_id"), F.lit("replay").alias("source")))
    df = df.withColumn("payload", payload)
    null = lambda kind: F.lit(None).cast(kind)  # noqa: E731
    envelope = F.to_json(F.struct(
        F.lit(1).alias("envelope_version"), F.lit(ingest_time).alias("ingest_time"),
        F.lit("backfill").alias("ingest_channel"), F.lit(f"uscrn-load-{run_id}").alias("bridge_id"),
        null("string").alias("mqtt_topic"), null("int").alias("mqtt_qos"), null("boolean").alias("mqtt_retain"),
        null("boolean").alias("mqtt_dup"), F.col("device_id").alias("key"), F.lit("payload").alias("key_source"),
        null("string").alias("parse_error"), F.lit("text").alias("payload_encoding"),
        F.octet_length("payload").alias("payload_bytes"), F.lit(False).alias("payload_truncated"),
        F.col("payload")), {"ignoreNullFields": "false"})
    return df.select(
        F.col("device_id").cast("binary").alias("key"), envelope.cast("binary").alias("value"),
        F.concat(F.lit("file:"), "file").alias("topic"), F.lit(0).alias("partition"),
        (F.col("step") * len(SENSORS) + F.col("i")).cast("long").alias("offset"),
        F.lit(ingest_time).cast("timestamp").alias("timestamp"), F.lit(0).alias("timestampType"))


def load(spark, files: Sequence[pathlib.Path], run_id: str, start: datetime, end: datetime, root: str, catalog: dict,
         lake_version: str, ingest_time: str) -> dict:
    from pyspark.sql import functions as F

    from batch.compact_and_clean import committed_bronze, run_date
    from common import lake
    from common.transforms import BRONZE_COLUMNS, BRONZE_PARTITIONS, bronze_rows, catalog_frame

    stations: Dict[str, List[str]] = {}
    for f in files:
        stations.setdefault(station_of(f), []).append(f"{f.parent.name}/{f.name}")
    twice = {w: names for w, names in stations.items() if len({n.split("/")[0] for n in names}) != len(names)}
    if twice:
        raise ValueError(f"một mã WBAN có hai file trong cùng năm: {twice}")
    zones = zone_map(stations)
    rows = source_frame(spark, files, start, end)
    timings: Dict[str, float] = {}

    t = time.monotonic()
    expected, flagged = expected_counts(rows, catalog)
    timings["source_count"] = round(time.monotonic() - t, 1)
    records = sum(s["values"] for day in expected.values() for s in day.values())
    if not records:
        raise ValueError(f"không có số đo nào trong [{iso_ms(start)}, {iso_ms(end)})")

    t = time.monotonic()
    # Chia lại theo thời gian khi còn là số đo gọn (chưa thành JSON): mỗi task ghi vài ngày liền nhau, bronze có ít file.
    tasks = max(1, math.ceil(records / RECORDS_PER_TASK))
    messages = message_frame(rows.repartitionByRange(tasks, "event_ts"), zones, catalog, run_id, ingest_time)
    bronze_path = lake.bronze_path(root)
    (bronze_rows(messages, catalog_frame(spark, catalog), catalog["topology"]["timezone"]).select(*BRONZE_COLUMNS)
     .write.mode("overwrite").partitionBy(*BRONZE_PARTITIONS).parquet(bronze_path))
    timings["bronze"] = round(time.monotonic() - t, 1)

    t = time.monotonic()
    written = spark.read.parquet(bronze_path).groupBy("sensor_type", "quality", "error_reason").agg(
        F.count(F.lit(1)).alias("n")).collect()
    bronze = {"rows": sum(r["n"] for r in written), "by_sensor": {}, "invalid_by_reason": {},
              "files": lake.size_of(spark, bronze_path)}
    for r in written:
        bronze["by_sensor"][r["sensor_type"]] = bronze["by_sensor"].get(r["sensor_type"], 0) + r["n"]
        if r["quality"] != "valid":
            bronze["invalid_by_reason"][r["error_reason"]] = bronze["invalid_by_reason"].get(r["error_reason"], 0) + r["n"]
    timings["bronze_count"] = round(time.monotonic() - t, 1)

    t = time.monotonic()
    committed = committed_bronze(spark, bronze_path)
    scope_key = catalog["topology"]["greenhouse_scope_key"]
    results = [run_date(spark, root, date.fromisoformat(d), committed, scope_key, True, -1, lake_version)
               for d in utc_dates(iso_ms(start), iso_ms(end))]
    timings["silver"] = round(time.monotonic() - t, 1)
    silver = {"rows_by_date": {r["date"]: r.get("rows", 0) for r in results if r["status"] == "written"},
              "duplicates_removed": sum(r.get("removed_duplicates", 0) for r in results),
              "files": lake.size_of(spark, lake.silver_path(root)),
              "seconds_by_date": {r["date"]: r["duration_s"] for r in results if r["status"] == "written"}}
    silver["rows"] = sum(silver["rows_by_date"].values())
    checks = source_checks(expected, bronze, silver)
    return {"source": {"files": len(files), "stations": len(stations), "readings": records, "flagged": flagged,
                       "zones": {w: {"greenhouse_id": gh, "zone_id": z, "files": stations[w]}
                                 for w, (gh, z) in zones.items()}},
            "bronze": bronze, "silver": silver, "checks": checks, "ok": all(c["ok"] for c in checks),
            "timings_s": timings}


def main(argv=None) -> int:
    from common import lake
    from common.catalog import load_catalog

    parser = argparse.ArgumentParser(description="Nạp USCRN 5 phút vào lake để đo quy mô nhánh lô")
    parser.add_argument("--dir", default=os.environ.get("USCRN_DIR", "/datasets/uscrn"), type=pathlib.Path)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--from", dest="start", required=True, type=date.fromisoformat, help="ngày UTC đầu")
    parser.add_argument("--to", dest="end", required=True, type=date.fromisoformat, help="ngày UTC kết thúc, không gồm")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.end <= args.start:
        parser.error("--to phải sau --from")
    files = select_files(args.dir, args.start, args.end)
    if not files:
        log.error("Không có file trạm nào ở %s cho khoảng này; tải bằng `make uscrn-data YEARS=...`", args.dir)
        return 2

    catalog, contract = load_catalog(), lake.load_contract()
    root = lake.backfill_root(lake.lake_uri(), args.run_id)
    start, end = (datetime(d.year, d.month, d.day, tzinfo=timezone.utc) for d in (args.start, args.end))
    index = args.dir / "INDEX.json"
    digest = source_digest(json.loads(index.read_text(encoding="utf-8")) if index.is_file() else None, files)
    spark = build_spark("greenhouse-uscrn-load")
    started, now = time.monotonic(), iso_ms(datetime.now(timezone.utc))
    try:
        result = load(spark, files, args.run_id, start, end, root, catalog, contract["version"], now)
        report = {"dataset": f"backfills/{args.run_id}", "dataset_id": DATASET_ID, "source_digest": digest,
                  "lake_contract": contract["version"], "root": root, "ingested_at": now, "start": iso_ms(start),
                  "end": iso_ms(end), **result, "duration_s": round(time.monotonic() - started, 1)}
        lake.write_text(spark, f"{root}/_manifest.json", json.dumps(report, ensure_ascii=False, indent=1))
    finally:
        spark.stop()
    for c in report["checks"]:
        if c["ok"]:
            log.info("ĐẠT %s", c["name"])
        else:
            log.error("LỆCH %s: kỳ vọng %s, thực tế %s", c["name"], c["expected"], c["actual"])
    b, s = report["bronze"], report["silver"]
    log.info("%s: %d trạm, %d số đo → bronze %d dòng (%d file, %.1f MB, invalid %s) → silver %d dòng / %d ngày (%d file, "
             "%.1f MB); thời gian %s", args.run_id, report["source"]["stations"], report["source"]["readings"],
             b["rows"], b["files"]["files"], b["files"]["bytes"] / 1e6, b["invalid_by_reason"] or "-", s["rows"],
             len(s["rows_by_date"]), s["files"]["files"], s["files"]["bytes"] / 1e6, report["timings_s"])
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
