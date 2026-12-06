"""B2 — feature theo giờ, tương quan, phát hiện bất thường và đánh giá theo ground truth (A06-04, ADR-0010).

    spark-submit --master 'local[2]' batch/correlation_anomaly.py [--date YYYY-MM-DD|today|yesterday] [--no-realtime]
    spark-submit --master 'local[2]' batch/correlation_anomaly.py --backfill RUN_ID [--date ...]

`--date` là ngày địa phương (`topology.timezone`, như B1); mặc định hôm qua. Cửa sổ là `B2_WINDOW_DAYS` ngày (mặc định
7) kết thúc ở ngày đó. Dữ liệu là silver (B0). Simulator sinh toàn bộ dữ liệu: mọi kết quả là trên dữ liệu giả lập.

1. **gold/hourly_features** (mọi ngày của cửa sổ, ghi đè theo `day`): mỗi (nhà kính, zone, giờ) một dòng. Mỗi cảm
   biến của catalog có mean/std/min/max, số mẫu `n` và `coverage` = n / floor(số giây đã có của giờ / period_s).
   Mực nước bồn (scope nhà kính) được join vào mọi zone của nhà kính. Lưới gồm mọi zone của topology trong các giờ nhà
   kính có dữ liệu: cảm biến hay zone thiếu thì n = 0, coverage = 0, mean = null (không điền 0). Giờ chưa đủ dữ liệu
   (giờ đang chạy) có `complete = false`.
2. **gold/correlation** (`day` = ngày chạy): Pearson của mean theo giờ cho từng cặp cảm biến, theo từng zone và gộp mọi
   zone (`*`), chỉ trên giờ complete; mỗi cặp dùng các giờ có cả hai giá trị (`n_hours`).
3. **gold/anomalies** (`day`): cờ của ba phương pháp trên ngày chạy.
   - `zscore_local`: điểm lệch khỏi cả hai bản kề (cùng chiều, lấy độ lệch nhỏ hơn) chia cho độ lệch chuẩn của sai phân
     bậc một trong 1 giờ trước đó của cùng thiết bị; > `B2_Z_THRESHOLD` (4). Bước nhảy thật (bơm bật, tưới) chỉ lệch
     một phía nên không bị đánh dấu.
   - `zscore_level`: |giá trị − trung bình 1 giờ trước| / độ lệch chuẩn 1 giờ trước (cách của thiết kế); giữ làm mốc
     so sánh.
   - `kmeans`: vector (mean, std, coverage của 10 cảm biến) mỗi zone-giờ complete, chuẩn hóa, KMeans với k chọn theo
     silhouette trong [B2_K_MIN, B2_K_MAX]; khoảng cách tới tâm cụm > phân vị `B2_KMEANS_QUANTILE` của cửa sổ. Cụm nhỏ
     hơn `B2_KMEANS_MIN_CLUSTER_FRAC` số zone-giờ không làm chuẩn (điểm trong đó đo tới tâm cụm lớn gần nhất).
   Độ lệch chuẩn có sàn `B2_SIGMA_FLOOR_FRAC` × độ rộng valid_range (cảm biến đứng yên, ví dụ lưu lượng 0 khi bơm tắt).
   Hai bản kề phải cách nhau không quá `stale_after_s` của catalog (sau lỗ dữ liệu thì không có bản kề).
4. **Đánh giá** (`batch/anomaly_eval.py`): nhãn từ bronze/ground_truth, chỉ các lượt simulator có nhãn. Cờ được gắn
   `gt_fault_id`/`gt_match`; **gold/anomaly_evaluation** (`day`) có precision/recall/F1 (FPR cho zone-giờ) của ba
   phương pháp và của luật realtime Q4 (Cassandra `iot.alerts`, bỏ qua bằng `--no-realtime`). Ground truth không dùng
   làm feature.
5. Báo cáo `gold/_reports/b2/day=D.json`: cửa sổ, số dòng sau lọc, thiếu dữ liệu, feature, seed, k/silhouette, ngưỡng,
   tolerance, metrics, phiên bản.

Chạy lại cùng ngày với cùng silver và ground truth cho cùng kết quả (seed cố định, ghi đè theo partition).

`--backfill RUN_ID` (ADR-0011): chạy trên lake của lượt (`{LAKE_URI}/backfills/RUN_ID`), không đọc cảnh báo realtime
(Q4 không xử lý backfill); lượt phải nạp đạt mọi kiểm tra. Không có `--date` (gọi bằng `python3`, không qua
spark-submit): lấy ngày của lượt theo `_manifest.json` (`--list-days`), chạy mỗi ngày một `spark-submit` riêng như
scheduler, rồi ghi báo cáo gộp. Một JVM chạy nhiều ngày 1,4 triệu bản tăng RAM dần tới khi vượt 2 GB của container
(đã bị kill sau ngày thứ hai); tiến trình điều phối không giữ JVM nào.

`--summary` (sau khi chạy) hoặc `--summary-only` (không chạy lại) ghi
`gold/_reports/b2/summary_{ngày đầu}_{ngày cuối}.json`: cộng số đếm của gold/anomaly_evaluation qua các ngày rồi
tính lại precision/recall/F1/FPR (không lấy trung bình các tỷ lệ).
"""
import argparse
import hashlib
import json
import logging
import math
import os
import pathlib
import platform
import sys
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

if __package__ in (None, ""):  # chạy bằng spark-submit đường dẫn file
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from batch import anomaly_eval as ev  # noqa: E402
from batch.daily_stats import day_window, parse_day, utc_days  # noqa: E402

log = logging.getLogger("correlation_anomaly")

# Cột của các bảng gold, đúng thứ tự trong packages/contracts/lake.json; `day` (partition) ở cuối.
HOURLY_KEY_COLUMNS = ("greenhouse_id", "zone_id", "hour_start", "hour_local", "covered_s", "complete",
                      "sensors_present")
HOURLY_STATS = ("mean", "std", "min", "max", "n", "coverage")
HOURLY_TAIL_COLUMNS = ("computed_at", "day")
CORRELATION_COLUMNS = ("window_start_day", "window_end_day", "greenhouse_id", "zone_id", "sensor_a", "sensor_b",
                       "pearson", "n_hours", "computed_at", "day")
ANOMALY_COLUMNS = ("anomaly_id", "method", "greenhouse_id", "zone_id", "sensor_type", "device_id", "message_id",
                   "boot_id", "event_time", "window_end", "value", "baseline", "scale", "score", "threshold", "cluster",
                   "gt_fault_id", "gt_fault", "gt_match", "computed_at", "day")
EVALUATION_COLUMNS = ("method", "target", "unit", "positives", "detected", "flags", "flags_matched",
                      "false_positives", "negatives", "precision", "recall", "f1", "fpr", "tolerance", "computed_at",
                      "day")
