"""B3 — dự báo độ ẩm đất 30 phút tới cho từng zone (A06-05, A06-06, ADR-0012).

    spark-submit --master 'local[2]' batch/train_soil_moisture.py --backfill RUN_ID
    spark-submit --master 'local[2]' batch/train_soil_moisture.py [--to YYYY-MM-DD|yesterday] [--days N]
        [--result-file F]

Chạy tay (`make b3`) hoặc hằng tuần trong scheduler (ADR-0013). Dữ liệu là silver (B0); với simulator mọi số liệu là
giả lập. Ít hơn `B3_MIN_DAYS_WITH_DATA` ngày có dữ liệu thì chỉ ghi `features_5m`, không học (`insufficient_data`,
mã thoát 3). `--result-file`: JSON `status`, version, số ngày, RMSE test, cho scheduler.

1. **gold/features_5m** (ghi đè theo `day` địa phương): mỗi (nhà kính, zone, bin 5 phút UTC) một dòng, mỗi cảm biến
   của catalog có `mean` (làm tròn 6 chữ số) và `n`; `water_flow_on_n` đếm bản lưu lượng ≥ ngưỡng có nước của catalog
   (`pump_on_no_flow_below`). Mực nước bồn join vào mọi zone của nhà kính. Lưới gồm mọi zone của topology trong các bin
   nhà kính có dữ liệu; thiếu thì n = 0, mean = null.
2. **Mẫu**: dự báo phát ra lúc t = cuối bin hiện tại [b, b + 5 phút). Nhãn là trung bình độ ẩm đất của bin kết thúc
   lúc t + 30 phút, tức bin bắt đầu đúng b + 30 phút. Mọi giá trị theo thời gian lấy bằng khung `rangeBetween` trên giây
   của bin, không dùng `lead(6)`/`lag(k)`: thiếu bin thì nhãn hay lag là null, không trượt sang bin khác. Feature chỉ
   dùng các bin bắt đầu ≤ b (`FEATURE_COLUMNS`). `pump_window` (bơm chạy trong 30 phút trước hoặc 30 phút tới) dùng dữ
   liệu tương lai nên chỉ để chia nhóm khi đánh giá, không phải feature.
3. **Chia tập theo ngày**: `B3_TEST_FRACTION` số ngày cuối là test, `B3_VALIDATION_FRACTION` số ngày trước đó là
   validation, còn lại là train; không xáo trộn ngẫu nhiên. Purge: một dòng chỉ giữ khi mọi dữ liệu nó dùng, từ
   b − `B3_LOOKBACK_S` (khoảng dài nhất của feature) tới hết bin nhãn, nằm trong khoảng thời gian của tập của nó.
4. **Mô hình**: persistence (giữ nguyên giá trị hiện tại), LinearRegression, RandomForest, GBT. Mỗi mô hình học là một
   Pipeline (Imputer trung vị → VectorAssembler → [StandardScaler] → model → SQLTransformer): model học mức thay đổi
   Δ = nhãn − độ ẩm hiện tại, bước cuối cộng lại thành giá trị dự báo. Học thẳng mức độ ẩm (30–64 %) thì cây hồi quy
   sai hơn persistence ở 98 % thời gian không tưới (ADR-0012). Chọn tham số theo RMSE trên validation (model fit trên
   train), rồi fit lại trên train + validation với tham số đã chọn và chấm một lần trên test. Imputer và scaler nằm
   trong Pipeline nên chỉ học từ tập được fit.
5. **Lưu** `models/soil_moisture/{version}`: Pipeline của từng mô hình, `predictions/` (mọi dòng test, dự báo của bốn mô
   hình) và `report.json` (dataset hash, seed, ngày và số dòng từng tập, feature, lưới tham số và RMSE validation,
   RMSE/MAE/R² trên test tổng, theo zone và theo `pump_window`, feature importance, phiên bản). `version` =
   ngày cuối + hash của (dataset, cấu hình, lưới, code): chạy lại với cùng dữ liệu ghi đè đúng thư mục đó.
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
from typing import Callable, Dict, Hashable, Iterable, List, Mapping, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

if __package__ in (None, ""):  # chạy bằng spark-submit đường dẫn file
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from batch.daily_stats import day_window, parse_day  # noqa: E402

log = logging.getLogger("train_soil_moisture")

MODEL_NAME = "soil_moisture"
EXIT_INSUFFICIENT_DATA = 3   # chưa đủ ngày có dữ liệu: không học, không phải lỗi (scheduler ghi insufficient_data)
BIN_S = 300                # bin 5 phút
HORIZON_S = 1800           # nhãn: bin bắt đầu b + 30 phút
PUMP_WINDOW_S = 1800       # pump_fraction_30m: 6 bin [t − 30 phút, t)
LAGS_S = (300, 900, 1800)
# Bộ gom thống kê nút của RF/GBT mỗi task (mặc định Spark 256 MB): hai task song song với RF 100 cây sâu 12 làm tràn heap
# 1 GB của driver. Giới hạn nhỏ hơn chỉ chia việc tìm split thành nhiều lượt quét, không đổi cây.
TREE_MAX_MEMORY_MB = 64
# Cột gold/features_5m, đúng thứ tự trong packages/contracts/lake.json; `day` (partition) ở cuối.
FEATURES_5M_KEY_COLUMNS = ("greenhouse_id", "zone_id", "bin_start")
FEATURES_5M_STATS = ("mean", "n")
FEATURES_5M_TAIL_COLUMNS = ("water_flow_on_n", "computed_at", "day")
CONTEXT_SENSORS = ("temperature", "humidity", "light", "co2", "soil_temperature", "soil_ec")
FEATURE_COLUMNS = ("soil_moisture", "soil_moisture_lag_5m", "soil_moisture_lag_15m", "soil_moisture_lag_30m",
                   "soil_moisture_delta_30m", "temperature", "humidity", "light", "co2", "soil_temperature", "soil_ec",
                   "hour_sin", "hour_cos", "pump_fraction_5m", "pump_fraction_30m", "minutes_since_irrigation")
MODELS = ("persistence", "linear_regression", "random_forest", "gbt")
TRAINED_MODELS = ("linear_regression", "random_forest", "gbt")
SPLITS = ("train", "validation", "test")
PREDICTION_COLUMNS = ("greenhouse_id", "zone_id", "bin_start", "target_bin_start", "actual", "persistence",
                      "linear_regression", "random_forest", "gbt", "pump_window", "day")
# Lưới tham số chọn trên validation (cố định, ghi vào báo cáo và vào hash của version).
GRIDS: Dict[str, Tuple[Dict[str, object], ...]] = {
    "linear_regression": tuple({"regParam": r} for r in (0.0, 0.01, 0.1)),
    "random_forest": tuple({"numTrees": n, "maxDepth": d} for n in (50, 100) for d in (8, 12)),
    "gbt": tuple({"maxIter": n, "maxDepth": d} for n in (50, 100) for d in (4, 6)),
}


@dataclass(frozen=True)
class B3Config:
    window_days: int = 14              # số ngày khi chạy trên lake realtime (backfill: mọi ngày của lượt)
    test_fraction: float = 0.2
    validation_fraction: float = 0.15
    lookback_s: int = 10800            # trần của minutes_since_irrigation, cũng là khoảng purge phía trước
    irrigating_fraction: float = 0.5   # bin đang tưới: tỷ lệ bản lưu lượng có nước ≥ mức này
    seed: int = 42
    min_days_with_data: int = 14       # nghiệm thu: ít nhất 14 ngày dữ liệu (lượt 14 ngày cho 9 ngày train)

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "B3Config":
        d = cls()
        cfg = cls(window_days=int(env.get("B3_WINDOW_DAYS", d.window_days)),
                  test_fraction=float(env.get("B3_TEST_FRACTION", d.test_fraction)),
                  validation_fraction=float(env.get("B3_VALIDATION_FRACTION", d.validation_fraction)),
                  lookback_s=int(env.get("B3_LOOKBACK_S", d.lookback_s)),
                  irrigating_fraction=float(env.get("B3_IRRIGATING_FRACTION", d.irrigating_fraction)),
                  seed=int(env.get("B3_SEED", d.seed)),
                  min_days_with_data=int(env.get("B3_MIN_DAYS_WITH_DATA", d.min_days_with_data)))
        cfg.validate()
        return cfg

    def validate(self) -> None:
        if (self.window_days < 3 or not 0 < self.test_fraction < 1 or not 0 < self.validation_fraction < 1
                or self.test_fraction + self.validation_fraction >= 1 or self.lookback_s % BIN_S
                or self.lookback_s < max(LAGS_S) + BIN_S or not 0 < self.irrigating_fraction <= 1
                or self.min_days_with_data < 3):
            raise ValueError(f"cấu hình B3 không hợp lệ: {self}")


# --- Phần thuần Python (test không cần Spark) ------------------------------------------------------

def features_5m_columns(catalog: dict) -> List[str]:
    return (list(FEATURES_5M_KEY_COLUMNS)
            + [f"{s['sensor_type']}_{stat}" for s in catalog["sensors"] for stat in FEATURES_5M_STATS]
            + list(FEATURES_5M_TAIL_COLUMNS))


def flow_threshold(catalog: dict) -> float:
    """Lưu lượng coi là có nước chảy (L/min): ngưỡng `pump_on_no_flow_below` của luật water_flow trong catalog."""
    sensor = next(s for s in catalog["sensors"] if s["sensor_type"] == "water_flow")
    return float(sensor["status_rule"]["pump_on_no_flow_below"])


def split_days(days: Iterable[date], test_fraction: float, validation_fraction: float) -> Dict[str, List[date]]:
    """Ngày sớm nhất cho train, rồi validation, cuối cùng là test (làm tròn, mỗi tập ít nhất 1 ngày)."""
    days = sorted(set(days))
    n_test = max(1, int(len(days) * test_fraction + 0.5))
    n_validation = max(1, int(len(days) * validation_fraction + 0.5))
    n_train = len(days) - n_test - n_validation
    if n_train < 1:
        raise ValueError(f"{len(days)} ngày không đủ chia train/validation/test")
    return {"train": days[:n_train], "validation": days[n_train:n_train + n_validation],
            "test": days[n_train + n_validation:]}


def split_bounds(splits: Mapping[str, Sequence[date]], tz: str) -> Dict[str, Tuple[datetime, datetime]]:
    """[00:00 ngày đầu, 00:00 sau ngày cuối) giờ địa phương của mỗi tập, đổi ra UTC."""
    return {name: (day_window(days[0], tz)[0], day_window(days[-1], tz)[1]) for name, days in splits.items()}


def regression_metrics(n: int, sum_y: float, sum_y2: float, sse: float, sae: float) -> Dict[str, Optional[float]]:
    """RMSE/MAE/R² từ tổng; R² null khi nhãn không đổi (mẫu số 0)."""
    if not n:
        return {"rows": 0, "rmse": None, "mae": None, "r2": None}
    sst = sum_y2 - sum_y * sum_y / n
    return {"rows": n, "rmse": math.sqrt(sse / n), "mae": sae / n, "r2": 1 - sse / sst if sst > 1e-12 else None}


def summarize_errors(groups: Iterable[Mapping], key: Callable[[Mapping], Hashable]) -> Dict[Hashable, Dict]:
    """Tổng sai số theo nhóm nhỏ (nhà kính, zone, pump_window) → metrics của từng mô hình theo `key`, kèm mức cải
    thiện RMSE so với persistence (1 − RMSE mô hình / RMSE persistence)."""
    acc: Dict[Hashable, Dict[str, float]] = {}
    for g in groups:
        a = acc.setdefault(key(g), {"n": 0, "sum_y": 0.0, "sum_y2": 0.0,
                                    **{f"{kind}_{m}": 0.0 for m in MODELS for kind in ("sse", "sae")}})
        for field in a:
            a[field] += g[field]
    out = {}
    for k, a in acc.items():
        metrics = {m: regression_metrics(int(a["n"]), a["sum_y"], a["sum_y2"], a[f"sse_{m}"], a[f"sae_{m}"])
                   for m in MODELS}
        base = metrics["persistence"]["rmse"]
        for m in MODELS:
            rmse = metrics[m]["rmse"]
            metrics[m]["rmse_gain_vs_persistence"] = (1 - rmse / base) if base and rmse is not None else None
        out[k] = metrics
    return out


def model_version(last_day: date, dataset_hash: str, cfg: B3Config, grids: Mapping, code: Mapping) -> str:
    key = json.dumps({"dataset": dataset_hash, "config": asdict(cfg), "grids": grids, "code": code}, sort_keys=True)
    return f"{last_day:%Y%m%d}-{hashlib.sha256(key.encode()).hexdigest()[:10]}"


def code_sha256() -> Dict[str, str]:
    here = pathlib.Path(__file__).resolve()
    return {here.name: hashlib.sha256(here.read_bytes()).hexdigest()[:16]}


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _round(value: Optional[float], digits: int = 4) -> Optional[float]:
    return None if value is None else round(value, digits)


# --- Spark -------------------------------------------------------------------------------------------

def bin_stats(rows, catalog: dict):
    """Silver → mỗi (nhà kính, zone, cảm biến, bin 5 phút) một dòng: mean, n, on_n (bản ≥ ngưỡng lưu lượng)."""
    from pyspark.sql import functions as F

    threshold = flow_threshold(catalog)
    return (rows.withColumn("bin_start", F.expr(f"timestamp_seconds(unix_seconds(event_time) div {BIN_S} * {BIN_S})"))
            .groupBy("greenhouse_id", "zone_id", "sensor_type", "bin_start")
            .agg(F.avg("value").alias("mean"), F.count(F.lit(1)).alias("n"),
                 F.sum(F.when(F.col("value") >= threshold, 1).otherwise(0)).alias("on_n")))


def features_5m(stats, catalog: dict, computed_at: datetime):
    """`bin_stats` → gold/features_5m (cột theo `features_5m_columns`)."""
    from pyspark.sql import functions as F

    topology = catalog["topology"]
    tz, scope_key = topology["timezone"], topology["greenhouse_scope_key"]
    zone_sensors = [s["sensor_type"] for s in catalog["sensors"] if s["scope"] == "zone"]
    gh_sensors = [s["sensor_type"] for s in catalog["sensors"] if s["scope"] == "greenhouse"]
    zones = [f"z{z}" for z in range(1, int(topology["zones_per_greenhouse"]) + 1)]
    firsts = [F.first("mean").alias("mean"), F.first("n").alias("n")]
    zone_wide = (stats.filter(F.col("zone_id") != scope_key).groupBy("greenhouse_id", "zone_id", "bin_start")
                 .pivot("sensor_type", zone_sensors).agg(*firsts, F.first("on_n").alias("on_n")))
    gh_wide = (stats.filter(F.col("zone_id") == scope_key).groupBy("greenhouse_id", "bin_start")
               .pivot("sensor_type", gh_sensors).agg(*firsts))
    grid = (stats.select("greenhouse_id", "bin_start").distinct()
            .crossJoin(stats.sparkSession.range(1).select(F.explode(F.array(*[F.lit(z) for z in zones]))
                                                          .alias("zone_id"))))
    wide = (grid.join(zone_wide, ["greenhouse_id", "zone_id", "bin_start"], "left")
            .join(gh_wide, ["greenhouse_id", "bin_start"], "left"))
    per_sensor = []
    for s in catalog["sensors"]:
        name = s["sensor_type"]
        per_sensor += [F.round(F.col(f"{name}_mean").cast("double"), 6).alias(f"{name}_mean"),
                       F.coalesce(F.col(f"{name}_n"), F.lit(0)).cast("long").alias(f"{name}_n")]
    return wide.select("greenhouse_id", "zone_id", "bin_start", *per_sensor,
                       F.coalesce(F.col("water_flow_on_n"), F.lit(0)).cast("long").alias("water_flow_on_n"),
                       F.lit(computed_at).cast("timestamp").alias("computed_at"),
                       F.to_date(F.from_utc_timestamp("bin_start", tz)).alias("day")).select(
        *features_5m_columns(catalog))


def build_examples(features, cfg: B3Config, splits: Mapping[str, Sequence[date]],
                   bounds: Mapping[str, Tuple[datetime, datetime]], tz: str):
    """gold/features_5m → mỗi bin một mẫu: khóa, `split`, `status` (ok | purged | no_current | no_label),
    nhãn, `label_delta` (nhãn − độ ẩm hiện tại, mục tiêu khi học), FEATURE_COLUMNS, `pump_window` (chỉ để đánh giá)."""
    from pyspark.sql import Window
    from pyspark.sql import functions as F

    w = Window.partitionBy("greenhouse_id", "zone_id").orderBy("b")

    def at(column: str, offset: int):
        """Giá trị của bin bắt đầu đúng `offset` giây so với bin này; không có bin đó thì null."""
        return F.max(column).over(w.rangeBetween(offset, offset))

    x = (features.withColumn("b", F.col("bin_start").cast("long"))
         .withColumn("pump_fraction_5m", F.when(F.col("water_flow_n") > 0,
                                                F.col("water_flow_on_n") / F.col("water_flow_n"))))
    irrigating = F.col("pump_fraction_5m") >= cfg.irrigating_fraction
    past_pump = w.rangeBetween(-(PUMP_WINDOW_S - BIN_S), 0)
    pump_on, pump_n = F.sum("water_flow_on_n").over(past_pump), F.sum("water_flow_n").over(past_pump)
    local = F.from_utc_timestamp(F.timestamp_seconds(F.col("b") + BIN_S), tz)   # lúc dự báo t, giờ địa phương
    hour = F.hour(local) + F.minute(local) / 60.0
    x = x.select(
        "greenhouse_id", "zone_id", "bin_start", "day", "b",
        F.col("soil_moisture_mean").alias("soil_moisture"),
        *[at("soil_moisture_mean", -lag).alias(f"soil_moisture_lag_{lag // 60}m") for lag in LAGS_S],
        *[F.col(f"{s}_mean").alias(s) for s in CONTEXT_SENSORS],
        F.sin(2 * math.pi * hour / 24).alias("hour_sin"), F.cos(2 * math.pi * hour / 24).alias("hour_cos"),
        "pump_fraction_5m", F.when(pump_n > 0, pump_on / pump_n).alias("pump_fraction_30m"),
        F.max(F.when(irrigating, F.col("b"))).over(w.rangeBetween(-(cfg.lookback_s - BIN_S), 0))
        .alias("last_irrigation"),
        at("soil_moisture_mean", HORIZON_S).alias("label"),
        (F.max(F.when(irrigating, 1).otherwise(0)).over(w.rangeBetween(-(PUMP_WINDOW_S - BIN_S), HORIZON_S)) == 1)
        .alias("pump_window"))
    split = F.lit(None).cast("string")
    for name in reversed(SPLITS):
        split = F.when(F.col("day").isin(list(splits[name])), F.lit(name)).otherwise(split)
    inside = F.lit(False)
    for name, (lo, hi) in bounds.items():
        inside = inside | ((F.col("split") == name) & (F.col("b") - cfg.lookback_s >= int(lo.timestamp()))
                           & (F.col("b") + HORIZON_S + BIN_S <= int(hi.timestamp())))
    x = (x.withColumn("soil_moisture_delta_30m", F.col("soil_moisture") - F.col("soil_moisture_lag_30m"))
         .withColumn("minutes_since_irrigation",
                     F.coalesce((F.col("b") - F.col("last_irrigation")) / 60.0, F.lit(cfg.lookback_s / 60.0)))
         .withColumn("target_bin_start", F.timestamp_seconds(F.col("b") + HORIZON_S))
         .withColumn("split", split))
    status = (F.when(~inside, "purged").when(F.col("soil_moisture").isNull(), "no_current")
              .when(F.col("label").isNull(), "no_label").otherwise("ok"))
    return x.select("greenhouse_id", "zone_id", "bin_start", "target_bin_start", "day", "split",
                    status.alias("status"), F.col("label").cast("double").alias("label"),
                    (F.col("label") - F.col("soil_moisture")).cast("double").alias("label_delta"),
                    *[F.col(c).cast("double").alias(c) for c in FEATURE_COLUMNS], "pump_window")


def dataset_hash(rows) -> Tuple[int, str]:
    """Hash không phụ thuộc thứ tự dòng của các mẫu dùng để học/chấm: số dòng, XOR và tổng của xxhash64 từng dòng
    (khóa, tập, nhãn, feature làm tròn 6 chữ số)."""
    from pyspark.sql import functions as F

    cols = ([F.col("greenhouse_id"), F.col("zone_id"), F.col("bin_start").cast("long"), F.col("split")]
            + [F.round(c, 6) for c in ("label",) + FEATURE_COLUMNS])
    r = (rows.select(F.xxhash64(*cols).alias("h"))
         .agg(F.count(F.lit(1)).alias("n"), F.expr("bit_xor(h)").alias("x"),
              F.sum(F.col("h").cast("decimal(38,0)")).alias("s")).first())
    return int(r["n"]), hashlib.sha256(f"{r['n']}|{r['x']}|{r['s']}".encode()).hexdigest()


def make_pipeline(name: str, params: Mapping[str, object], features: Sequence[str], seed: int):
    """Imputer (trung vị) → VectorAssembler → [StandardScaler] → model học `label_delta` → SQLTransformer cộng lại
    độ ẩm hiện tại thành cột `name` (giá trị dự báo). Cột trung gian mang tiền tố tên mô hình để áp lần lượt nhiều
    Pipeline lên cùng một DataFrame."""
    from pyspark.ml import Pipeline
    from pyspark.ml.feature import Imputer, SQLTransformer, StandardScaler, VectorAssembler
    from pyspark.ml.regression import GBTRegressor, LinearRegression, RandomForestRegressor

    imputed = [f"{name}__{c}" for c in features]
    stages = [Imputer(inputCols=list(features), outputCols=imputed, strategy="median"),
              VectorAssembler(inputCols=imputed, outputCol=f"{name}__vector")]
    common = {"labelCol": "label_delta", "predictionCol": f"{name}__delta"}
    if name == "linear_regression":
        stages += [StandardScaler(inputCol=f"{name}__vector", outputCol=f"{name}__scaled", withMean=True,
                                  withStd=True),
                   LinearRegression(featuresCol=f"{name}__scaled", elasticNetParam=0.0, **common, **params)]
    elif name == "random_forest":
        stages.append(RandomForestRegressor(featuresCol=f"{name}__vector", seed=seed,
                                            maxMemoryInMB=TREE_MAX_MEMORY_MB, **common, **params))
    elif name == "gbt":
        stages.append(GBTRegressor(featuresCol=f"{name}__vector", seed=seed, stepSize=0.1,
                                   maxMemoryInMB=TREE_MAX_MEMORY_MB, **common, **params))
    else:
        raise ValueError(name)
    stages.append(SQLTransformer(statement=f"SELECT *, soil_moisture + {name}__delta AS {name} FROM __THIS__"))
    return Pipeline(stages=stages)


def error_groups(predictions) -> List[Dict]:
    """Tổng sai số của mỗi mô hình theo (nhà kính, zone, pump_window)."""
    from pyspark.sql import functions as F

    aggs = [F.count(F.lit(1)).alias("n"), F.sum("actual").alias("sum_y"), F.sum(F.col("actual") ** 2).alias("sum_y2")]
    for m in MODELS:
        err = F.col(m) - F.col("actual")
        aggs += [F.sum(err * err).alias(f"sse_{m}"), F.sum(F.abs(err)).alias(f"sae_{m}")]
    return [r.asDict() for r in predictions.groupBy("greenhouse_id", "zone_id", "pump_window").agg(*aggs).collect()]


def write_features(spark, features, path: str, days: Sequence[date]) -> List[date]:
    """Ghi đè partition `day` của các ngày; ngày không còn dữ liệu thì xóa partition cũ. Trả các ngày có dữ liệu."""
    from pyspark.sql import functions as F

    from common import lake

    features = features.filter(F.col("day").isin(list(days))).persist()
    try:
        present = sorted(r["day"] for r in features.select("day").distinct().collect())
        # Không có bin nào (lake mới): ghi DataFrame rỗng chỉ tạo `_SUCCESS`, đọc lại sẽ lỗi UNABLE_TO_INFER_SCHEMA.
        if present:
            features.repartition("day").write.mode("overwrite").option("partitionOverwriteMode", "dynamic") \
                .partitionBy("day").parquet(path)
    finally:
        features.unpersist()
    for day in set(days) - set(present):
        lake.delete(spark, f"{path}/day={day.isoformat()}", recursive=True)
    return present


def train(spark, catalog: dict, uri: str, days: Sequence[date], cfg: B3Config, lake_version: str,
          run: Optional[Mapping] = None, grids: Mapping[str, Sequence[Mapping]] = GRIDS,
          computed_at: Optional[datetime] = None) -> Dict[str, object]:
    from pyspark.ml.evaluation import RegressionEvaluator
    from pyspark.sql import functions as F

    from batch.correlation_anomaly import read_silver
    from common import lake

    started = time.monotonic()
    computed_at = computed_at or datetime.now(timezone.utc)
    tz = catalog["topology"]["timezone"]
    days = sorted(set(days))
    splits = split_days(days, cfg.test_fraction, cfg.validation_fraction)
    bounds = split_bounds(splits, tz)
    timings: Dict[str, float] = {}

    def lap(name: str, since: float) -> float:
        now = time.monotonic()
        timings[name] = round(now - since, 1)
        return now

    # 1. gold/features_5m.
    t = time.monotonic()
    start, end = day_window(days[0], tz)[0], day_window(days[-1], tz)[1]
    if not lake.has_files(spark, lake.silver_path(uri)):
        # Lake mới chưa có silver (B1 chưa chạy ngày nào): chưa đủ dữ liệu, không phải lỗi.
        return {"status": "insufficient_data", "days": [d.isoformat() for d in days], "days_with_data": [],
                "required": cfg.min_days_with_data}
    stats = bin_stats(read_silver(spark, lake.silver_path(uri), start, end), catalog).persist()
    try:
        silver_by_sensor = {r["sensor_type"]: int(r["rows"]) for r in
                            stats.groupBy("sensor_type").agg(F.sum("n").alias("rows")).collect()}
        features_path = lake.gold_path(uri, "features_5m")
        days_with_data = write_features(spark, features_5m(stats, catalog, computed_at), features_path, days)
    finally:
        stats.unpersist()
    if len(days_with_data) < cfg.min_days_with_data:
        return {"status": "insufficient_data", "days": [d.isoformat() for d in days],
                "days_with_data": [d.isoformat() for d in days_with_data], "required": cfg.min_days_with_data}
    t = lap("features_5m", t)

    # 2. Mẫu, chia tập, purge.
    features = spark.read.parquet(features_path).filter(F.col("day").isin(days))
    examples = build_examples(features, cfg, splits, bounds, tz).persist()
    part: Dict[str, object] = {}
    try:
        counts = {(r["split"], r["status"]): int(r["count"])
                  for r in examples.groupBy("split", "status").count().collect()}
        ok = examples.filter(F.col("status") == "ok")
        rows_used, data_hash = dataset_hash(ok)
        part = {name: ok.filter(F.col("split") == name).persist() for name in SPLITS}
        sizes = {name: part[name].count() for name in SPLITS}
        if min(sizes.values()) == 0:
            raise ValueError(f"tập rỗng sau purge: {sizes}")
        present = part["train"].agg(*[F.count(c).alias(c) for c in FEATURE_COLUMNS]).first().asDict()
        used = [c for c in FEATURE_COLUMNS if present[c] > 0]
        missing_train = {c: round(1 - present[c] / sizes["train"], 6) for c in FEATURE_COLUMNS}
        t = lap("examples", t)

        # 3. Chọn tham số trên validation (fit trên train).
        tuning: Dict[str, List[Dict]] = {}
        selected: Dict[str, Mapping] = {}
        persistence_val = RegressionEvaluator(labelCol="label", predictionCol="soil_moisture",
                                              metricName="rmse").evaluate(part["validation"])
        log.info("B3 persistence: RMSE validation %.4f", persistence_val)
        for name in TRAINED_MODELS:
            evaluator = RegressionEvaluator(labelCol="label", predictionCol=name, metricName="rmse")
            tuning[name] = []
            for params in grids[name]:
                fitted = make_pipeline(name, params, used, cfg.seed).fit(part["train"])
                rmse = evaluator.evaluate(fitted.transform(part["validation"]))
                tuning[name].append({"params": dict(params), "validation_rmse": round(rmse, 6)})
                log.info("B3 chọn tham số %s %s: RMSE validation %.4f", name, dict(params), rmse)
            selected[name] = min(tuning[name], key=lambda r: r["validation_rmse"])["params"]
        t = lap("tuning", t)

        # 4. Fit lại trên train + validation, chấm trên test.
        version = model_version(days[-1], data_hash, cfg, {k: list(v) for k, v in grids.items()}, code_sha256())
        model_dir = lake.model_path(uri, MODEL_NAME, version)
        fit_rows = part["train"].unionByName(part["validation"])
        final = {}
        predictions = part["test"]
        for name in TRAINED_MODELS:
            final[name] = make_pipeline(name, selected[name], used, cfg.seed).fit(fit_rows)
            final[name].write().overwrite().save(f"{model_dir}/{name}")
            predictions = final[name].transform(predictions)
        predictions_path = f"{model_dir}/predictions"
        (predictions.select("greenhouse_id", "zone_id", "bin_start", "target_bin_start",
                            F.col("label").alias("actual"), F.col("soil_moisture").alias("persistence"),
                            *TRAINED_MODELS, "pump_window", "day")
         .select(*PREDICTION_COLUMNS).coalesce(1).write.mode("overwrite").parquet(predictions_path))
        t = lap("final_fit", t)
    finally:
        for frame in part.values():
            frame.unpersist()
        examples.unpersist()

    # 5. Đánh giá trên test (đọc lại dự báo đã ghi, không chạy lại các Pipeline).
    groups = error_groups(spark.read.parquet(predictions_path))
    overall = summarize_errors(groups, lambda g: "all")["all"]
    by_zone = summarize_errors(groups, lambda g: f"{g['greenhouse_id']}/{g['zone_id']}")
    by_regime = summarize_errors(groups, lambda g: "pump_window" if g["pump_window"] else "no_pump")
    importances = {name: dict(sorted(zip(used, (round(float(v), 6) for v in final[name].stages[-2]
                                                .featureImportances.toArray())), key=lambda kv: -kv[1]))
                   for name in ("gbt", "random_forest")}
    lr = final["linear_regression"].stages[-2]
    t = lap("evaluation", t)

    def table(metrics: Mapping[str, Mapping]) -> Dict[str, Dict]:
        return {m: {k: (_round(v, 6) if isinstance(v, float) else v) for k, v in metrics[m].items()} for m in MODELS}

    report = {
        "job": "B3 train_soil_moisture", "status": "ok", "model": MODEL_NAME, "model_version": version, "model_path": model_dir,
        "lake_root": uri, "lake_contract": lake_version, "catalog_version": catalog["catalog_version"],
        "computed_at": _iso(computed_at), "data": "giả lập (simulator), không phải dữ liệu đo thật",
        "source": {"run_id": run["generator"]["run_id"] if run else None, "days": [d.isoformat() for d in days],
                   "days_with_data": [d.isoformat() for d in days_with_data], "silver_rows": sum(
                       silver_by_sensor.values()), "silver_rows_by_sensor": dict(sorted(silver_by_sensor.items())),
                   "backfill": {k: run["generator"][k] for k in ("seed", "start_day_local", "days", "topology",
                                                                 "faults")} if run else None},
        "task": {"target": "soil_moisture", "bin_s": BIN_S, "horizon_s": HORIZON_S,
                 "prediction_time": "t = cuối bin hiện tại [b, b + 5 phút)",
                 "label": "trung bình soil_moisture của bin bắt đầu đúng b + 30 phút (kết thúc lúc t + 30 phút); "
                          "thiếu bin thì bỏ mẫu",
                 "baseline": "persistence: giá trị hiện tại (trung bình bin b)",
                 "model_target": "label_delta = nhãn − soil_moisture hiện tại; dự báo = soil_moisture + Δ dự báo "
                                 "(bước SQLTransformer cuối Pipeline)"},
        "features": {"all": list(FEATURE_COLUMNS), "used": used,
                     "dropped_all_missing_in_train": [c for c in FEATURE_COLUMNS if c not in used],
                     "missing_fraction_train": missing_train, "imputer": "median, fit trên tập được fit",
                     "flow_threshold_lpm": flow_threshold(catalog), "irrigating_fraction": cfg.irrigating_fraction,
                     "lookback_s": cfg.lookback_s},
        "split": {name: {"days": [d.isoformat() for d in splits[name]], "start": _iso(bounds[name][0]),
                         "end": _iso(bounds[name][1]), "rows_used": sizes[name],
                         "rows_by_status": dict(sorted((s, n) for (sp, s), n in counts.items() if sp == name))}
                  for name in SPLITS},
        "purge": {"rule": "giữ dòng khi [b − lookback_s, b + horizon_s + bin_s] nằm trong khoảng của tập",
                  "lookback_s": cfg.lookback_s, "horizon_s": HORIZON_S, "bin_s": BIN_S},
        "dataset": {"rows": rows_used, "sha256": data_hash},
        "config": asdict(cfg), "seed": cfg.seed,
        "tuning": {"metric": "rmse trên validation, model fit trên train", "persistence_validation_rmse": round(
            persistence_val, 6), "grids": tuning, "selected": selected,
            "final_fit": "train + validation với tham số đã chọn"},
        "test": {"overall": table(overall), "by_zone": {k: table(v) for k, v in sorted(by_zone.items())},
                 "by_pump_window": {k: table(v) for k, v in sorted(by_regime.items())},
                 "pump_window": "bin có tưới trong 30 phút trước hoặc 30 phút tới lúc dự báo (chỉ để chia nhóm)"},
        "feature_importance": importances,
        "linear_regression": {"target": "label_delta", "intercept": round(float(lr.intercept), 6),
                              "coefficients_standardized": dict(
            zip(used, (round(float(v), 6) for v in lr.coefficients.toArray())))},
        "timings_s": timings, "duration_s": round(time.monotonic() - started, 1),
        "versions": {"spark": spark.version, "python": platform.python_version(), "code_sha256": code_sha256()},
    }
    lake.write_text(spark, f"{model_dir}/report.json", json.dumps(report, ensure_ascii=False, indent=1, default=str))
    return report


def result_summary(report: Mapping) -> Dict[str, object]:
    """Phần báo cáo cho scheduler (file --result-file)."""
    if report["status"] != "ok":
        return {"status": report["status"], "days": len(report["days"]),
                "days_with_data": len(report["days_with_data"]), "required": report["required"]}
    return {"status": "ok", "model_version": report["model_version"], "model_path": report["model_path"],
            "days_with_data": len(report["source"]["days_with_data"]),
            "rows": {k: v["rows_used"] for k, v in report["split"].items()},
            "test_rmse": {m: v["rmse"] for m, v in report["test"]["overall"].items()}}


def _fmt(value) -> str:
    return "-" if value is None else f"{value:.4f}"


def main(argv: Optional[Iterable[str]] = None) -> int:
    from batch.correlation_anomaly import build_spark
    from common import lake
    from common.catalog import load_catalog

    parser = argparse.ArgumentParser(description="B3: dự báo độ ẩm đất 30 phút tới, so với persistence")
    parser.add_argument("--backfill", metavar="RUN_ID", help="học trên mọi ngày của một lượt backfill (ADR-0011)")
    parser.add_argument("--to", default="yesterday", help="lake realtime: ngày địa phương cuối (mặc định yesterday)")
    parser.add_argument("--days", type=int, help="lake realtime: số ngày tính tới --to (mặc định B3_WINDOW_DAYS)")
    parser.add_argument("--result-file", help="ghi kết quả JSON (cho scheduler)")
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    catalog = load_catalog()
    contract = lake.load_contract()
    cfg = B3Config.from_env()
    tz = catalog["topology"]["timezone"]
    spark = build_spark("greenhouse-b3-soil-moisture")
    try:
        uri, run = lake.lake_uri(), None
        if args.backfill:
            uri = lake.backfill_root(uri, args.backfill)
            run = json.loads(lake.read_text(spark, f"{uri}/_manifest.json") or "null")
            if not run or not run.get("ok"):
                log.error("Lượt backfill %s chưa nạp hoặc nạp không đạt kiểm tra (%s/_manifest.json)", args.backfill,
                          uri)
                return 2
            first = date.fromisoformat(run["generator"]["start_day_local"])
            days = [first + timedelta(days=i) for i in range(int(run["generator"]["days"]))]
        else:
            today = datetime.now(ZoneInfo(tz)).date()
            last = parse_day(args.to, today)
            if last >= today:
                log.error("B3 chỉ học trên ngày đã xong: --to %s phải trước hôm nay (%s)", last, today)
                return 2
            n = args.days or cfg.window_days
            days = [last - timedelta(days=back) for back in range(n - 1, -1, -1)]
        report = train(spark, catalog, uri, days, cfg, contract["version"], run=run)
        if args.result_file:
            pathlib.Path(args.result_file).write_text(json.dumps(result_summary(report), ensure_ascii=False))
        if report["status"] == "insufficient_data":
            log.warning("B3: %d/%d ngày có dữ liệu trong %s → %s, cần ít nhất %d: không học",
                        len(report["days_with_data"]), len(days), days[0], days[-1], report["required"])
            return EXIT_INSUFFICIENT_DATA
        split = report["split"]
        log.info("B3 %s: train %d ngày/%d dòng, validation %d/%d, test %d/%d; dataset %s", report["model_version"],
                 len(split["train"]["days"]), split["train"]["rows_used"], len(split["validation"]["days"]),
                 split["validation"]["rows_used"], len(split["test"]["days"]), split["test"]["rows_used"],
                 report["dataset"]["sha256"][:16])
        for name, m in report["test"]["overall"].items():
            log.info("test %-17s RMSE %s MAE %s R² %s (so với persistence %s)", name, _fmt(m["rmse"]), _fmt(m["mae"]),
                     _fmt(m["r2"]), _fmt(m["rmse_gain_vs_persistence"]))
        log.info("chọn: %s; %.0f s → %s", report["tuning"]["selected"], report["duration_s"], report["model_path"])
    finally:
        spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
