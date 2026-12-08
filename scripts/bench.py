#!/usr/bin/env python3
"""Bộ benchmark Giai đoạn 4 (E1–E4) cho A07-06 và A02-06.

- `E4`: Chạy CHỈ ĐỌC trên stack chính `da_cnpm_242` (khi `da_cnpm_242` đang chạy): đo độ trễ
  truy vấn `/api/bigdata/readings` vs Spark SQL trên silver (20 cửa sổ × 1 giờ, tách cold/warm)
  và dung lượng / số bản ghi Kafka, bronze, silver, Cassandra trong một ngày UTC đã khép.
- `E1`, `E2`, `E3`: Chạy trên các Compose project cô lập `greenhouse-bench-<run_id>-*` (khi
  `da_cnpm_242` đã dừng bằng `make down`), KHÔNG chạy `spark_batch`, luôn giữ volume theo Q3.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import csv
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.a07_harness import (  # noqa: E402
    DEFAULT_ISOLATED_OVERLAY,
    IsolatedProject,
    aggregate_bench_e1_steps,
    evaluate_e1_stability,
    new_run_id,
    parse_meminfo_bytes,
    percentile,
    summarize_series,
    wait_for,
    write_json,
)
from scripts.fault_matrix import (  # noqa: E402
    http_get_json,
    kafka_end_offsets,
)
from scripts.resource_study import (  # noqa: E402
    batch_status_snapshot,
    enrich_service_table,
    poll_pipeline_metrics,
    project_service_limits_and_restarts,
    project_volumes,
    run_measure_resources,
    summarize_metrics_samples,
)

BENCH_SERVICES = (
    "redis",
    "data_processor",
    "mosquitto",
    "kafka",
    "kafka_init",
    "mqtt_bridge",
    "cassandra",
    "cassandra_init",
    "namenode",
    "datanode",
    "hdfs_init",
    "spark_bronze",
    "spark_streaming",
    "simulator",
)
BENCH_LONG_LIVED = tuple(s for s in BENCH_SERVICES if not s.endswith("_init"))
LOCAL2_OVERLAY = ROOT / "infra" / "compose" / "test-bench-local2.yaml"

E1_DEFAULT_SPECS = (
    ("r100", 100.0, 3, 6, 4),
    ("r500", 500.0, 15, 6, 4),
    ("r1000", 1000.0, 30, 6, 4),
    ("r2000", 2000.0, 30, 6, 8),
    ("r5000", 5000.0, 40, 6, 15),
)

SIM_STATS_RE = re.compile(
    r"stats\s+(\{[^\n]+\})\s+published=(\d+)\s+dropped=(\d+)"
)


@dataclass(frozen=True)
class E1StepSpec:
    label: str
    target_rate_s: float
    greenhouses: int
    zones: int
    time_scale: int
    nominal_rate_s: float


def load_sensor_catalog() -> Dict[str, Any]:
    path = ROOT / "packages" / "contracts" / "sensor_catalog.json"
    return json.loads(path.read_text(encoding="utf-8"))


def compute_nominal_rate(
    greenhouses: int,
    zones: int,
    time_scale: int,
    catalog: Optional[Mapping[str, Any]] = None,
) -> float:
    doc = catalog or load_sensor_catalog()
    sensors = doc.get("sensors") or []
    zone_rate = sum(1.0 / float(s["period_s"]) for s in sensors if s.get("scope") == "zone")
    gh_rate = sum(1.0 / float(s["period_s"]) for s in sensors if s.get("scope") == "greenhouse")
    return round(float(time_scale) * (greenhouses * zones * zone_rate + greenhouses * gh_rate), 2)


def default_e1_steps(catalog: Optional[Mapping[str, Any]] = None) -> List[E1StepSpec]:
    doc = catalog or load_sensor_catalog()
    return [
        E1StepSpec(
            label=label,
            target_rate_s=target,
            greenhouses=gh,
            zones=zones,
            time_scale=ts,
            nominal_rate_s=compute_nominal_rate(gh, zones, ts, doc),
        )
        for label, target, gh, zones, ts in E1_DEFAULT_SPECS
    ]


def parse_e1_step_spec(raw: str, catalog: Optional[Mapping[str, Any]] = None) -> E1StepSpec:
    parts = [p.strip() for p in raw.split(":")]
    if len(parts) == 5:
        label, target_s, gh_s, z_s, ts_s = parts
        gh, z, ts = int(gh_s), int(z_s), int(ts_s)
        target = float(target_s)
    elif len(parts) == 3:
        gh, z, ts = int(parts[0]), int(parts[1]), int(parts[2])
        target = compute_nominal_rate(gh, z, ts, catalog)
        label = f"g{gh}z{z}t{ts}"
    else:
        raise ValueError(f"Định dạng E1 step không hợp lệ: {raw!r} (dùng label:target:gh:zones:scale hoặc gh:zones:scale)")
    return E1StepSpec(
        label=label,
        target_rate_s=target,
        greenhouses=gh,
        zones=z,
        time_scale=ts,
        nominal_rate_s=compute_nominal_rate(gh, z, ts, catalog),
    )


def parse_iso_utc(ts: str) -> dt.datetime:
    if not ts:
        raise ValueError("Timestamp rỗng")
    norm = ts[:-1] + "+00:00" if ts.endswith("Z") else ts
    parsed = dt.datetime.fromisoformat(norm)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def compute_served_latency_ms(
    event_time_iso: Optional[str],
    served_at_iso: Optional[str],
    clock_skew_ms: float = 0.0,
) -> Optional[float]:
    if not event_time_iso or not served_at_iso:
        return None
    try:
        ev = parse_iso_utc(event_time_iso)
        srv = parse_iso_utc(served_at_iso)
    except ValueError:
        return None
    return round((srv - ev).total_seconds() * 1000.0 - float(clock_skew_ms), 3)


def summarize_latest_polls(
    polls: Sequence[Mapping[str, Any]],
    clock_skew_ms: float = 0.0,
) -> Dict[str, Any]:
    all_served_ms: List[float] = []
    unique_served_ms: List[float] = []
    poll_age_ms: List[float] = []
    seen_updates: set = set()
    for sample in polls:
        if sample.get("http_status") != 200:
            continue
        readings = sample.get("readings") or {}
        if not isinstance(readings, Mapping):
            continue
        for sensor_type, item in readings.items():
            if not isinstance(item, Mapping):
                continue
            ev_ts = item.get("event_time")
            srv_ts = item.get("served_at")
            lat = compute_served_latency_ms(ev_ts, srv_ts, clock_skew_ms=clock_skew_ms)
            if lat is not None:
                all_served_ms.append(lat)
                key = (sensor_type, ev_ts, srv_ts)
                if key not in seen_updates:
                    seen_updates.add(key)
                    unique_served_ms.append(lat)
            age_s = item.get("age_s")
            if age_s is not None:
                poll_age_ms.append(round(float(age_s) * 1000.0, 3))

    return {
        "polls_total": len(polls),
        "polls_200": sum(1 for s in polls if s.get("http_status") == 200),
        "served_minus_event_unique_ms": summarize_series(unique_served_ms),
        "served_minus_event_all_polls_ms": summarize_series(all_served_ms),
        "client_poll_age_ms": summarize_series(poll_age_ms),
    }


def parse_kafka_log_dirs(stdout: str, topic_prefix: Optional[str] = None) -> Dict[str, Any]:
    start = stdout.find("{")
    if start == -1:
        raise ValueError("Không thấy JSON trong output kafka-log-dirs")
    doc = json.loads(stdout[start:])
    by_topic: Dict[str, int] = {}
    partitions: Dict[str, int] = {}
    for broker in doc.get("brokers") or []:
        for ldir in broker.get("logDirs") or []:
            for part in ldir.get("partitions") or []:
                pname = str(part.get("partition") or "")
                size = int(part.get("size") or 0)
                if "-" in pname:
                    topic, _idx = pname.rsplit("-", 1)
                else:
                    topic = pname
                if topic_prefix and not topic.startswith(topic_prefix):
                    continue
                partitions[pname] = size
                by_topic[topic] = by_topic.get(topic, 0) + size
    return {
        "total_bytes": sum(by_topic.values()),
        "by_topic_bytes": dict(sorted(by_topic.items())),
        "partitions": dict(sorted(partitions.items())),
    }


def parse_hdfs_du(stdout: str) -> Dict[str, Dict[str, int]]:
    out: Dict[str, Dict[str, int]] = {}
    for line in stdout.splitlines():
        parts = line.strip().split()
        if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit():
            out[parts[2]] = {"logical_bytes": int(parts[0]), "disk_bytes": int(parts[1])}
    return out


def parse_nodetool_tablestats(stdout: str) -> Dict[str, Any]:
    parsed: Dict[str, Any] = {}
    patterns = {
        "sstables": r"SSTable count:\s*(\d+)",
        "space_used_live_bytes": r"Space used \(live\):\s*(\d+)",
        "space_used_total_bytes": r"Space used \(total\):\s*(\d+)",
        "compression_ratio": r"SSTable Compression Ratio:\s*([0-9.]+)",
        "estimated_partitions": r"Number of partitions \(estimate\):\s*(\d+)",
        "memtable_data_bytes": r"Memtable data size:\s*(\d+)",
    }
    for key, pat in patterns.items():
        m = re.search(pat, stdout)
        if m:
            raw = m.group(1)
            parsed[key] = float(raw) if "." in raw else int(raw)
    return parsed


def bytes_per_record(total_bytes: Optional[int], count: Optional[int]) -> Optional[float]:
    if total_bytes is None or count is None or count <= 0:
        return None
    return round(float(total_bytes) / float(count), 2)


def should_stop_e1(steps: Sequence[Mapping[str, Any]]) -> Tuple[bool, Optional[str]]:
    if not steps:
        return False, None
    last = steps[-1]
    if int(last.get("oom_killed") or 0) > 0:
        return True, f"Bậc {last.get('label')} gặp OOM ({last.get('oom_killed')} container)"
    if last.get("generator_limited"):
        return True, (
            f"Bậc {last.get('label')} chạm giới hạn simulator/generator "
            f"({last.get('kafka_ingress_rate_s')} < 90% danh nghĩa {last.get('nominal_rate_s')} msg/s)"
        )
    if len(steps) >= 2 and (not steps[-1].get("stable")) and (not steps[-2].get("stable")):
        return True, f"2 bậc liên tiếp mất ổn định ({steps[-2].get('label')}, {steps[-1].get('label')})"
    return False, None


SIM_TS_RE = re.compile(r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2},\d{3})")


def parse_simulator_stats(logs: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for line in logs.splitlines():
        m = SIM_STATS_RE.search(line)
        if not m:
            continue
        ts_match = SIM_TS_RE.search(line)
        ts_str = ts_match.group(1).replace(",", ".") if ts_match else ""
        try:
            ts = dt.datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=dt.timezone.utc) if ts_str else None
        except ValueError:
            ts = None
        try:
            stats_dict = json.loads(m.group(1).replace("'", '"'))
        except json.JSONDecodeError:
            stats_dict = {}
        rows.append({
            "timestamp": ts.isoformat() if ts else ts_str,
            "epoch_s": ts.timestamp() if ts else None,
            "sensor_events": stats_dict.get("sensor_events"),
            "published": int(m.group(2)),
            "dropped": int(m.group(3)),
        })
    return rows


def write_csv(path: Path, fieldnames: Sequence[str], rows: Sequence[Mapping[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fieldnames), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def git_commit() -> str:
    proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, capture_output=True, check=True)
    return proc.stdout.strip()


def da_cnpm_running_containers() -> List[str]:
    proc = subprocess.run(
        ["docker", "ps", "--filter", "label=com.docker.compose.project=da_cnpm_242", "--format", "{{.Names}}"],
        cwd=ROOT, text=True, capture_output=True, check=False, timeout=20,
    )
    return [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]


def require_da_cnpm_stopped() -> None:
    running = da_cnpm_running_containers()
    if running:
        raise RuntimeError(
            "Stack chính `da_cnpm_242` vẫn đang chạy (" + ", ".join(running[:4]) +
            "). Chạy E4 trước hoặc `make down` (giữ volume) rồi mới chạy E1/E2/E3."
        )


def require_da_cnpm_running() -> None:
    running = da_cnpm_running_containers()
    if not running:
        raise RuntimeError("`da_cnpm_242` chưa chạy; E4 cần stack chính đang lên để đọc chỉ-đọc.")


def measure_container_clock_skew(project: IsolatedProject, services: Sequence[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for svc in services:
        t0 = time.time()
        cmd_res = project.run("exec", "-T", svc, "date", "+%s.%N", check=False, timeout=15)
        t1 = time.time()
        if not cmd_res:
            cmd_res = project.run("exec", "-T", svc, "date", "+%s", check=False, timeout=15)
        try:
            c_epoch = float(cmd_res.strip().splitlines()[-1])
            host_mid = (t0 + t1) / 2.0
            out[svc] = {
                "skew_ms": round((c_epoch - host_mid) * 1000.0, 2),
                "rtt_ms": round((t1 - t0) * 1000.0, 2),
            }
        except ValueError:
            out[svc] = {"error": cmd_res or "date failed"}
    return out


def wait_pipeline_ok(core_url: str, timeout_s: float = 180.0) -> Dict[str, Any]:
    def check() -> Optional[Dict[str, Any]]:
        status, data = http_get_json(core_url, "/api/bigdata/pipeline/metrics", timeout=10.0)
        if status == 200 and isinstance(data, dict) and data.get("status") == "ok":
            names = {q.get("name") for q in (data.get("queries") or [])}
            if {"q1_bronze", "q2_raw_cassandra", "q3_agg_1m", "q4_alerts", "q5_serving"}.issubset(names):
                return data
        return None

    return wait_for("pipeline metrics status=ok (q1..q5)", check, timeout_s=timeout_s, interval_s=3.0)


def poll_latest_loop(
    core_url: str,
    duration_s: float,
    interval_s: float = 1.0,
    gh: str = "gh01",
    zone: str = "z1",
) -> List[Dict[str, Any]]:
    started = time.monotonic()
    samples: List[Dict[str, Any]] = []
    path = f"/api/bigdata/zones/{gh}/{zone}/latest"
    while True:
        elapsed = round(time.monotonic() - started, 2)
        t0 = time.perf_counter()
        status, data = http_get_json(core_url, path, timeout=10.0)
        rtt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        row: Dict[str, Any] = {"elapsed_s": elapsed, "http_status": status, "api_rtt_ms": rtt_ms}
        if status == 200 and isinstance(data, dict):
            row["readings"] = data.get("readings") or {}
        samples.append(row)
        now_elapsed = time.monotonic() - started
        if now_elapsed >= duration_s:
            break
        time.sleep(min(interval_s, max(0.0, duration_s - now_elapsed)))
    return samples


def poll_metrics_interval(core_url: str, duration_s: float, interval_s: float = 5.0) -> List[Dict[str, Any]]:
    return poll_pipeline_metrics(core_url, duration_s=duration_s, interval_s=interval_s)


def run_single_pipeline_bench(
    run_id: str,
    label: str,
    project_suffix: str,
    out_dir: Path,
    env_overrides: Mapping[str, str],
    warmup_s: float,
    measure_s: float,
    no_build: bool = True,
    overlays: Sequence[Path] = (DEFAULT_ISOLATED_OVERLAY,),
    poll_latest_interval_s: Optional[float] = None,
    metrics_interval_s: float = 5.0,
    stats_interval_s: float = 5.0,
    nominal_rate_s: Optional[float] = None,
) -> Dict[str, Any]:
    proj = IsolatedProject(
        "bench",
        run_id=f"{run_id}-{project_suffix}",
        profiles=("bigdata", "pipeline"),
        overlays=overlays,
        env_overrides=env_overrides,
    )
    with proj:
        try:
            if not no_build:
                proj.run("build", *BENCH_SERVICES, capture=False, timeout=1800)
            proj.up(BENCH_SERVICES, build=False, wait_timeout_s=360)
            proj.wait_healthy(BENCH_LONG_LIVED, timeout_s=300)
            core_port = proj.port("data_processor", 8000).rsplit(":", 1)[-1]
            core_url = f"http://127.0.0.1:{core_port}"
            wait_pipeline_ok(core_url, timeout_s=240.0)

            clock_skew = measure_container_clock_skew(
                proj, ("simulator", "spark_streaming", "redis", "data_processor")
            )
            if warmup_s > 0:
                time.sleep(warmup_s)

            offsets_before = kafka_end_offsets(proj, "iot.sensor.raw")
            t_start = time.monotonic()
            sim_logs_before = proj.logs(["simulator"], tail=40)

            raw_res_path = out_dir / f"{label}_resources_raw.json"
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                fut_res = pool.submit(
                    run_measure_resources, proj.project, label, measure_s, stats_interval_s, raw_res_path
                )
                fut_met = pool.submit(poll_metrics_interval, core_url, measure_s, metrics_interval_s)
                fut_lat = (
                    pool.submit(poll_latest_loop, core_url, measure_s, poll_latest_interval_s)
                    if poll_latest_interval_s is not None
                    else None
                )
                raw_res = fut_res.result()
                metrics_samples = fut_met.result()
                latest_samples = fut_lat.result() if fut_lat is not None else None

            offsets_after = kafka_end_offsets(proj, "iot.sensor.raw")
            t_end = time.monotonic()
            sim_logs_after = proj.logs(["simulator"], tail=120)
            limits = project_service_limits_and_restarts(proj.project)
            volumes = proj.list_volumes()
        except Exception as exc:  # noqa: BLE001
            limits = project_service_limits_and_restarts(proj.project)
            volumes = proj.list_volumes()
            restarts_total = sum(int(v.get("restart_count") or 0) for v in limits.values())
            oom_total = sum(1 for v in limits.values() if v.get("oom_killed"))
            tail_logs = proj.logs(["spark_streaming", "spark_bronze", "simulator", "mqtt_bridge"], tail=30)
            return {
                "label": label,
                "project": proj.project,
                "nominal_rate_s": nominal_rate_s,
                "kafka_ingress_rate_s": 0.0,
                "ingress_rate_s": 0.0,
                "restarts": restarts_total,
                "oom_killed": oom_total,
                "stable": False,
                "generator_limited": False,
                "limits": limits,
                "volumes": volumes,
                "error": str(exc),
                "logs_tail": tail_logs[-3000:],
            }

    actual_s = max(1e-6, t_end - t_start)
    kafka_delta = sum(offsets_after.get(p, 0) - offsets_before.get(p, 0) for p in offsets_after)
    kafka_ingress_rate_s = round(kafka_delta / actual_s, 3)

    stats_before = parse_simulator_stats(sim_logs_before)
    stats_after = parse_simulator_stats(sim_logs_after)
    sim_rate_s = None
    sim_dropped = 0
    if stats_after:
        sim_dropped = stats_after[-1]["dropped"]
    if len(stats_after) >= 2:
        first_s = stats_after[0]
        last_s = stats_after[-1]
        if first_s.get("epoch_s") and last_s.get("epoch_s") and last_s["epoch_s"] > first_s["epoch_s"]:
            dt_sim = last_s["epoch_s"] - first_s["epoch_s"]
            ev0 = first_s.get("sensor_events") or first_s.get("published") or 0
            ev1 = last_s.get("sensor_events") or last_s.get("published") or 0
            if ev1 >= ev0:
                sim_rate_s = round((ev1 - ev0) / dt_sim, 3)
    elif stats_after and stats_after[-1].get("sensor_events") is not None:
        sim_rate_s = round(float(stats_after[-1]["sensor_events"]) / max(1.0, warmup_s + measure_s), 3)

    metrics_summary = summarize_metrics_samples(metrics_samples)
    write_json(out_dir / f"{label}_metrics_samples.json", metrics_samples)
    if latest_samples is not None:
        write_json(out_dir / f"{label}_latest_samples.json", latest_samples)

    ok_metrics = [s for s in metrics_samples if s.get("http_status") == 200]
    query_lag_points: Dict[str, List[Tuple[float, float]]] = {}
    for sample in ok_metrics:
        for qname, qdata in (sample.get("queries") or {}).items():
            lag = qdata.get("offsets_behind")
            if lag is not None:
                query_lag_points.setdefault(qname, []).append((float(sample["elapsed_s"]), float(lag)))
    p95_points = [
        (float(s["elapsed_s"]), float(s["p95_latency_ms"]))
        for s in ok_metrics
        if s.get("p95_latency_ms") is not None
    ]

    restarts_total = sum(int(v.get("restart_count") or 0) for v in limits.values())
    oom_total = sum(1 for v in limits.values() if v.get("oom_killed"))
    services_table = enrich_service_table(raw_res["summary"], limits)
    by_svc = {row["service"]: row for row in services_table}

    stability = evaluate_e1_stability(
        ingress_rate_s=kafka_ingress_rate_s,
        query_lag_points=query_lag_points,
        p95_points=p95_points,
        restarts=restarts_total,
        oom_killed=oom_total,
        nominal_rate_s=nominal_rate_s,
    )

    result: Dict[str, Any] = {
        "label": label,
        "project": proj.project,
        "warmup_s": warmup_s,
        "measure_s": round(actual_s, 2),
        "nominal_rate_s": nominal_rate_s,
        "simulator_rate_s": sim_rate_s,
        "simulator_dropped": sim_dropped,
        "simulator_stats_before_count": len(stats_before),
        "kafka_offsets_delta": kafka_delta,
        "kafka_ingress_rate_s": kafka_ingress_rate_s,
        "ingress_rate_s": kafka_ingress_rate_s,
        "clock_skew": clock_skew,
        "restarts": restarts_total,
        "oom_killed": oom_total,
        "stable": stability["stable"],
        "stability": stability,
        "generator_limited": stability["generator_limited"],
        "pipeline_metrics": metrics_summary,
        "resources": {
            "total_memory_bytes_max": raw_res["summary"]["total_memory_bytes_max"],
            "total_memory_bytes_p95": raw_res["summary"]["total_memory_bytes_p95"],
            "total_cpu_percent_avg": raw_res["summary"]["total_cpu_percent_avg"],
            "total_cpu_percent_max": raw_res["summary"]["total_cpu_percent_max"],
            "spark_streaming": by_svc.get("spark_streaming"),
            "spark_bronze": by_svc.get("spark_bronze"),
            "kafka": by_svc.get("kafka"),
            "cassandra": by_svc.get("cassandra"),
            "mqtt_bridge": by_svc.get("mqtt_bridge"),
            "simulator": by_svc.get("simulator"),
            "services": services_table,
        },
        "volumes": volumes,
    }
    if latest_samples is not None:
        max_skew = max(
            (abs(v.get("skew_ms", 0.0)) for v in clock_skew.values() if isinstance(v, Mapping)),
            default=0.0,
        )
        result["latest_poll"] = summarize_latest_polls(latest_samples, clock_skew_ms=0.0)
        result["clock_skew_max_abs_ms"] = max_skew
    return result


def run_e1(
    out_dir: Path,
    run_id: str,
    steps: Sequence[E1StepSpec],
    warmup_s: float,
    measure_s: float,
    max_s: float,
    no_build: bool,
) -> Dict[str, Any]:
    require_da_cnpm_stopped()
    catalog = load_sensor_catalog()
    cat_top = catalog["topology"]
    completed: List[Dict[str, Any]] = []
    stop_reason: Optional[str] = None
    all_volumes: List[Dict[str, Any]] = []

    for step in steps:
        env = {
            "SIM_PROFILE": "demo",
            "SIM_SEED": "42",
            "SIM_FAULTS": "on",
            "SIM_GREENHOUSES": str(step.greenhouses),
            "SIM_ZONES_PER_GREENHOUSE": str(step.zones),
            "SIM_TIME_SCALE": str(step.time_scale),
        }
        try:
            res = run_single_pipeline_bench(
                run_id=run_id,
                label=f"E1_{step.label}",
                project_suffix=f"e1-{step.label}",
                out_dir=out_dir,
                env_overrides=env,
                warmup_s=warmup_s,
                measure_s=measure_s,
                no_build=no_build,
                nominal_rate_s=step.nominal_rate_s,
            )
            res.update({
                "target_rate_s": step.target_rate_s,
                "greenhouses": step.greenhouses,
                "zones_per_greenhouse": step.zones,
                "time_scale": step.time_scale,
                "exceeds_catalog_topology": (
                    step.greenhouses > int(cat_top["greenhouses"])
                    or step.zones > int(cat_top["zones_per_greenhouse"])
                ),
            })
        except Exception as exc:  # noqa: BLE001
            res = {
                "label": f"E1_{step.label}",
                "target_rate_s": step.target_rate_s,
                "nominal_rate_s": step.nominal_rate_s,
                "greenhouses": step.greenhouses,
                "zones_per_greenhouse": step.zones,
                "time_scale": step.time_scale,
                "stable": False,
                "generator_limited": False,
                "oom_killed": 0,
                "restarts": 0,
                "ingress_rate_s": 0.0,
                "error": str(exc),
                "volumes": project_volumes(f"greenhouse-bench-{run_id}-e1-{step.label}"),
            }
        completed.append(res)
        all_volumes.extend(res.get("volumes") or [])
        write_json(out_dir / f"E1_{step.label}.json", res)

        stop, reason = should_stop_e1(completed)
        if stop:
            stop_reason = reason
            break

    max_confirm: Optional[Dict[str, Any]] = None
    full_rate_stable = [
        s for s in completed
        if s.get("stable") and not s.get("generator_limited") and s.get("kafka_ingress_rate_s") is not None
    ]
    stable_steps = full_rate_stable or [
        s for s in completed if s.get("stable") and s.get("kafka_ingress_rate_s") is not None
    ]
    if stable_steps and max_s > measure_s:
        best = max(stable_steps, key=lambda item: float(item["kafka_ingress_rate_s"]))
        best_spec = next(
            (st for st in steps if f"E1_{st.label}" == best["label"]),
            None,
        )
        if best_spec is not None:
            env = {
                "SIM_PROFILE": "demo",
                "SIM_SEED": "42",
                "SIM_FAULTS": "on",
                "SIM_GREENHOUSES": str(best_spec.greenhouses),
                "SIM_ZONES_PER_GREENHOUSE": str(best_spec.zones),
                "SIM_TIME_SCALE": str(best_spec.time_scale),
            }
            max_confirm = run_single_pipeline_bench(
                run_id=run_id,
                label=f"E1_{best_spec.label}_15m",
                project_suffix=f"e1-{best_spec.label}-15m",
                out_dir=out_dir,
                env_overrides=env,
                warmup_s=warmup_s,
                measure_s=max_s,
                no_build=True,
                nominal_rate_s=best_spec.nominal_rate_s,
            )
            all_volumes.extend(max_confirm.get("volumes") or [])
            write_json(out_dir / "E1_max_15m.json", max_confirm)

    summary = aggregate_bench_e1_steps(completed, target_rate_s=5000.0)
    payload = {
        "schema_version": 1,
        "experiment": "E1",
        "run_id": run_id,
        "commit": git_commit(),
        "catalog_topology": cat_top,
        "stop_reason": stop_reason,
        "summary": summary,
        "steps": completed,
        "max_stable_confirmation_15m": max_confirm,
        "volumes": all_volumes,
    }
    write_json(out_dir / "E1.json", payload)

    csv_rows = []
    for s in completed:
        pm = s.get("pipeline_metrics") or {}
        res_block = s.get("resources") or {}
        sp_stream = res_block.get("spark_streaming") or {}
        csv_rows.append({
            "label": s.get("label"),
            "target_rate_s": s.get("target_rate_s"),
            "nominal_rate_s": s.get("nominal_rate_s"),
            "simulator_rate_s": s.get("simulator_rate_s"),
            "kafka_ingress_rate_s": s.get("kafka_ingress_rate_s"),
            "processing_rate_mean": (pm.get("processing_rate_1m") or {}).get("mean"),
            "p50_ms_mean": (pm.get("p50_latency_ms") or {}).get("mean"),
            "p95_ms_mean": (pm.get("p95_latency_ms") or {}).get("mean"),
            "p95_ingest_ms_mean": (pm.get("p95_ingest_latency_ms") or {}).get("mean"),
            "spark_streaming_cpu_avg": sp_stream.get("cpu_percent_avg"),
            "spark_streaming_ram_max_pct": sp_stream.get("peak_percent_of_limit"),
            "total_ram_max_bytes": res_block.get("total_memory_bytes_max"),
            "restarts": s.get("restarts"),
            "oom_killed": s.get("oom_killed"),
            "generator_limited": s.get("generator_limited"),
            "stable": s.get("stable"),
            "error": s.get("error"),
        })
    write_csv(
        out_dir / "E1_steps.csv",
        (
            "label", "target_rate_s", "nominal_rate_s", "simulator_rate_s", "kafka_ingress_rate_s",
            "processing_rate_mean", "p50_ms_mean", "p95_ms_mean", "p95_ingest_ms_mean",
            "spark_streaming_cpu_avg", "spark_streaming_ram_max_pct", "total_ram_max_bytes",
            "restarts", "oom_killed", "generator_limited", "stable", "error",
        ),
        csv_rows,
    )
    return payload


def run_e2(
    out_dir: Path,
    run_id: str,
    intervals_s: Sequence[int],
    warmup_s: float,
    measure_s: float,
    no_build: bool,
) -> Dict[str, Any]:
    require_da_cnpm_stopped()
    runs: List[Dict[str, Any]] = []
    all_volumes: List[Dict[str, Any]] = []
    nominal_demo = compute_nominal_rate(3, 4, 1)

    for iv in intervals_s:
        env = {
            "SIM_PROFILE": "demo",
            "SIM_SEED": "42",
            "SIM_FAULTS": "on",
            "TRIGGER_INTERVAL": f"{iv} seconds",
        }
        res = run_single_pipeline_bench(
            run_id=run_id,
            label=f"E2_t{iv}s",
            project_suffix=f"e2-t{iv}s",
            out_dir=out_dir,
            env_overrides=env,
            warmup_s=warmup_s,
            measure_s=measure_s,
            no_build=no_build,
            poll_latest_interval_s=1.0,
            metrics_interval_s=5.0,
            stats_interval_s=5.0,
            nominal_rate_s=nominal_demo,
        )
        res["trigger_interval"] = f"{iv} seconds"
        runs.append(res)
        all_volumes.extend(res.get("volumes") or [])
        write_json(out_dir / f"E2_t{iv}s.json", res)

    payload = {
        "schema_version": 1,
        "experiment": "E2",
        "run_id": run_id,
        "commit": git_commit(),
        "web_ui_poll_interval_ms": {
            "zones_dashboard": 5000,
            "zone_detail": 5000,
            "alerts": 15000,
        },
        "browser_e2e_status": "NOT_RUN",
        "runs": runs,
        "volumes": all_volumes,
    }
    write_json(out_dir / "E2.json", payload)

    csv_rows = []
    for r in runs:
        pm = r.get("pipeline_metrics") or {}
        lp = (r.get("latest_poll") or {}).get("served_minus_event_unique_ms") or {}
        pa = (r.get("latest_poll") or {}).get("client_poll_age_ms") or {}
        csv_rows.append({
            "trigger_interval": r.get("trigger_interval"),
            "kafka_ingress_rate_s": r.get("kafka_ingress_rate_s"),
            "ingest_p95_mean_ms": (pm.get("p95_ingest_latency_ms") or {}).get("mean"),
            "e2e_p50_mean_ms": (pm.get("p50_latency_ms") or {}).get("mean"),
            "e2e_p95_mean_ms": (pm.get("p95_latency_ms") or {}).get("mean"),
            "e2e_p95_max_ms": (pm.get("p95_latency_ms") or {}).get("max"),
            "served_unique_count": lp.get("count"),
            "served_unique_p50_ms": lp.get("p50"),
            "served_unique_p95_ms": lp.get("p95"),
            "served_unique_p99_ms": lp.get("p99"),
            "client_poll_age_p95_ms": pa.get("p95"),
            "spark_streaming_cpu_avg": ((r.get("resources") or {}).get("spark_streaming") or {}).get("cpu_percent_avg"),
        })
    write_csv(
        out_dir / "E2_runs.csv",
        (
            "trigger_interval", "kafka_ingress_rate_s", "ingest_p95_mean_ms",
            "e2e_p50_mean_ms", "e2e_p95_mean_ms", "e2e_p95_max_ms",
            "served_unique_count", "served_unique_p50_ms", "served_unique_p95_ms", "served_unique_p99_ms",
            "client_poll_age_p95_ms", "spark_streaming_cpu_avg",
        ),
        csv_rows,
    )
    return payload


def run_e3(
    out_dir: Path,
    run_id: str,
    step_spec: E1StepSpec,
    warmup_s: float,
    measure_s: float,
    no_build: bool,
) -> Dict[str, Any]:
    require_da_cnpm_stopped()
    configs = (
        ("local2", "local[2]", (DEFAULT_ISOLATED_OVERLAY, LOCAL2_OVERLAY)),
        ("local4", "local[4]", (DEFAULT_ISOLATED_OVERLAY,)),
    )
    runs: List[Dict[str, Any]] = []
    all_volumes: List[Dict[str, Any]] = []
    env = {
        "SIM_PROFILE": "demo",
        "SIM_SEED": "42",
        "SIM_FAULTS": "on",
        "SIM_GREENHOUSES": str(step_spec.greenhouses),
        "SIM_ZONES_PER_GREENHOUSE": str(step_spec.zones),
        "SIM_TIME_SCALE": str(step_spec.time_scale),
    }

    for tag, master, overlays in configs:
        res = run_single_pipeline_bench(
            run_id=run_id,
            label=f"E3_{tag}",
            project_suffix=f"e3-{tag}",
            out_dir=out_dir,
            env_overrides=env,
            warmup_s=warmup_s,
            measure_s=measure_s,
            no_build=no_build,
            overlays=overlays,
            nominal_rate_s=step_spec.nominal_rate_s,
        )
        res["spark_master"] = master
        res["kafka_partitions"] = 6
        runs.append(res)
        all_volumes.extend(res.get("volumes") or [])
        write_json(out_dir / f"E3_{tag}.json", res)

    payload = {
        "schema_version": 1,
        "experiment": "E3",
        "run_id": run_id,
        "commit": git_commit(),
        "step_spec": {
            "greenhouses": step_spec.greenhouses,
            "zones": step_spec.zones,
            "time_scale": step_spec.time_scale,
            "nominal_rate_s": step_spec.nominal_rate_s,
        },
        "partitions_tested": 6,
        "partitions_3_and_12_status": "NOT_RUN",
        "runs": runs,
        "volumes": all_volumes,
    }
    write_json(out_dir / "E3.json", payload)

    csv_rows = []
    for r in runs:
        pm = r.get("pipeline_metrics") or {}
        sp_stream = (r.get("resources") or {}).get("spark_streaming") or {}
        csv_rows.append({
            "spark_master": r.get("spark_master"),
            "kafka_partitions": r.get("kafka_partitions"),
            "kafka_ingress_rate_s": r.get("kafka_ingress_rate_s"),
            "processing_rate_mean": (pm.get("processing_rate_1m") or {}).get("mean"),
            "p50_ms_mean": (pm.get("p50_latency_ms") or {}).get("mean"),
            "p95_ms_mean": (pm.get("p95_latency_ms") or {}).get("mean"),
            "spark_streaming_cpu_avg": sp_stream.get("cpu_percent_avg"),
            "spark_streaming_cpu_max": sp_stream.get("cpu_percent_max"),
            "spark_streaming_ram_max_pct": sp_stream.get("peak_percent_of_limit"),
            "stable": r.get("stable"),
        })
    write_csv(
        out_dir / "E3_runs.csv",
        (
            "spark_master", "kafka_partitions", "kafka_ingress_rate_s", "processing_rate_mean",
            "p50_ms_mean", "p95_ms_mean", "spark_streaming_cpu_avg", "spark_streaming_cpu_max",
            "spark_streaming_ram_max_pct", "stable",
        ),
        csv_rows,
    )
    return payload


def fetch_all_readings_pages(
    core_url: str,
    gh: str,
    zone: str,
    sensor_type: str,
    start_iso: str,
    end_iso: str,
    limit: int = 2000,
) -> Dict[str, Any]:
    cursor: Optional[str] = None
    total_rows = 0
    pages = 0
    t0 = time.perf_counter()
    while True:
        params = {
            "gh": gh,
            "zone": zone,
            "sensor_type": sensor_type,
            "from": start_iso,
            "to": end_iso,
            "limit": str(limit),
        }
        if cursor:
            params["cursor"] = cursor
        qs = urllib.parse.urlencode(params)
        status, body = http_get_json(core_url, f"/api/bigdata/readings?{qs}", timeout=60.0)
        if status != 200 or not isinstance(body, dict):
            raise RuntimeError(f"/api/bigdata/readings failed ({status}): {body}")
        pages += 1
        items = body.get("items") or []
        total_rows += len(items)
        cursor = body.get("next_cursor")
        if not cursor:
            break
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {"latency_ms": elapsed_ms, "rows": total_rows, "pages": pages}


def _e4_cassandra_counts_in_container(project: str, target_day: str) -> Dict[str, Any]:
    script = (
        "import json, sys\n"
        "from cassandra.cluster import Cluster\n"
        f"target_day = {target_day!r}\n"
        "cluster = Cluster(['cassandra'], port=9042)\n"
        "sess = cluster.connect('iot')\n"
        "parts = list(sess.execute('SELECT DISTINCT greenhouse_id, zone_id, sensor_type, day FROM sensor_readings'))\n"
        "prep = sess.prepare('SELECT COUNT(*) FROM sensor_readings WHERE greenhouse_id=? AND zone_id=? AND sensor_type=? AND day=?')\n"
        "total_all = 0\n"
        "day_total = 0\n"
        "day_by_gh = {}\n"
        "day_by_scope = {}\n"
        "days_summary = {}\n"
        "for r in parts:\n"
        "    d = str(r.day)\n"
        "    c = int(sess.execute(prep, (r.greenhouse_id, r.zone_id, r.sensor_type, r.day)).one()[0])\n"
        "    total_all += c\n"
        "    days_summary[d] = days_summary.get(d, 0) + c\n"
        "    if d == target_day:\n"
        "        day_total += c\n"
        "        day_by_gh[r.greenhouse_id] = day_by_gh.get(r.greenhouse_id, 0) + c\n"
        "        sc = 'greenhouse' if r.zone_id == '_greenhouse' else 'zone'\n"
        "        day_by_scope[sc] = day_by_scope.get(sc, 0) + c\n"
        "print(json.dumps({\n"
        "    'partitions_total': len(parts),\n"
        "    'rows_total_all_days': total_all,\n"
        "    'rows_by_day': dict(sorted(days_summary.items())),\n"
        "    'target_day': target_day,\n"
        "    'target_day_rows': day_total,\n"
        "    'target_day_by_gh': dict(sorted(day_by_gh.items())),\n"
        "    'target_day_by_scope': dict(sorted(day_by_scope.items())),\n"
        "}))\n"
    )
    out = subprocess.check_output(
        ["docker", "compose", "-p", project, "exec", "-T", "data_processor", "python", "-c", script],
        cwd=ROOT, text=True, timeout=180,
    )
    return json.loads(out)


def _e4_spark_verify_and_query(
    project: str,
    target_day: str,
    windows: Sequence[Tuple[str, str]],
) -> Dict[str, Any]:
    windows_json = json.dumps(list(windows))
    spark_script = f"""