POINT_METHODS = ("zscore_local", "zscore_level")
DAY_LINE = "B2_DAY"  # tiền tố dòng ngày của --list-days
KMEANS_STATS = ("mean", "std", "coverage")
ALL = "*"

_ANOMALY_SCHEMA = ("anomaly_id string, method string, greenhouse_id string, zone_id string, sensor_type string, "
                   "device_id string, message_id string, boot_id string, event_time timestamp, window_end timestamp, "
                   "value double, baseline double, scale double, score double, threshold double, cluster int, "
                   "gt_fault_id string, gt_fault string, gt_match string, computed_at timestamp, day date")
_EVALUATION_SCHEMA = ("method string, target string, unit string, positives bigint, detected bigint, flags bigint, "
                      "flags_matched bigint, false_positives bigint, negatives bigint, precision double, "
                      "recall double, f1 double, fpr double, tolerance string, computed_at timestamp, day date")
_CORRELATION_SCHEMA = ("window_start_day date, window_end_day date, greenhouse_id string, zone_id string, "
                       "sensor_a string, sensor_b string, pearson double, n_hours bigint, computed_at timestamp, "
                       "day date")


@dataclass(frozen=True)
class B2Config:
    window_days: int = 7
    z_threshold: float = 4.0
    min_trailing: int = 10
    sigma_floor_frac: float = 0.001
    k_min: int = 4
    k_max: int = 8
    kmeans_quantile: float = 0.99
    kmeans_min_rows: int = 100
    kmeans_min_cluster_frac: float = 0.02
    seed: int = 42

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "B2Config":
        d = cls()
        cfg = cls(window_days=int(env.get("B2_WINDOW_DAYS", d.window_days)),
                  z_threshold=float(env.get("B2_Z_THRESHOLD", d.z_threshold)),
                  min_trailing=int(env.get("B2_MIN_TRAILING", d.min_trailing)),
                  sigma_floor_frac=float(env.get("B2_SIGMA_FLOOR_FRAC", d.sigma_floor_frac)),
                  k_min=int(env.get("B2_K_MIN", d.k_min)), k_max=int(env.get("B2_K_MAX", d.k_max)),
                  kmeans_quantile=float(env.get("B2_KMEANS_QUANTILE", d.kmeans_quantile)),
                  kmeans_min_rows=int(env.get("B2_KMEANS_MIN_ROWS", d.kmeans_min_rows)),
                  kmeans_min_cluster_frac=float(env.get("B2_KMEANS_MIN_CLUSTER_FRAC", d.kmeans_min_cluster_frac)),
                  seed=int(env.get("B2_SEED", d.seed)))
        if cfg.window_days < 1 or not 2 <= cfg.k_min <= cfg.k_max or not 0 < cfg.kmeans_quantile < 1:
            raise ValueError(f"cấu hình B2 không hợp lệ: {cfg}")
        return cfg


# --- Phần thuần Python (test không cần Spark) ------------------------------------------------------

def sensor_types(catalog: dict) -> List[str]:
    return [s["sensor_type"] for s in catalog["sensors"]]


def hourly_columns(catalog: dict) -> List[str]:
    return (list(HOURLY_KEY_COLUMNS) + [f"{s}_{stat}" for s in sensor_types(catalog) for stat in HOURLY_STATS]
            + list(HOURLY_TAIL_COLUMNS))


def kmeans_columns(catalog: dict) -> List[str]:
    return [f"{s}_{stat}" for s in sensor_types(catalog) for stat in KMEANS_STATS]


def sensor_pairs(catalog: dict) -> List[Tuple[str, str]]:
    names = sensor_types(catalog)
    return [(a, b) for i, a in enumerate(names) for b in names[i + 1:]]


def window_days(day: date, n: int) -> List[date]:
    return [day - timedelta(days=back) for back in range(n - 1, -1, -1)]


def sensor_params(catalog: dict, floor_frac: float) -> List[Dict[str, object]]:
    """Mỗi cảm biến: chu kỳ, khoảng cách tối đa giữa hai bản kề (stale_after_s) và sàn độ lệch chuẩn."""
    return [{"sensor_type": s["sensor_type"], "period_s": int(s["period_s"]),
             "max_gap_ms": int(s["stale_after_s"]) * 1000,
             "floor": floor_frac * (float(s["valid_range"]["max"]) - float(s["valid_range"]["min"]))}
            for s in catalog["sensors"]]


def anomaly_id(method: str, key: str, event_time: float) -> str:
    return hashlib.sha256(f"{method}|{key}|{event_time:.3f}".encode()).hexdigest()[:24]


def code_sha256() -> Dict[str, str]:
    """Định danh code chạy job (image không có git): sha256 của hai file B2."""
    here = pathlib.Path(__file__).resolve().parent
    return {name: hashlib.sha256((here / name).read_bytes()).hexdigest()[:16]
            for name in ("correlation_anomaly.py", "anomaly_eval.py")}


def _ts(epoch: Optional[float]) -> Optional[datetime]:
    return None if epoch is None else datetime.fromtimestamp(epoch, tz=timezone.utc)


def _iso(epoch: Optional[float]) -> Optional[str]:
    return None if epoch is None else _ts(epoch).isoformat(timespec="seconds").replace("+00:00", "Z")


def _clean(value):
    """NaN/inf → None (JSON và Parquet không chứa NaN của Pearson khi một cột hằng)."""
    return None if isinstance(value, float) and not math.isfinite(value) else value


def summarize_rows(rows: Iterable[Mapping]) -> List[Dict[str, object]]:
    """Dòng gold/anomaly_evaluation của nhiều ngày → mỗi (method, target, unit) một dòng: cộng số đếm (null nếu mọi
    ngày đều null) rồi tính lại tỷ lệ."""
    counts = ("positives", "detected", "flags", "flags_matched", "negatives")
    groups: Dict[Tuple[str, str, str], Dict[str, object]] = {}
    for r in rows:
        g = groups.setdefault((r["method"], r["target"], r["unit"]), {"days": 0, **{c: None for c in counts}})
        g["days"] += 1
        for c in counts:
            if r[c] is not None:
                g[c] = (g[c] or 0) + r[c]
    out = []
    for (method, target, unit), g in sorted(groups.items()):
        m = ev.scores(g["flags_matched"] or 0, g["flags"] or 0, g["detected"] or 0, g["positives"] or 0,
                      g["negatives"])
        out.append({"method": method, "target": target, "unit": unit, **g,
                    "false_positives": None if g["flags"] is None or g["flags_matched"] is None
                    else g["flags"] - g["flags_matched"],
                    "precision": m["precision"] if g["flags"] is not None else None,
                    "recall": m["recall"] if g["positives"] is not None else None,
                    "f1": m["f1"] if g["flags"] is not None and g["positives"] is not None else None,
                    "fpr": m["fpr"]})
    return out


