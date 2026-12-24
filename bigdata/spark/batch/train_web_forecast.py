"""Train the optional browser GBT with the existing simulator and B3 pipeline, without Kafka/HDFS.

Run locally from the repository root. Scratch data goes to a new directory, never to the live lake.
"""
import argparse
import json
import math
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "bigdata/simulator"))
sys.path.insert(0, str(ROOT / "bigdata/spark"))

from greenhouse_sim.backfill import BackfillSpec, build_simulation, generate, kind_of
from greenhouse_sim.catalog import parse_catalog
from greenhouse_sim.faults import FaultConfig
from batch import train_soil_moisture as b3
from common import lake

SPEC = BackfillSpec("web-b3", date(2026, 10, 1), 14, 1, 4, 42, FaultConfig(random_enabled=False))
# Seven 5-minute bins include the 30-minute lag. This bounds a zone request to 1,050 flow samples.
CONFIG = b3.B3Config(lookback_s=7 * b3.BIN_S)
GRIDS = {"linear_regression": [{"regParam": 0.01}], "random_forest": [{"numTrees": 50, "maxDepth": 8}],
         "gbt": [{"maxIter": 50, "maxDepth": 4}]}


def simulate(directory, catalog):
    """Write only columns used by B3. No fault injection, hence no invalid or duplicate messages."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    target = directory / "silver/sensor_readings"
    target.mkdir(parents=True)
    sim = build_simulation(SPEC, catalog)
    _, end = SPEC.window(catalog)
    rows = []
    fields = ("greenhouse_id", "zone_id", "sensor_type", "device_id", "message_id", "boot_id", "event_time", "value")
    part = 0
    for now, messages in generate(sim, end, SPEC.chunk_s):
        for msg in messages:
            if kind_of(msg) != "sensor":
                continue
            item = json.loads(msg.payload)
            item["zone_id"] = item["zone_id"] or catalog.greenhouse_scope_key
            item["event_time"] = datetime.fromisoformat(item["event_time"].replace("Z", "+00:00"))
            rows.append({key: item[key] for key in fields})
        if len(rows) >= 100000 or (now == end and rows):
            table = pa.Table.from_pylist(rows)
            table = table.append_column("date", table["event_time"].cast(pa.date32()))
            pq.write_table(table, target / f"part-{part:04}.parquet")
            rows.clear()
            part += 1
            if part % 5 == 0:
                print(f"Generated through {now.isoformat()}", flush=True)
    (target / "_SUCCESS").touch()


def tree_node(node):
    """Continuous split: feature <= threshold goes left. A scalar denotes a leaf."""
    if node.numDescendants() == 0:
        return node.prediction()
    split = node.split()
    return [split.featureIndex(), split.threshold(), tree_node(node.leftChild()), tree_node(node.rightChild())]


def clock_features(spark):
    # A one-ULP difference between JVM and browser trig can cross a learned split.
    # Use the same Spark expressions as build_examples for every possible local bin.
    from pyspark.sql import functions as F

    minutes = F.col("id")
    hour = F.floor(minutes / 60) + (minutes % 60) / 60.0
    angle = 2 * math.pi * hour / 24
    return [list(row) for row in spark.range(0, 1440, b3.BIN_S // 60, numPartitions=1)
            .select(F.sin(angle), F.cos(angle)).collect()]


def export_model(spark, report, catalog, model):
    """Keep only parameters required for inference, never training examples or test predictions."""
    features = report["features"]
    if features["used"] != list(b3.FEATURE_COLUMNS) or model.numFeatures != len(features["used"]):
        raise ValueError("Incomplete feature set")
    tuning = report["tuning"]
    score = min(row["validation_rmse"] for row in tuning["grids"]["gbt"])
    if not 0 <= score < tuning["persistence_validation_rmse"]:
        raise ValueError("GBT did not beat persistence on validation")
    pump = report["test"]["by_pump_window"].get("pump_window", {}).get("gbt")
    return {
        "version": report["model_version"], "dataset": report["dataset"]["sha256"],
        "catalog": report["catalog_version"], "timezone": catalog["topology"]["timezone"],
        "days": len(report["source"]["days_with_data"]), "seed": report["seed"],
        "rows": {k: v["rows_used"] for k, v in report["split"].items()},
        "testRmse": {k: report["test"]["overall"][k]["rmse"] for k in ("persistence", "gbt")},
        "pumpTest": {"rmse": pump["rmse"], "rows": pump["rows"]} if pump else None,
        "features": features["used"], "context": list(b3.CONTEXT_SENSORS),
        "lookback": features["lookback_s"], "bin": report["task"]["bin_s"],
        "horizon": report["task"]["horizon_s"], "irrigating": features["irrigating_fraction"],
        "flowThreshold": features["flow_threshold_lpm"], "clock": clock_features(spark),
        "trees": [[weight, tree_node(tree._java_obj.rootNode())]
                  for weight, tree in zip(model.treeWeights, model.trees)],
    }


def train(directory, catalog):
    from batch.correlation_anomaly import build_spark
    from pyspark.ml import PipelineModel

    days = [SPEC.start_day + timedelta(days=i) for i in range(SPEC.days)]
    spark = build_spark("B3-zone-forecast")
    try:
        report = b3.train(spark, catalog, directory.as_uri(), days, CONFIG, lake.load_contract()["version"], grids=GRIDS)
        print(b3.result_summary(report))
        if report["status"] != "ok":
            raise ValueError("Incomplete training data")
        pipeline = PipelineModel.load(report["model_path"] + "/gbt")
        portable = export_model(spark, report, catalog, pipeline.stages[-2])
        (directory / "soilMoisture.json").write_text(json.dumps(portable, separators=(",", ":"), allow_nan=False) + "\n")
    finally:
        spark.stop()


if __name__ == "__main__":
    # PySpark converts timestamps to local datetimes on collect, including partition lists.
    os.environ["TZ"] = "UTC"
    time.tzset()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="New local scratch directory")
    parser.add_argument("--reuse-silver", action="store_true", help="Reuse a completed simulation from this script")
    args = parser.parse_args()
    directory = args.directory.resolve()
    catalog = json.loads((ROOT / "packages/contracts/sensor_catalog.json").read_text())
    if not args.reuse_silver:
        directory.mkdir(parents=True)
        simulate(directory, parse_catalog(catalog))
    if not (directory / "silver/sensor_readings/_SUCCESS").is_file():
        parser.error("Missing completed simulation")
    train(directory, catalog)