import datetime as dt, json, sys, time
sys.path.insert(0, "/opt/app")
from pyspark.sql import SparkSession, functions as F
from common.catalog import load_catalog
from common.transforms import bronze_rows, bronze_schema, catalog_frame

t_boot = time.perf_counter()
spark = (
    SparkSession.builder
    .appName("a07-e4-bench")
    .config("spark.sql.session.timeZone", "UTC")
    .getOrCreate()
)
spark.sparkContext.setLogLevel("WARN")
jvm_init_ms = round((time.perf_counter() - t_boot) * 1000.0, 2)

target_day = {target_day!r}
windows = json.loads({windows_json!r})
catalog = load_catalog()
tz = catalog["topology"]["timezone"]

# 1. Dem Kafka iot.sensor.raw theo ngay UTC (dong bo logic date voi bronze_rows Q1)
kafka_df = (
    spark.read.format("kafka")
    .option("kafka.bootstrap.servers", "kafka:9092")
    .option("subscribe", "iot.sensor.raw")
    .option("startingOffsets", "earliest")
    .option("endingOffsets", "latest")
    .load()
)
k_bronze = bronze_rows(kafka_df, catalog_frame(spark, catalog), tz)
k_counts = k_bronze.groupBy("date", "quality").count().collect()
kafka_by_day = {{}}
kafka_day_total = 0
kafka_day_valid = 0
kafka_day_invalid = 0
kafka_all_total = 0
for row in k_counts:
    d = str(row["date"])
    q = str(row["quality"])
    c = int(row["count"])
    kafka_all_total += c
    cur = kafka_by_day.setdefault(d, {{"valid": 0, "invalid": 0, "total": 0}})
    cur["total"] += c
    if q == "valid":
        cur["valid"] += c
    else:
        cur["invalid"] += c
    if d == target_day:
        kafka_day_total += c
        if q == "valid":
            kafka_day_valid += c
        else:
            kafka_day_invalid += c