def evaluation_rows(points: Mapping[str, Mapping], hours: Optional[Mapping], realtime: Optional[Mapping],
                    tolerance: Mapping) -> List[Dict[str, object]]:
    """Kết quả đối chiếu → dòng gold/anomaly_evaluation (chưa có computed_at, day)."""
    rows = []

    def row(method, target, unit, positives, detected, flags, matched, negatives, tol):
        m = ev.scores(matched or 0, flags or 0, detected or 0, positives or 0, negatives)
        rows.append({"method": method, "target": target, "unit": unit, "positives": positives, "detected": detected,
                     "flags": flags, "flags_matched": matched,
                     "false_positives": None if flags is None or matched is None else flags - matched,
                     "negatives": negatives, "precision": m["precision"] if flags is not None else None,
                     "recall": m["recall"] if positives is not None else None,
                     "f1": m["f1"] if flags is not None and positives is not None else None,
                     "fpr": m["fpr"], "tolerance": json.dumps(tol, ensure_ascii=False, sort_keys=True)})

    point_tol = {"match": "message_id (lỗi tức thời) hoặc thiết bị trong [start − t, end + t] (lỗi kéo dài)",
                 "point_tolerance_s": tolerance["point_tolerance_s"]}
    for method, summary in points.items():
        s = summary["spike"]
        row(method, "spike", "reading", s["positives"], s["detected"], s["flags"], s["flags_matched"], None, point_tol)
        a = summary["any_label"]
        row(method, "any_label", "reading", None, None, a["flags"], a["flags_matched"], None, point_tol)
    if hours is not None:
        hour_tol = {"positive": "zone-giờ giao một lỗi kéo dài của zone (node bồn nước: cả nhà kính)",
                    "min_labeled_hour_share": tolerance["min_labeled_hour_share"]}
        row("kmeans", "episode", "zone_hour", hours["tp"] + hours["fn"], hours["tp"], hours["tp"] + hours["fp"],
            hours["tp"], hours["fp"] + hours["tn"], hour_tol)
        for fault, s in hours["per_fault"].items():
            row("kmeans", fault, "zone_hour", s["positives"], s["detected"], None, None, None, hour_tol)
    if realtime is not None:
        total = {"positives": 0, "detected": 0, "flags": 0, "matched": 0}
        for rule, s in realtime["per_rule"].items():
            for k in total:
                total[k] += s[k]
            row("realtime", rule, "alert|label_unit", s["positives"], s["detected"], s["flags"], s["matched"], None,
                {"match": tolerance["rule_match"][rule], "late_s": tolerance["late_s"]})
        row("realtime", "all", "alert|label_unit", total["positives"], total["detected"], total["flags"],
            total["matched"], None, {"match": tolerance["rule_match"], "late_s": tolerance["late_s"]})
    return rows


# --- Spark -------------------------------------------------------------------------------------------

def read_silver(spark, path: str, start: datetime, end: datetime):
    from pyspark.sql import functions as F

    return (spark.read.parquet(path)
            .filter(F.col("date").isin(utc_days(start, end))
                    & (F.col("event_time") >= F.lit(start)) & (F.col("event_time") < F.lit(end)))
            .select("greenhouse_id", "zone_id", "sensor_type", "device_id", "message_id", "boot_id", "event_time",
                    "value"))


def hourly_features(rows, catalog: dict, cutoff: float, computed_at: datetime):
    """Silver → gold/hourly_features (cột theo `hourly_columns`). `cutoff`: event time mới nhất đã có (epoch)."""
    from pyspark.sql import functions as F

    topology = catalog["topology"]
    tz, scope_key = topology["timezone"], topology["greenhouse_scope_key"]
    zone_sensors = [s["sensor_type"] for s in catalog["sensors"] if s["scope"] == "zone"]
    gh_sensors = [s["sensor_type"] for s in catalog["sensors"] if s["scope"] == "greenhouse"]
    periods = {s["sensor_type"]: int(s["period_s"]) for s in catalog["sensors"]}
    zones = [f"z{z}" for z in range(1, int(topology["zones_per_greenhouse"]) + 1)]
    spark = rows.sparkSession

    stats = (rows.withColumn("hour_start", F.date_trunc("hour", "event_time"))
             .groupBy("greenhouse_id", "zone_id", "sensor_type", "hour_start")
             .agg(F.avg("value").alias("mean"), F.stddev_samp("value").alias("std"), F.min("value").alias("min"),
                  F.max("value").alias("max"), F.count(F.lit(1)).alias("n")))
    firsts = [F.first(stat).alias(stat) for stat in ("mean", "std", "min", "max", "n")]
    zone_wide = (stats.filter(F.col("zone_id") != scope_key).groupBy("greenhouse_id", "zone_id", "hour_start")
                 .pivot("sensor_type", zone_sensors).agg(*firsts))
    gh_wide = (stats.filter(F.col("zone_id") == scope_key).groupBy("greenhouse_id", "hour_start")
               .pivot("sensor_type", gh_sensors).agg(*firsts))
    # Bảng nhỏ dựng trong JVM: createDataFrame từ list Python bật worker Python (~150 MB) ngay đầu job.
    grid = (stats.select("greenhouse_id", "hour_start").distinct()
            .crossJoin(spark.range(1).select(F.explode(F.array(*[F.lit(z) for z in zones])).alias("zone_id"))))
    wide = (grid.join(zone_wide, ["greenhouse_id", "zone_id", "hour_start"], "left")
            .join(gh_wide, ["greenhouse_id", "hour_start"], "left"))

    covered = F.least(F.lit(3600), F.greatest(F.lit(0), F.floor(F.lit(cutoff) - F.col("hour_start").cast("double"))))
    wide = wide.withColumn("covered_s", covered.cast("int"))
    out = [F.col("greenhouse_id"), F.col("zone_id"), F.col("hour_start"),
           F.hour(F.from_utc_timestamp("hour_start", tz)).alias("hour_local"), F.col("covered_s"),
           (F.col("covered_s") == 3600).alias("complete")]
    present = F.lit(0)
    per_sensor = []
    for sensor in sensor_types(catalog):
        n = F.coalesce(F.col(f"{sensor}_n"), F.lit(0)).cast("long")
        expected = F.floor(F.col("covered_s") / F.lit(periods[sensor]))
        present = present + F.when(n > 0, 1).otherwise(0)
        per_sensor += [F.col(f"{sensor}_mean").cast("double").alias(f"{sensor}_mean"),
                       F.col(f"{sensor}_std").cast("double").alias(f"{sensor}_std"),
                       F.col(f"{sensor}_min").cast("double").alias(f"{sensor}_min"),
                       F.col(f"{sensor}_max").cast("double").alias(f"{sensor}_max"),
                       n.alias(f"{sensor}_n"),
                       F.when(expected > 0, n / expected).otherwise(F.lit(None).cast("double")).alias(
                           f"{sensor}_coverage")]
    return wide.select(*out, present.cast("int").alias("sensors_present"), *per_sensor,
                       F.lit(computed_at).cast("timestamp").alias("computed_at"),
                       F.to_date(F.from_utc_timestamp("hour_start", tz)).alias("day")).select(*hourly_columns(catalog))


def correlation_rows(features, catalog: dict, first_day: date, day: date, computed_at: datetime) -> List[Dict]:
    """Pearson theo cặp trên mean theo giờ (giờ complete), từng zone và gộp."""
    from pyspark.sql import functions as F

    pairs = sensor_pairs(catalog)
    aggs = []
    for i, (a, b) in enumerate(pairs):
        ca, cb = F.col(f"{a}_mean"), F.col(f"{b}_mean")
        aggs += [F.corr(ca, cb).alias(f"c{i}"), F.count(F.when(ca.isNotNull() & cb.isNotNull(), 1)).alias(f"n{i}")]
    usable = features.filter("complete")
    groups = [((r["greenhouse_id"], r["zone_id"]), r) for r in usable.groupBy("greenhouse_id", "zone_id").agg(*aggs)
              .orderBy("greenhouse_id", "zone_id").collect()]
    groups.append(((ALL, ALL), usable.agg(*aggs).first()))
    out = []
    for (gh, zone), r in groups:
        for i, (a, b) in enumerate(pairs):
            out.append({"window_start_day": first_day, "window_end_day": day, "greenhouse_id": gh, "zone_id": zone,
                        "sensor_a": a, "sensor_b": b, "pearson": _clean(r[f"c{i}"]), "n_hours": int(r[f"n{i}"] or 0),
                        "computed_at": computed_at, "day": day})
    return out


def params_frame(spark, catalog: dict, floor_frac: float):
    """`sensor_params` thành DataFrame dựng trong JVM (không qua worker Python)."""
    from pyspark.sql import functions as F

    rows = [F.struct(F.lit(p["sensor_type"]).alias("sensor_type"), F.lit(p["period_s"]).cast("int").alias("period_s"),
                     F.lit(p["max_gap_ms"]).cast("long").alias("max_gap_ms"),
                     F.lit(p["floor"]).cast("double").alias("floor"))
            for p in sensor_params(catalog, floor_frac)]
    return spark.range(1).select(F.inline(F.array(*rows)))


def point_scores(rows, params, start: datetime, end: datetime, cfg: B2Config):
    """Điểm z của mọi bản tin trong [start, end). `rows` phải có thêm 1 giờ trước `start` (cửa sổ trượt) và ít phút
    sau `end` (bản kề sau). Cửa sổ trượt [t − 1 h, t) không gồm chính bản tin đang chấm."""
    from pyspark.sql import Window
    from pyspark.sql import functions as F

    x = (rows.join(F.broadcast(params), "sensor_type")
         .withColumn("ts_ms", F.expr("unix_micros(event_time) div 1000")))
    w = Window.partitionBy("device_id").orderBy("ts_ms")
    trail = w.rangeBetween(-3_600_000, -1)
    x = (x.withColumn("prev", F.lag("value").over(w)).withColumn("prev_gap", F.col("ts_ms") - F.lag("ts_ms").over(w))
         .withColumn("next", F.lead("value").over(w)).withColumn("next_gap", F.lead("ts_ms").over(w) - F.col("ts_ms")))
    x = (x.withColumn("d1", F.when(F.col("prev_gap") <= F.col("max_gap_ms"), F.col("value") - F.col("prev")))
         .withColumn("d2", F.when(F.col("next_gap") <= F.col("max_gap_ms"), F.col("value") - F.col("next"))))
    x = (x.withColumn("lvl_mean", F.avg("value").over(trail)).withColumn("lvl_std", F.stddev_samp("value").over(trail))
         .withColumn("lvl_n", F.count("value").over(trail))
         .withColumn("diff_std", F.stddev_samp("d1").over(trail)).withColumn("diff_n", F.count("d1").over(trail)))
    x = x.filter((F.col("event_time") >= F.lit(start)) & (F.col("event_time") < F.lit(end)))
    same_side = (F.signum("d1") == F.signum("d2")) & (F.col("d1") != 0)
    iso = F.when(F.col("d1").isNotNull() & F.col("d2").isNotNull(),
                 F.when(same_side, F.least(F.abs("d1"), F.abs("d2"))).otherwise(F.lit(0.0)))
    local_scale = F.greatest(F.coalesce(F.col("diff_std"), F.lit(0.0)), F.col("floor"))
    level_scale = F.greatest(F.coalesce(F.col("lvl_std"), F.lit(0.0)), F.col("floor"))
    return (x.withColumn("local_scale", local_scale).withColumn("level_scale", level_scale)
            .withColumn("z_local", F.when((F.col("diff_n") >= cfg.min_trailing) & iso.isNotNull(), iso / local_scale))
            .withColumn("local_base", (F.col("prev") + F.col("next")) / 2)
            .withColumn("z_level", F.when(F.col("lvl_n") >= cfg.min_trailing,
                                          F.abs(F.col("value") - F.col("lvl_mean")) / level_scale)))


def point_flags(scored, spike_ids: Sequence[str], cfg: B2Config) -> Tuple[Dict[str, object], List[Dict]]:
    """Một lượt quét: số bản đã chấm theo phương pháp, cờ, và spike (mẫu số recall) có trong silver."""
    from pyspark.sql import functions as F

    def flag(method, z, base, scale):
        return F.collect_list(F.when(z > cfg.z_threshold, F.struct(
            F.lit(method).alias("method"), "greenhouse_id", "zone_id", "sensor_type", "device_id", "message_id",
            "boot_id", F.col("event_time").cast("double").alias("event_time"), "value", base.alias("baseline"),
            scale.alias("scale"), z.alias("score"))))

    spike = F.col("message_id").isin(list(spike_ids)) if spike_ids else F.lit(False)
    r = scored.agg(
        F.count(F.lit(1)).alias("readings"), F.count("z_local").alias("scored_local"),
        F.count("z_level").alias("scored_level"),
        flag("zscore_local", F.col("z_local"), F.col("local_base"), F.col("local_scale")).alias("f_local"),
        flag("zscore_level", F.col("z_level"), F.col("lvl_mean"), F.col("level_scale")).alias("f_level"),
        F.collect_list(F.when(spike, F.struct("message_id", "boot_id"))).alias("spikes")).first()
    counts = {"readings": r["readings"],
              "scored": {"zscore_local": r["scored_local"], "zscore_level": r["scored_level"]},
              "spikes_in_silver": [(s["message_id"], s["boot_id"]) for s in r["spikes"]]}
    flags = [f.asDict() for f in r["f_local"]] + [f.asDict() for f in r["f_level"]]
    return counts, flags