# 2. Dem HDFS bronze & silver ngay target_day
b_schema = bronze_schema(spark, catalog)
bronze_day = spark.read.schema(b_schema).parquet(f"hdfs://namenode:8020/iot/bronze/sensor_readings/date={{target_day}}")
bronze_q = bronze_day.groupBy("quality").count().collect()
bronze_valid = sum(int(r["count"]) for r in bronze_q if r["quality"] == "valid")
bronze_invalid = sum(int(r["count"]) for r in bronze_q if r["quality"] != "valid")
bronze_distinct_valid_ids = bronze_day.filter(F.col("quality") == "valid").select("message_id").distinct().count()

silver_root = spark.read.parquet("hdfs://namenode:8020/iot/silver/sensor_readings")
silver_day = silver_root.filter(F.col("date") == target_day)
silver_rows = silver_day.count()
silver_distinct_ids = silver_day.select("message_id").distinct().count()

# 3. Spark SQL tren silver: 20 cua so x 1h (gh01 / z1 / temperature) - pass1 (cold) vs pass2 (warm)
def run_windows():
    out = []
    for s_iso, e_iso in windows:
        t0 = time.perf_counter()
        rows = (
            silver_root
            .filter(
                (F.col("date") == target_day)
                & (F.col("greenhouse_id") == "gh01")
                & (F.col("zone_id") == "z1")
                & (F.col("sensor_type") == "temperature")
                & (F.to_timestamp("event_time") >= F.lit(s_iso).cast("timestamp"))
                & (F.to_timestamp("event_time") < F.lit(e_iso).cast("timestamp"))
            )
            .collect()
        )
        out.append({{
            "from": s_iso,
            "to": e_iso,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "rows": len(rows),
        }})
    return out