def kmeans_scores(features, catalog: dict, day: date, cfg: B2Config) -> Tuple[Optional[List[Dict]], Dict]:
    """KMeans trên zone-giờ complete của cửa sổ; trả mọi zone-giờ của `day` (cluster, khoảng cách, cờ) và thông tin
    mô hình. Thiếu dữ liệu thì (None, lý do)."""
    from pyspark.ml.clustering import KMeans
    from pyspark.ml.evaluation import ClusteringEvaluator
    from pyspark.ml.feature import StandardScaler, VectorAssembler
    from pyspark.ml.functions import vector_to_array
    from pyspark.sql import functions as F

    cols = kmeans_columns(catalog)
    full = F.col("complete")
    for sensor in sensor_types(catalog):
        full = full & (F.col(f"{sensor}_n") >= 2)
    total = features.count()
    usable = features.filter(full)
    n = usable.count()
    info: Dict[str, object] = {"features": cols, "zone_hours": total, "usable": n,
                               "skipped": {"incomplete_hour_or_missing_sensor": total - n}}
    if n < max(cfg.kmeans_min_rows, cfg.k_max * 10):
        info["status"] = f"bỏ qua: {n} zone-giờ đủ dữ liệu < {max(cfg.kmeans_min_rows, cfg.k_max * 10)}"
        return None, info
    keys = ["greenhouse_id", "zone_id", "hour_start", "day"]
    assembled = VectorAssembler(inputCols=cols, outputCol="raw").transform(usable.select(*keys, *cols))
    scaled = (StandardScaler(inputCol="raw", outputCol="features", withMean=True, withStd=True).fit(assembled)
              .transform(assembled).select(*keys, "features").persist())
    try:
        evaluator = ClusteringEvaluator(featuresCol="features", predictionCol="cluster")
        silhouettes, best = {}, None
        for k in range(cfg.k_min, cfg.k_max + 1):
            model = KMeans(k=k, seed=cfg.seed, maxIter=50, featuresCol="features", predictionCol="cluster").fit(scaled)
            score = evaluator.evaluate(model.transform(scaled))
            silhouettes[k] = round(score, 4)
            if best is None or score > best[1]:
                best = (k, score, model)
        k, score, model = best
        centers = [c.tolist() for c in model.clusterCenters()]
        sizes = {r["cluster"]: r["count"] for r in model.transform(scaled).groupBy("cluster").count().collect()}
        # Cụm quá nhỏ (vd. một zone-giờ lạ chiếm riêng một tâm) không làm chuẩn: điểm trong đó đo tới tâm cụm lớn gần
        # nhất, nếu không khoảng cách tới tâm của chính nó gần 0 và điểm lạ nhất lại không bị đánh dấu.
        min_size = max(2, math.ceil(cfg.kmeans_min_cluster_frac * n))
        large = sorted(c for c, size in sizes.items() if size >= min_size) or sorted(sizes)
        # Khoảng cách tính trong JVM (hàm mảng của Spark SQL), không dùng Python UDF: worker Python của UDF giữ thêm
        # ~300 MB tới hết job, đủ đẩy container 2 GB tới OOM với một ngày 1,4 triệu bản.
        literal = lambda c: F.array(*[F.lit(float(v)) for v in c])  # noqa: E731
        point = F.col("point")
        norm = lambda c: F.sqrt(F.aggregate(F.zip_with(point, c, lambda a, b: (a - b) * (a - b)),  # noqa: E731
                                            F.lit(0.0), lambda acc, x: acc + x))
        own = norm(F.element_at(F.array(*[literal(c) for c in centers]), F.col("cluster") + 1))
        nearest_large = F.array_min(F.transform(F.array(*[literal(centers[j]) for j in large]), norm))
        scored = (model.transform(scaled).withColumn("point", vector_to_array("features"))
                  .withColumn("distance", F.when(F.col("cluster").isin(large), own).otherwise(nearest_large))
                  .persist())
        threshold = scored.approxQuantile("distance", [cfg.kmeans_quantile], 0.0)[0]
        rows = [{"greenhouse_id": r["greenhouse_id"], "zone_id": r["zone_id"], "hour_start": r["hour_start"],
                 "cluster": int(r["cluster"]), "distance": float(r["distance"]),
                 "flagged": bool(r["distance"] > threshold)}
                for r in scored.filter(F.col("day") == F.lit(day))
                .select("greenhouse_id", "zone_id", F.col("hour_start").cast("double").alias("hour_start"), "cluster",
                        "distance").collect()]
        scored.unpersist()
    finally:
        scaled.unpersist()
    info.update(status="ok", k=k, silhouette=round(score, 4), silhouettes=silhouettes, seed=cfg.seed,
                quantile=cfg.kmeans_quantile, distance_threshold=threshold,
                cluster_sizes=dict(sorted(sizes.items())), min_cluster_size=min_size,
                small_clusters=sorted(c for c in sizes if c not in large),
                flagged_in_day=sum(r["flagged"] for r in rows))
    return rows, info


def read_ground_truth(spark, path: str, start: datetime, end: datetime) -> List[Dict]:
    """Bản ghi ground truth hợp lệ có thể chạm [start, end): nhãn tức thời trong ngày, bản start/end của lỗi kéo dài
    bắt đầu từ 1 ngày trước. Bỏ bản trùng at-least-once theo (boot_id, fault_id, phase). Không gom nhãn tức thời của
    ngày khác về driver (backfill có ~24 nghìn nhãn mỗi ngày)."""
    from pyspark.sql import functions as F

    from common import lake

    if not lake.exists(spark, path):
        return []
    rows = (spark.read.parquet(path)
            .filter(F.col("date").isin(utc_days(start - timedelta(days=1), end)) & (F.col("quality") == "valid")
                    & (F.col("start_time") < F.lit(end))
                    & ((F.col("phase") != "instant") | (F.col("start_time") >= F.lit(start))))
            .dropDuplicates(["boot_id", "fault_id", "phase"])
            .select("fault_id", "fault", "phase", "trigger", "run_id", "boot_id", "greenhouse_id", "zone_id",
                    "sensor_type", "device_ids", "message_ids", F.col("start_time").cast("double").alias("start"),
                    F.col("end_time").cast("double").alias("end"), "expected", "details").collect())
    return [r.asDict() for r in rows]


def read_alerts(spark, keyspace: str, greenhouses: Sequence[str], start: datetime, end: datetime) -> List[Dict]:
    """Cảnh báo Q4 (Cassandra `iot.alerts`, `event_time` = started_at, `day` = ngày UTC của started_at)."""
    from pyspark.sql import functions as F

    rows = (spark.read.format("org.apache.spark.sql.cassandra").options(keyspace=keyspace, table="alerts").load()
            .filter(F.col("greenhouse_id").isin(list(greenhouses)) & F.col("day").isin(utc_days(start, end))
                    & (F.col("event_time") >= F.lit(start)) & (F.col("event_time") < F.lit(end)))
            .select("alert_id", "greenhouse_id", "zone_id", "device_id", "sensor_type", "rule", "severity",
                    F.col("event_time").cast("double").alias("started_at"),
                    F.col("resolved_at").cast("double").alias("resolved_at"), "resolved").collect())
    return [r.asDict() for r in rows]


def write_day(spark, rows: List[Dict], schema: str, columns: Sequence[str], path: str, day: date) -> int:
    """Ghi đè partition `day` bằng `rows`; không có dòng nào thì xóa partition cũ (ghi đè động không xóa)."""
    from common import lake

    if not rows:
        lake.delete(spark, f"{path}/day={day.isoformat()}", recursive=True)
        return 0
    (spark.createDataFrame([tuple(r.get(c) for c in columns) for r in rows], schema).coalesce(1)
     .write.mode("overwrite").option("partitionOverwriteMode", "dynamic").partitionBy("day").parquet(path))
    return len(rows)