pass1 = run_windows()
pass2 = run_windows()

payload = {{
    "jvm_init_ms": jvm_init_ms,
    "kafka_total_messages": kafka_all_total,
    "kafka_day_total": kafka_day_total,
    "kafka_day_valid": kafka_day_valid,
    "kafka_day_invalid": kafka_day_invalid,
    "kafka_by_day": dict(sorted(kafka_by_day.items())),
    "bronze_day_rows": bronze_valid + bronze_invalid,
    "bronze_day_valid": bronze_valid,
    "bronze_day_invalid": bronze_invalid,
    "bronze_day_distinct_valid_ids": bronze_distinct_valid_ids,
    "silver_day_rows": silver_rows,
    "silver_day_distinct_ids": silver_distinct_ids,
    "spark_sql_pass1": pass1,
    "spark_sql_pass2": pass2,
}}
print("__E4_SPARK_START__")
print(json.dumps(payload))
print("__E4_SPARK_END__")
"""
    cmd = [
        "docker", "compose", "-p", project,
        "run", "--rm", "--no-deps", "--entrypoint", "bash", "spark_batch",
        "-lc", "cat >/tmp/e4_bench.py && /opt/spark/bin/spark-submit --master local[2] --driver-memory 1g /tmp/e4_bench.py",
    ]
    proc = subprocess.run(cmd, cwd=ROOT, input=spark_script, text=True, capture_output=True, timeout=600, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Spark E4 script lỗi ({proc.returncode}): {proc.stderr[-1500:]}")
    m = re.search(r"__E4_SPARK_START__\s*(.*?)\s*__E4_SPARK_END__", proc.stdout, flags=re.S)
    if not m:
        raise RuntimeError("Không tìm thấy marker JSON từ Spark E4 script")
    return json.loads(m.group(1))


def wait_batch_lock_free(timeout_s: float = 120.0) -> Optional[Dict[str, Any]]:
    def check() -> Optional[Dict[str, Any]]:
        st = batch_status_snapshot()
        if st and ((st.get("lock") or {}).get("holder") is None):
            return st
        return None

    return wait_for("batch.lock trống trước khi chạy E4 Spark", check, timeout_s=timeout_s, interval_s=5.0)


def run_e4(
    out_dir: Path,
    run_id: str,
    target_day: str,
    project: str,
    core_url: str,
) -> Dict[str, Any]:
    require_da_cnpm_running()
    windows = [
        (f"{target_day}T{h:02d}:00:00Z", f"{target_day}T{h + 1:02d}:00:00Z")
        for h in range(20)
    ]

    # 1. Đo API /readings TRƯỚC mọi truy vấn Cassandra khác để giữ nguyên trạng thái cold/warm cache.
    api_pass1 = [
        {**fetch_all_readings_pages(core_url, "gh01", "z1", "temperature", s, e), "from": s, "to": e}
        for s, e in windows
    ]
    api_pass2 = [
        {**fetch_all_readings_pages(core_url, "gh01", "z1", "temperature", s, e), "from": s, "to": e}
        for s, e in windows
    ]

    # 2. Thu thập số liệu dung lượng (HDFS, Kafka, Cassandra) chỉ đọc.
    manifest_raw = subprocess.check_output(
        ["docker", "compose", "-p", project, "exec", "-T", "namenode",
         "hdfs", "dfs", "-cat", f"/iot/silver/_manifests/sensor_readings/date={target_day}.json"],
        cwd=ROOT, text=True, timeout=60,
    )
    silver_manifest = json.loads(manifest_raw)

    hdfs_du_raw = subprocess.check_output(
        ["docker", "compose", "-p", project, "exec", "-T", "namenode",
         "hdfs", "dfs", "-du", "-s",
         f"/iot/bronze/sensor_readings/date={target_day}",
         f"/iot/silver/sensor_readings/date={target_day}"],
        cwd=ROOT, text=True, timeout=60,
    )
    hdfs_du = parse_hdfs_du(hdfs_du_raw)

    kafka_dirs_all = subprocess.check_output(
        ["docker", "compose", "-p", project, "exec", "-T", "kafka",
         "/opt/kafka/bin/kafka-log-dirs.sh", "--bootstrap-server", "kafka:9092", "--describe"],
        cwd=ROOT, text=True, timeout=60,
    )
    kafka_dirs = parse_kafka_log_dirs(kafka_dirs_all)
    kafka_raw_bytes = kafka_dirs["by_topic_bytes"].get("iot.sensor.raw", 0)

    k_earliest = subprocess.check_output(
        ["docker", "compose", "-p", project, "exec", "-T", "kafka",
         "/opt/kafka/bin/kafka-get-offsets.sh", "--bootstrap-server", "kafka:9092",
         "--topic", "iot.sensor.raw", "--time", "-2"],
        cwd=ROOT, text=True, timeout=30,
    )
    k_latest = subprocess.check_output(
        ["docker", "compose", "-p", project, "exec", "-T", "kafka",
         "/opt/kafka/bin/kafka-get-offsets.sh", "--bootstrap-server", "kafka:9092",
         "--topic", "iot.sensor.raw", "--time", "-1"],
        cwd=ROOT, text=True, timeout=30,
    )

    def _sum_offsets(text: str) -> int:
        tot = 0
        for line in text.splitlines():
            parts = line.strip().split(":")
            if len(parts) == 3 and parts[2].isdigit():
                tot += int(parts[2])
        return tot

    kafka_total_retained = _sum_offsets(k_latest) - _sum_offsets(k_earliest)

    cass_tablestats_raw = subprocess.check_output(
        ["docker", "compose", "-p", project, "exec", "-T", "cassandra",
         "nodetool", "tablestats", "iot.sensor_readings"],
        cwd=ROOT, text=True, timeout=60,
    )
    cass_tablestats = parse_nodetool_tablestats(cass_tablestats_raw)
    cass_counts = _e4_cassandra_counts_in_container(project, target_day)

    # 3. Spark đối chiếu Kafka/bronze/silver và benchmark 20 cửa sổ Silver.
    wait_batch_lock_free(timeout_s=120.0)
    spark_res = _e4_spark_verify_and_query(project, target_day, windows)

    bronze_logical = (hdfs_du.get(f"/iot/bronze/sensor_readings/date={target_day}") or {}).get("logical_bytes")
    silver_logical = (hdfs_du.get(f"/iot/silver/sensor_readings/date={target_day}") or {}).get("logical_bytes")
    bronze_rows = spark_res["bronze_day_rows"]
    silver_rows = spark_res["silver_day_rows"]
    cass_live = cass_tablestats.get("space_used_live_bytes")
    cass_all_rows = cass_counts["rows_total_all_days"]

    api_p1_lat = [r["latency_ms"] for r in api_pass1]
    api_p2_lat = [r["latency_ms"] for r in api_pass2]
    sp_p1_lat = [r["latency_ms"] for r in spark_res["spark_sql_pass1"]]
    sp_p2_lat = [r["latency_ms"] for r in spark_res["spark_sql_pass2"]]

    payload = {
        "schema_version": 1,
        "experiment": "E4",
        "run_id": run_id,
        "commit": git_commit(),
        "project": project,
        "target_utc_day": target_day,
        "filter": {"greenhouse_id": "gh01", "zone_id": "z1", "sensor_type": "temperature", "windows": 20, "window_hours": 1},
        "storage": {
            "kafka": {
                "raw_topic": "iot.sensor.raw",
                "raw_topic_bytes": kafka_raw_bytes,
                "raw_topic_retained_messages": kafka_total_retained,
                "bytes_per_record": bytes_per_record(kafka_raw_bytes, kafka_total_retained),
                "day_total_messages": spark_res["kafka_day_total"],
                "day_valid_messages": spark_res["kafka_day_valid"],
                "day_invalid_messages": spark_res["kafka_day_invalid"],
                "all_topics_bytes_by_topic": kafka_dirs["by_topic_bytes"],
                "all_topics_total_bytes": kafka_dirs["total_bytes"],
            },
            "hdfs_bronze": {
                "path": f"/iot/bronze/sensor_readings/date={target_day}",
                "logical_bytes": bronze_logical,
                "rows": bronze_rows,
                "valid_rows": spark_res["bronze_day_valid"],
                "invalid_rows": spark_res["bronze_day_invalid"],
                "distinct_valid_message_ids": spark_res["bronze_day_distinct_valid_ids"],
                "bytes_per_record": bytes_per_record(bronze_logical, bronze_rows),
                "manifest_quality": (silver_manifest.get("bronze") or {}).get("quality"),
            },
            "hdfs_silver": {
                "path": f"/iot/silver/sensor_readings/date={target_day}",
                "logical_bytes": silver_logical,
                "manifest_bytes": (silver_manifest.get("silver") or {}).get("bytes"),
                "rows": silver_rows,
                "distinct_message_ids": spark_res["silver_day_distinct_ids"],
                "dedup_removed": (silver_manifest.get("dedup") or {}).get("removed"),
                "bytes_per_record": bytes_per_record(silver_logical, silver_rows),
            },
            "cassandra": {
                "table": "iot.sensor_readings",
                "tablestats": cass_tablestats,
                "rows_total_all_days": cass_all_rows,
                "rows_by_day": cass_counts["rows_by_day"],
                "day_rows": cass_counts["target_day_rows"],
                "day_by_gh": cass_counts["target_day_by_gh"],
                "day_by_scope": cass_counts["target_day_by_scope"],
                "bytes_per_record_all_days": bytes_per_record(cass_live, cass_all_rows),
            },
            "diff_explanation": {
                "kafka_day_total_vs_bronze_rows": spark_res["kafka_day_total"] - bronze_rows,
                "bronze_valid_vs_silver_rows": spark_res["bronze_day_valid"] - silver_rows,
                "silver_rows_vs_cassandra_day_rows": silver_rows - cass_counts["target_day_rows"],
            },
            "kafka_by_day": spark_res["kafka_by_day"],
        },
        "query_latency": {
            "api_readings": {
                "cold_first_query_ms": api_p1_lat[0] if api_p1_lat else None,
                "pass1_summary_ms": summarize_series(api_p1_lat),
                "warm_pass2_summary_ms": summarize_series(api_p2_lat),
                "pass1_windows": api_pass1,
                "pass2_windows": api_pass2,
            },
            "spark_sql_silver": {
                "jvm_init_ms": spark_res["jvm_init_ms"],
                "cold_first_query_ms": sp_p1_lat[0] if sp_p1_lat else None,
                "pass1_summary_ms": summarize_series(sp_p1_lat),
                "warm_pass2_summary_ms": summarize_series(sp_p2_lat),
                "pass1_windows": spark_res["spark_sql_pass1"],
                "pass2_windows": spark_res["spark_sql_pass2"],
            },
            "row_count_match": all(
                a["rows"] == b["rows"]
                for a, b in zip(api_pass1, spark_res["spark_sql_pass1"])
            ),
        },
        "volumes": project_volumes(project),
    }
    write_json(out_dir / "E4.json", payload)

    csv_rows = []
    for idx, (ap1, ap2, sp1, sp2) in enumerate(
        zip(api_pass1, api_pass2, spark_res["spark_sql_pass1"], spark_res["spark_sql_pass2"])
    ):
        csv_rows.append({
            "window_index": idx + 1,
            "from": ap1["from"],
            "to": ap1["to"],
            "api_rows": ap1["rows"],
            "spark_rows": sp1["rows"],
            "api_pass1_ms": ap1["latency_ms"],
            "api_pass2_ms": ap2["latency_ms"],
            "spark_pass1_ms": sp1["latency_ms"],
            "spark_pass2_ms": sp2["latency_ms"],
        })
    write_csv(
        out_dir / "E4_queries.csv",
        (
            "window_index", "from", "to", "api_rows", "spark_rows",
            "api_pass1_ms", "api_pass2_ms", "spark_pass1_ms", "spark_pass2_ms",
        ),
        csv_rows,
    )
    return payload


def update_manifest(out_dir: Path, run_id: str, results: Mapping[str, Any]) -> Dict[str, Any]:
    manifest_path = out_dir / "manifest.json"
    existing: Dict[str, Any] = {}
    if manifest_path.exists():
        try:
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing = {}

    experiments = dict(existing.get("experiments") or {})
    for key, payload in results.items():
        if key == "E1":
            experiments["E1"] = payload.get("summary")
        elif key == "E2":
            experiments["E2"] = [
                {
                    "trigger_interval": r.get("trigger_interval"),
                    "e2e_p50_ms": (r.get("pipeline_metrics") or {}).get("p50_latency_ms"),
                    "e2e_p95_ms": (r.get("pipeline_metrics") or {}).get("p95_latency_ms"),
                    "served_unique_ms": (r.get("latest_poll") or {}).get("served_minus_event_unique_ms"),
                }
                for r in (payload.get("runs") or [])
            ]
        elif key == "E3":
            experiments["E3"] = [
                {
                    "spark_master": r.get("spark_master"),
                    "kafka_ingress_rate_s": r.get("kafka_ingress_rate_s"),
                    "processing_rate_mean": ((r.get("pipeline_metrics") or {}).get("processing_rate_1m") or {}).get("mean"),
                    "stable": r.get("stable"),
                }
                for r in (payload.get("runs") or [])
            ]
        elif key == "E4":
            experiments["E4"] = {
                "target_utc_day": payload.get("target_utc_day"),
                "row_count_match": (payload.get("query_latency") or {}).get("row_count_match"),
            }

    seen_vols: Dict[str, str] = {
        v["name"]: v.get("size", "unknown")
        for v in (existing.get("bench_volumes") or [])
        if isinstance(v, Mapping) and v.get("name")
    }
    for key, payload in results.items():
        if key in ("E1", "E2", "E3"):
            for v in (payload.get("volumes") or []):
                if isinstance(v, Mapping) and v.get("name"):
                    seen_vols[v["name"]] = v.get("size", "unknown")

    meminfo = parse_meminfo_bytes()
    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "commit": git_commit(),
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "host": {
            "nproc": os.cpu_count(),
            "mem_total_bytes": meminfo.get("MemTotal"),
        },
        "experiments": experiments,
        "bench_volumes": [{"name": k, "size": v} for k, v in sorted(seen_vols.items())],
    }
    write_json(manifest_path, manifest)
    return manifest


def parse_experiments(value: str) -> List[str]:
    tokens = [t.strip().upper() for t in value.split(",") if t.strip()]
    if tokens == ["ALL"]:
        return ["E1", "E2", "E3", "E4"]
    valid = {"E1", "E2", "E3", "E4"}
    for t in tokens:
        if t not in valid:
            raise ValueError(f"Experiment không hợp lệ: {t}")
    return tokens


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", default="ALL", help="E1, E2, E3, E4, danh sách phẩy hoặc ALL")
    parser.add_argument("--run-id", default=new_run_id())
    parser.add_argument("--no-build", action="store_true")
    parser.add_argument("--core-url", default="http://127.0.0.1:8001")
    parser.add_argument("--e1-warmup-s", type=float, default=120.0)
    parser.add_argument("--e1-measure-s", type=float, default=300.0)
    parser.add_argument("--e1-max-s", type=float, default=900.0)
    parser.add_argument("--e1-steps", default="", help="Phân tách bằng dấu phẩy: label:target:gh:z:scale")
    parser.add_argument("--e2-warmup-s", type=float, default=90.0)
    parser.add_argument("--e2-measure-s", type=float, default=600.0)
    parser.add_argument("--e2-intervals", default="1,5,10")
    parser.add_argument("--e3-warmup-s", type=float, default=120.0)
    parser.add_argument("--e3-measure-s", type=float, default=300.0)
    parser.add_argument("--e3-step", default="15:6:4", help="gh:zones:time_scale cho E3 (mặc định 15:6:4 ≈498 msg/s)")
    parser.add_argument("--e4-date", default="2026-12-06")
    parser.add_argument("--e4-project", default="da_cnpm_242")
    args = parser.parse_args()

    exps = parse_experiments(args.experiment)
    out_dir = ROOT / "artifacts" / "bench" / args.run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    catalog = load_sensor_catalog()

    e1_steps = (
        [parse_e1_step_spec(item, catalog) for item in args.e1_steps.split(",") if item.strip()]
        if args.e1_steps
        else default_e1_steps(catalog)
    )
    e2_intervals = [int(x.strip()) for x in args.e2_intervals.split(",") if x.strip()]
    e3_spec = parse_e1_step_spec(args.e3_step, catalog)

    results: Dict[str, Any] = {}
    for exp in exps:
        if exp == "E4":
            results["E4"] = run_e4(out_dir, args.run_id, args.e4_date, args.e4_project, args.core_url)
        elif exp == "E1":
            results["E1"] = run_e1(
                out_dir, args.run_id, e1_steps,
                args.e1_warmup_s, args.e1_measure_s, args.e1_max_s, args.no_build,
            )
        elif exp == "E2":
            results["E2"] = run_e2(
                out_dir, args.run_id, e2_intervals,
                args.e2_warmup_s, args.e2_measure_s, args.no_build,
            )
        elif exp == "E3":
            results["E3"] = run_e3(
                out_dir, args.run_id, e3_spec,
                args.e3_warmup_s, args.e3_measure_s, args.no_build,
            )

    manifest = update_manifest(out_dir, args.run_id, results)
    print(json.dumps({
        "run_id": args.run_id,
        "output_dir": str(out_dir.relative_to(ROOT)),
        "experiments": manifest["experiments"],
    }, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