def run_day(spark, catalog: dict, uri: str, day: date, cfg: B2Config, realtime: bool, keyspace: str,
            lake_version: str, computed_at: Optional[datetime] = None) -> Dict[str, object]:
    from pyspark.sql import functions as F

    from common import lake

    started = time.monotonic()
    computed_at = computed_at or datetime.now(timezone.utc)
    topology = catalog["topology"]
    tz = topology["timezone"]
    periods = {s["sensor_type"]: int(s["period_s"]) for s in catalog["sensors"]}
    days = window_days(day, cfg.window_days)
    win_start, _ = day_window(days[0], tz)
    start, end = day_window(day, tz)
    if computed_at <= start:
        raise ValueError(f"{day} chưa bắt đầu theo giờ {tz}")
    silver = lake.silver_path(uri)
    timings: Dict[str, float] = {}

    def lap(name: str, since: float) -> float:
        now = time.monotonic()
        timings[name] = round(now - since, 1)
        return now

    # 1. Feature theo giờ cho cả cửa sổ.
    t = time.monotonic()
    window_rows = read_silver(spark, silver, win_start, end)
    span = (window_rows.groupBy("boot_id").agg(F.min("event_time").cast("double").alias("first"),
                                               F.max("event_time").cast("double").alias("last")).collect())
    boots = {r["boot_id"]: (r["first"], r["last"]) for r in span}
    if not boots:
        return {"day": day.isoformat(), "status": "empty", "window": [d.isoformat() for d in days]}
    cutoff = max(last for _, last in boots.values())
    features_path = lake.gold_path(uri, "hourly_features")
    (hourly_features(window_rows, catalog, cutoff, computed_at).repartition("day")
     .write.mode("overwrite").option("partitionOverwriteMode", "dynamic").partitionBy("day").parquet(features_path))
    features = (spark.read.parquet(features_path).filter(F.col("day").isin(days)).persist())
    t = lap("hourly_features", t)
    try:
        missing = features.filter(F.col("day") == F.lit(day)).agg(
            F.count(F.lit(1)).alias("zone_hours"), F.sum(F.when(F.col("complete"), 1).otherwise(0)).alias("complete"),
            *[F.sum(F.when(F.col(f"{s}_n") == 0, 1).otherwise(0)).alias(s) for s in sensor_types(catalog)]).first()
        window_hours = features.groupBy("day").count().orderBy("day").collect()

        # 2. Tương quan.
        correlations = correlation_rows(features, catalog, days[0], day, computed_at)
        t = lap("correlation", t)

        # 3. KMeans theo zone-giờ.
        hours, kmeans_info = kmeans_scores(features, catalog, day, cfg)
        t = lap("kmeans", t)
    finally:
        features.unpersist()

    # 4. Nhãn và z-score của ngày.
    labels = ev.build_labels(read_ground_truth(spark, f"{uri}/bronze/ground_truth", start, end), boots)
    labels_day = [l for l in labels if l["start"] < end.timestamp()
                  and (l["end"] if l["end"] is not None else math.inf) >= start.timestamp()]
    in_range_spikes = [l for l in labels_day if l["fault"] == "spike" and not l["details"].get("extreme")
                       and start.timestamp() <= l["start"] < end.timestamp() and l["message_ids"]]
    params = params_frame(spark, catalog, cfg.sigma_floor_frac)
    context = read_silver(spark, silver, start - timedelta(hours=1), end + timedelta(minutes=10))
    counts, flags = point_flags(point_scores(context, params, start, end, cfg),
                                [l["message_ids"][0] for l in in_range_spikes], cfg)
    t = lap("zscore", t)

    # 5. Đánh giá trong phạm vi lượt chạy có nhãn.
    labeled = ev.labeled_boots(labels)
    scope = ev.intervals_of(boots, labeled)
    # Nhãn và cảnh báo cùng phạm vi: lượt chạy có nhãn, tới event time cuối cùng đã vào silver (B0 trễ tới 15 phút).
    labels_eval = [l for l in labels_day if ev.in_scope(l["start"], scope)]
    restarts = ev.restart_windows(boots, max(periods.values()))
    tolerance = ev.tolerance_table()
    in_scope = [f for f in flags if f["boot_id"] in labeled]
    matched = ev.match_points(in_scope, labels_eval)
    spike_present = {m for m, boot in counts["spikes_in_silver"] if boot in labeled}
    points = {m: ev.point_summary([f for f in matched if f["method"] == m], spike_present) for m in POINT_METHODS}
    hour_eval = ev.hour_summary(hours, labels_eval, scope, cutoff) if hours is not None else None
    realtime_eval, realtime_note = None, "tắt (--no-realtime)"
    if realtime:
        try:
            greenhouses = [f"gh{g:02d}" for g in range(1, int(topology["greenhouses"]) + 1)]
            alerts = read_alerts(spark, keyspace, greenhouses, start, end)
            realtime_eval = ev.match_alerts(alerts, labels_eval, scope, restarts, cutoff)
            realtime_eval["alerts_read"] = len(alerts)
            realtime_note = "ok"
        except Exception as exc:  # Cassandra không chạy: vẫn ghi phần còn lại, báo rõ trong báo cáo.
            log.warning("B2 %s: không đọc được cảnh báo Cassandra (%s), bỏ phần realtime", day, exc)
            realtime_note = f"lỗi đọc Cassandra: {type(exc).__name__}"
    t = lap("evaluation", t)

    # 6. Ghi gold.
    anomalies = []
    outside = [dict(f, gt_fault_id=None, gt_fault=None, gt_match="out_of_scope")
               for f in flags if f["boot_id"] not in labeled]
    for f in matched + outside:
        anomalies.append({**{c: f.get(c) for c in ANOMALY_COLUMNS}, "anomaly_id": anomaly_id(
            f["method"], f["device_id"], f["event_time"]), "event_time": _ts(f["event_time"]),
            "window_end": None, "threshold": cfg.z_threshold, "cluster": None, "computed_at": computed_at,
            "day": day})
    if hours is not None:
        evaluated = {(h["greenhouse_id"], h["zone_id"], h["hour_start"]) for h in hour_eval["hours"]}
        for h in hours:
            if not h["flagged"]:
                continue
            key = (h["greenhouse_id"], h["zone_id"], h["hour_start"])
            label = ev.hour_label(h, labels_eval, cutoff) if key in evaluated else None
            anomalies.append({
                "anomaly_id": anomaly_id("kmeans", f"{h['greenhouse_id']}-{h['zone_id']}", h["hour_start"]),
                "method": "kmeans", "greenhouse_id": h["greenhouse_id"], "zone_id": h["zone_id"],
                "sensor_type": None, "device_id": None, "message_id": None, "boot_id": None,
                "event_time": _ts(h["hour_start"]), "window_end": _ts(h["hour_start"] + ev.HOUR_S), "value": None,
                "baseline": None, "scale": None, "score": h["distance"],
                "threshold": kmeans_info["distance_threshold"], "cluster": h["cluster"],
                "gt_fault_id": label["fault_id"] if label else None, "gt_fault": label["fault"] if label else None,
                "gt_match": ("interval" if label else None) if key in evaluated else "out_of_scope",
                "computed_at": computed_at, "day": day})
    evaluation = [dict(r, computed_at=computed_at, day=day)
                  for r in evaluation_rows(points, hour_eval, realtime_eval, tolerance)]
    written = {
        "correlation": write_day(spark, correlations, _CORRELATION_SCHEMA, CORRELATION_COLUMNS,
                                 lake.gold_path(uri, "correlation"), day),
        "anomalies": write_day(spark, anomalies, _ANOMALY_SCHEMA, ANOMALY_COLUMNS, lake.gold_path(uri, "anomalies"),
                               day),
        "anomaly_evaluation": write_day(spark, evaluation, _EVALUATION_SCHEMA, EVALUATION_COLUMNS,
                                        lake.gold_path(uri, "anomaly_evaluation"), day)}
    t = lap("write", t)

    # 7. Báo cáo.
    report = {
        "job": "B2 correlation_anomaly", "lake_root": uri, "lake_contract": lake_version,
        "catalog_version": catalog["catalog_version"],
        "day": day.isoformat(), "timezone": tz, "is_partial": computed_at < end,
        "computed_at": _iso(computed_at.timestamp()), "data": "giả lập (simulator), không phải dữ liệu đo thật",
        "window": {"days": [d.isoformat() for d in days], "zone_hours_by_day": {
            r["day"].isoformat(): r["count"] for r in window_hours}, "data_cutoff": _iso(cutoff)},
        "missing_in_day": {"zone_hours": missing["zone_hours"], "complete_zone_hours": missing["complete"],
                           "zone_hours_with_sensor_missing": {s: missing[s] for s in sensor_types(catalog)}},
        "config": asdict(cfg),
        "zscore": {**counts, "spikes_in_silver": len(counts["spikes_in_silver"]),
                   "flags": {m: sum(1 for f in flags if f["method"] == m) for m in POINT_METHODS},
                   "sigma_floor": {p["sensor_type"]: p["floor"] for p in sensor_params(catalog, cfg.sigma_floor_frac)}},
        "kmeans": kmeans_info,
        "ground_truth": {
            "labels_touching_day": len(labels_day), "labels_in_scope": len(labels_eval),
            "by_fault": {f: sum(1 for l in labels_day if l["fault"] == f)
                         for f in sorted({l["fault"] for l in labels_day})},
            "in_range_spikes": len(in_range_spikes), "in_range_spikes_in_silver_scope": len(spike_present),
            "episodes_end_inferred": [l["fault_id"] for l in labels_day if l["end_inferred"]],
            "episodes_open": [l["fault_id"] for l in labels_day if l["kind"] == "episode" and l["end"] is None]},
        "scope": {"labeled_runs": {b: [_iso(boots[b][0]), _iso(boots[b][1])] for b in sorted(labeled) if b in boots},
                  "runs_in_window": len(boots), "point_flags_in_scope": len(in_scope),
                  "point_flags_out_of_scope": len(outside),
                  "restart_windows": [[_iso(a), _iso(b)] for a, b in restarts if start.timestamp() <= b
                                      and a < end.timestamp()]},
        "tolerance": tolerance,
        "evaluation": {
            "points": points,
            "kmeans": {k: v for k, v in (hour_eval or {}).items() if k != "hours"} if hour_eval else None,
            "realtime": ({k: v for k, v in realtime_eval.items() if k not in ("unmatched", "missed")}
                         | {"unmatched": realtime_eval["unmatched"][:50], "missed": realtime_eval["missed"][:50]})
            if realtime_eval else None,
            "realtime_status": realtime_note},
        "written": written, "timings_s": timings, "duration_s": round(time.monotonic() - started, 1),
        "versions": {"spark": spark.version, "python": platform.python_version(), "code_sha256": code_sha256()},
    }
    lake.write_text(spark, lake.b2_report_path(uri, day.isoformat()),
                    json.dumps(report, ensure_ascii=False, indent=1, default=str))
    return report


def summarize(spark, uri: str, days: Sequence[date]) -> Dict[str, object]:
    from pyspark.sql import functions as F

    from common import lake

    path = lake.gold_path(uri, "anomaly_evaluation")
    rows = ([r.asDict() for r in spark.read.parquet(path).filter(F.col("day").isin(list(days))).collect()]
            if lake.exists(spark, path) else [])
    return {"lake_root": uri, "days": [d.isoformat() for d in days],
            "days_evaluated": sorted({r["day"].isoformat() for r in rows}), "rows": summarize_rows(rows),
            "data": "giả lập (simulator), không phải dữ liệu đo thật"}


def build_spark(app: str = "greenhouse-b2-correlation-anomaly"):
    from pyspark.sql import SparkSession

    spark = (SparkSession.builder.appName(app)
             .config("spark.sql.session.timeZone", "UTC")
             .config("spark.sql.shuffle.partitions", os.environ.get("SPARK_SHUFFLE_PARTITIONS", "4"))
             .config("spark.hadoop.dfs.replication", os.environ.get("LAKE_REPLICATION", "1"))
             .config("spark.sql.parquet.compression.codec", "snappy")
             .config("spark.cassandra.connection.host", os.environ.get("CASSANDRA_HOST", "cassandra"))
             .config("spark.cassandra.connection.port", os.environ.get("CASSANDRA_PORT", "9042"))
             .getOrCreate())
    spark.sparkContext.setLogLevel("WARN")
    return spark


def run_backfill(run_id: str) -> int:
    """Mỗi ngày của lượt một spark-submit (JVM thoát sau mỗi ngày, RAM không cộng dồn), rồi một lần ghi báo cáo gộp.
    Không tạo Spark trong tiến trình này."""
    import re
    import subprocess

    from batch.scheduler import submit_command

    listing = subprocess.run(submit_command("correlation_anomaly.py", ["--backfill", run_id, "--list-days"]),
                             stdout=subprocess.PIPE, text=True)
    if listing.returncode != 0:
        return listing.returncode
    # Chỉ đọc dòng có tiền tố: log của py4j cũng ra stdout và bắt đầu bằng ngày hiện tại.
    days = [m.group(1) for m in re.finditer(rf"^{DAY_LINE} (\d{{4}}-\d{{2}}-\d{{2}})$", listing.stdout, re.M)]
    if not days:
        log.error("B2 backfill %s: không lấy được ngày nào của lượt", run_id)
        return 2
    log.info("B2 backfill %s: %d ngày %s → %s, mỗi ngày một spark-submit", run_id, len(days), days[0], days[-1])
    for day in days:
        started = time.monotonic()
        code = subprocess.call(submit_command("correlation_anomaly.py", ["--backfill", run_id, "--date", day]))
        if code != 0:
            log.error("B2 backfill %s ngày %s lỗi (mã %d), dừng", run_id, day, code)
            return code
        log.info("B2 backfill %s ngày %s xong sau %.0f s", run_id, day, time.monotonic() - started)
    dates = [arg for day in days for arg in ("--date", day)]
    return subprocess.call(submit_command("correlation_anomaly.py", ["--backfill", run_id, "--summary-only", *dates]))


def _fmt(value) -> str:
    return "-" if value is None else f"{value:.2f}"


def main(argv: Optional[Iterable[str]] = None) -> int:
    from common import lake
    from common.catalog import load_catalog

    parser = argparse.ArgumentParser(description="B2 feature/tương quan/bất thường + đánh giá theo ground truth")
    parser.add_argument("--date", action="append", default=[],
                        help="ngày địa phương YYYY-MM-DD, today hoặc yesterday; lặp lại được. Mặc định: yesterday")
    parser.add_argument("--no-realtime", action="store_true", help="không đọc cảnh báo Q4 từ Cassandra")
    parser.add_argument("--backfill", metavar="RUN_ID", help="chạy trên lake của một lượt backfill (ADR-0011)")
    parser.add_argument("--summary", action="store_true", help="ghi báo cáo gộp các ngày đã chạy")
    parser.add_argument("--summary-only", action="store_true", help="chỉ ghi báo cáo gộp cho các ngày --date")
    parser.add_argument("--list-days", action="store_true", help="--backfill: in các ngày của lượt rồi thoát")
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.backfill and not (args.date or args.summary_only or args.list_days):
        return run_backfill(args.backfill)

    catalog = load_catalog()
    contract = lake.load_contract()
    cfg = B2Config.from_env()
    tz = catalog["topology"]["timezone"]
    today = datetime.now(ZoneInfo(tz)).date()
    days = sorted({parse_day(v, today) for v in args.date or ["yesterday"]})
    keyspace = os.environ.get("CASSANDRA_KEYSPACE", "iot")
    uri, realtime = lake.lake_uri(), not args.no_realtime
    spark = build_spark()
    try:
        if args.backfill:
            uri, realtime = lake.backfill_root(uri, args.backfill), False
            run = json.loads(lake.read_text(spark, f"{uri}/_manifest.json") or "null")
            if not run or not run.get("ok"):
                log.error("Lượt backfill %s chưa nạp hoặc nạp không đạt kiểm tra (%s/_manifest.json)", args.backfill,
                          uri)
                return 2
            if args.list_days:
                first = date.fromisoformat(run["generator"]["start_day_local"])
                for i in range(int(run["generator"]["days"])):
                    print(f"{DAY_LINE} {(first + timedelta(days=i)).isoformat()}")
                return 0
        for day in ([] if args.summary_only else days):
            r = run_day(spark, catalog, uri, day, cfg, realtime, keyspace, contract["version"])
            if r.get("status") == "empty":
                log.info("B2 %s: không có silver trong cửa sổ %s", day, r["window"])
                continue
            pts = r["evaluation"]["points"]
            km = r["evaluation"]["kmeans"] or {}
            rt = r["evaluation"]["realtime"]
            log.info("B2 %s (%s): %d bản đã chấm; zscore_local %d cờ, spike P=%s R=%s; zscore_level %d cờ, spike P=%s "
                     "R=%s; kmeans k=%s, %s cờ, P=%s R=%s; realtime %s; %.1f s", day,
                     "tạm" if r["is_partial"] else "chốt", r["zscore"]["readings"],
                     r["zscore"]["flags"]["zscore_local"], _fmt(pts["zscore_local"]["spike"]["precision"]),
                     _fmt(pts["zscore_local"]["spike"]["recall"]), r["zscore"]["flags"]["zscore_level"],
                     _fmt(pts["zscore_level"]["spike"]["precision"]), _fmt(pts["zscore_level"]["spike"]["recall"]),
                     r["kmeans"].get("k"), r["kmeans"].get("flagged_in_day"), _fmt(km.get("precision")),
                     _fmt(km.get("recall")), r["evaluation"]["realtime_status"] if rt is None else
                     ", ".join(f"{rule} {s['matched']}/{s['flags']} cờ khớp, {s['detected']}/{s['positives']} nhãn"
                               for rule, s in rt["per_rule"].items() if s["flags"] or s["positives"])
                     or "không có cảnh báo luật lỗi hay nhãn trong phạm vi", r["duration_s"])
        if args.summary or args.summary_only:
            summary = summarize(spark, uri, days)
            path = f"{uri}/gold/_reports/b2/summary_{days[0].isoformat()}_{days[-1].isoformat()}.json"
            lake.write_text(spark, path, json.dumps(summary, ensure_ascii=False, indent=1, default=str))
            for s in summary["rows"]:
                log.info("tổng %s/%s (%d ngày): nhãn %s, phát hiện %s, cờ %s, khớp %s, P=%s R=%s F1=%s FPR=%s",
                         s["method"], s["target"], s["days"], s["positives"], s["detected"], s["flags"],
                         s["flags_matched"], _fmt(s["precision"]), _fmt(s["recall"]), _fmt(s["f1"]), _fmt(s["fpr"]))
            log.info("báo cáo gộp → %s", path)
    finally:
        spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
