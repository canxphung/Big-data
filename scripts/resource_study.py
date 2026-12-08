#!/usr/bin/env python3
"""Đo tài nguyên Giai đoạn 3 (A01-07):
- `--mode idle`: dựng project cô lập `greenhouse-bench-<run_id>` đủ service như stack chính trừ simulator, đo 10 phút.
- `--mode demo`: đo stack chính `da_cnpm_242` 30 phút (chỉ đọc) + poll `/api/bigdata/pipeline/metrics` mỗi 10 s.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.a07_harness import (  # noqa: E402
    IsolatedProject,
    lag_slope,
    new_run_id,
    p95_trend,
    summarize_series,
    write_json,
)

IDLE_SERVICES = (
    "web",
    "api_gateway",
    "data_processor",
    "user_auth_service",
    "redis",
    "mongodb",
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
    "spark_batch",
)

IDLE_LONG_LIVED = tuple(s for s in IDLE_SERVICES if not s.endswith("_init"))


def project_service_limits_and_restarts(project: str) -> Dict[str, Dict[str, Any]]:
    ids = subprocess.check_output(
        ["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={project}", "-q"],
        text=True,
    ).splitlines()
    if not ids:
        return {}
    inspected = json.loads(subprocess.check_output(["docker", "inspect", *ids], text=True))
    out: Dict[str, Dict[str, Any]] = {}
    for item in inspected:
        labels = (item.get("Config") or {}).get("Labels") or {}
        service = labels.get("com.docker.compose.service") or item.get("Name", "").lstrip("/")
        limit_bytes = int((item.get("HostConfig") or {}).get("Memory") or 0)
        state = item.get("State") or {}
        out[service] = {
            "memory_limit_bytes": limit_bytes if limit_bytes > 0 else None,
            "restart_count": int(item.get("RestartCount") or 0),
            "oom_killed": bool(state.get("OOMKilled", False)),
            "status": state.get("Status"),
        }
    return out


def project_volumes(project: str) -> List[Dict[str, Any]]:
    prefix = f"{project}_"
    df_proc = subprocess.run(
        ["docker", "system", "df", "-v", "--format", "{{json .}}"],
        text=True, capture_output=True, check=False, timeout=60,
    )
    vols: List[Dict[str, Any]] = []
    if df_proc.returncode == 0 and df_proc.stdout.strip():
        data = json.loads(df_proc.stdout)
        for v in data.get("Volumes") or []:
            name = v.get("Name") or ""
            if name.startswith(prefix):
                vols.append({"name": name, "size": v.get("Size") or "unknown"})
    return sorted(vols, key=lambda item: item["name"])


def poll_pipeline_metrics(base_url: str, duration_s: float, interval_s: float = 10.0) -> List[Dict[str, Any]]:
    started = time.monotonic()
    samples: List[Dict[str, Any]] = []
    while True:
        elapsed = round(time.monotonic() - started, 2)
        req = urllib.request.Request(base_url.rstrip("/") + "/api/bigdata/pipeline/metrics", method="GET")
        row: Dict[str, Any] = {"elapsed_s": elapsed, "http_status": 0}
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                row["http_status"] = resp.status
                body = json.loads(resp.read().decode())
                row.update({
                    "status": body.get("status"),
                    "ingest_rate_1m": body.get("ingest_rate_1m"),
                    "processing_rate_1m": body.get("processing_rate_1m"),
                    "p50_latency_ms": body.get("p50_latency_ms"),
                    "p95_latency_ms": body.get("p95_latency_ms"),
                    "p95_ingest_latency_ms": body.get("p95_ingest_latency_ms"),
                    "spark_lag_events": body.get("spark_lag_events"),
                    "queries": {
                        q["name"]: {
                            "offsets_behind": q.get("offsets_behind"),
                            "input_rate_1m": q.get("input_rate_1m"),
                            "batch_duration_ms": q.get("batch_duration_ms"),
                        }
                        for q in (body.get("queries") or [])
                        if q.get("name")
                    },
                })
        except urllib.error.HTTPError as err:
            row["http_status"] = err.code
        except (OSError, json.JSONDecodeError) as exc:
            row["error"] = str(exc)
        samples.append(row)
        now_elapsed = time.monotonic() - started
        if now_elapsed >= duration_s:
            break
        time.sleep(min(interval_s, max(0.0, duration_s - now_elapsed)))
    return samples


def summarize_metrics_samples(samples: List[Dict[str, Any]]) -> Dict[str, Any]:
    ok = [s for s in samples if s.get("http_status") == 200]
    query_names = sorted({q for s in ok for q in (s.get("queries") or {})})
    query_lag_slopes: Dict[str, Optional[float]] = {}
    query_lag_max: Dict[str, Optional[int]] = {}
    for qname in query_names:
        pts: List[Tuple[float, float]] = []
        lags: List[int] = []
        for s in ok:
            lag = ((s.get("queries") or {}).get(qname) or {}).get("offsets_behind")
            if lag is not None:
                pts.append((float(s["elapsed_s"]), float(lag)))
                lags.append(int(lag))
        s_val = lag_slope(pts)
        query_lag_slopes[qname] = round(s_val, 6) if s_val is not None else None
        query_lag_max[qname] = max(lags) if lags else None

    p95_pts = [
        (float(s["elapsed_s"]), float(s["p95_latency_ms"]))
        for s in ok
        if s.get("p95_latency_ms") is not None
    ]
    return {
        "samples_total": len(samples),
        "samples_200": len(ok),
        "ingest_rate_1m": summarize_series([s.get("ingest_rate_1m") for s in ok]),
        "processing_rate_1m": summarize_series([s.get("processing_rate_1m") for s in ok]),
        "p50_latency_ms": summarize_series([s.get("p50_latency_ms") for s in ok]),
        "p95_latency_ms": summarize_series([s.get("p95_latency_ms") for s in ok]),
        "p95_ingest_latency_ms": summarize_series([s.get("p95_ingest_latency_ms") for s in ok]),
        "p95_trend": p95_trend(p95_pts),
        "query_lag_slopes_s": query_lag_slopes,
        "query_lag_max": query_lag_max,
    }


def enrich_service_table(resource_summary: Dict[str, Any], limits: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows = []
    for svc, stats in sorted((resource_summary.get("services") or {}).items()):
        lim = limits.get(svc) or {}
        mem_limit = lim.get("memory_limit_bytes")
        mem_max = stats["memory_bytes_max"]
        pct_of_limit = round((mem_max / mem_limit) * 100.0, 2) if mem_limit else None
        rows.append({
            "service": svc,
            "samples": stats["samples"],
            "cpu_percent_avg": round(stats["cpu_percent_avg"], 3),
            "cpu_percent_max": round(stats["cpu_percent_max"], 3),
            "memory_bytes_avg": stats["memory_bytes_avg"],
            "memory_bytes_max": mem_max,
            "memory_limit_bytes": mem_limit,
            "peak_percent_of_limit": pct_of_limit,
            "over_80_percent": pct_of_limit is not None and pct_of_limit > 80.0,
            "rw_bytes_last": stats["rw_bytes_last"],
            "restart_count": lim.get("restart_count"),
            "oom_killed": lim.get("oom_killed"),
        })
    return rows


def run_measure_resources(project: str, label: str, duration_s: float, interval_s: float, raw_out: Path) -> Dict[str, Any]:
    subprocess.run(
        [
            "python3", "scripts/measure_resources.py",
            "--project", project,
            "--label", label,
            "--duration", str(duration_s),
            "--interval", str(interval_s),
            "--output", str(raw_out),
        ],
        cwd=ROOT,
        check=True,
        timeout=int(duration_s) + 180,
    )
    return json.loads(raw_out.read_text(encoding="utf-8"))


def batch_status_snapshot() -> Optional[Dict[str, Any]]:
    proc = subprocess.run(
        ["docker", "compose", "-f", "compose.yaml", "--profile", "pipeline",
         "run", "--rm", "--no-deps", "spark_batch", "python3", "/opt/app/batch/scheduler.py", "status"],
        cwd=ROOT, text=True, capture_output=True, timeout=60, check=False,
    )
    if proc.returncode != 0:
        return None
    start = proc.stdout.find("{")
    return json.loads(proc.stdout[start:]) if start != -1 else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["idle", "demo"], required=True)
    parser.add_argument("--run-id", default=new_run_id())
    parser.add_argument("--duration", type=float, default=None)
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--core-url", default="http://127.0.0.1:8001")
    parser.add_argument("--no-build", action="store_true")
    args = parser.parse_args()

    out_dir = ROOT / "artifacts" / "resources" / args.run_id
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.mode == "idle":
        duration = args.duration or 600.0
        proj = IsolatedProject(
            "bench",
            run_id=f"{args.run_id}-idle",
            profiles=("bigdata", "pipeline"),
            env_overrides={"SIM_PROFILE": "demo", "SIM_FAULTS": "off"},
        )
        with proj:
            if not args.no_build:
                proj.run("build", *IDLE_SERVICES, capture=False, timeout=1800)
            proj.up(IDLE_SERVICES, build=False, wait_timeout_s=300)
            proj.wait_healthy(IDLE_LONG_LIVED, timeout_s=240)
            time.sleep(15)
            raw_path = out_dir / "idle-raw.json"
            raw = run_measure_resources(proj.project, "idle-no-simulator", duration, args.interval, raw_path)
            limits = project_service_limits_and_restarts(proj.project)
            volumes = proj.list_volumes()
        report = {
            "schema_version": 1,
            "mode": "idle",
            "run_id": args.run_id,
            "project": proj.project,
            "commit": raw.get("commit"),
            "duration_s": duration,
            "total_memory_bytes_max": raw["summary"]["total_memory_bytes_max"],
            "total_memory_bytes_p95": raw["summary"]["total_memory_bytes_p95"],
            "total_cpu_percent_avg": raw["summary"]["total_cpu_percent_avg"],
            "total_cpu_percent_max": raw["summary"]["total_cpu_percent_max"],
            "services": enrich_service_table(raw["summary"], limits),
            "volumes": volumes,
        }
        dest = out_dir / "idle-report.json"
        write_json(dest, report)
        print(json.dumps({"output": str(dest.relative_to(ROOT)), "total_memory_bytes_max": report["total_memory_bytes_max"], "volumes": volumes}, indent=2))
        return 0

    # mode == "demo" (chỉ đọc trên da_cnpm_242)
    duration = args.duration or 1800.0
    batch_before = batch_status_snapshot()
    raw_path = out_dir / "demo-raw.json"
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        fut_res = pool.submit(run_measure_resources, "da_cnpm_242", "demo-3x4", duration, args.interval, raw_path)
        fut_met = pool.submit(poll_pipeline_metrics, args.core_url, duration, 10.0)
        raw = fut_res.result()
        metrics_samples = fut_met.result()
    batch_after = batch_status_snapshot()
    limits = project_service_limits_and_restarts("da_cnpm_242")
    volumes = project_volumes("da_cnpm_242")
    metrics_summary = summarize_metrics_samples(metrics_samples)

    report = {
        "schema_version": 1,
        "mode": "demo",
        "run_id": args.run_id,
        "project": "da_cnpm_242",
        "commit": raw.get("commit"),
        "duration_s": duration,
        "batch_before": (batch_before or {}).get("last_cycle"),
        "batch_after": (batch_after or {}).get("last_cycle"),
        "total_memory_bytes_max": raw["summary"]["total_memory_bytes_max"],
        "total_memory_bytes_p95": raw["summary"]["total_memory_bytes_p95"],
        "total_cpu_percent_avg": raw["summary"]["total_cpu_percent_avg"],
        "total_cpu_percent_max": raw["summary"]["total_cpu_percent_max"],
        "services": enrich_service_table(raw["summary"], limits),
        "pipeline_metrics": metrics_summary,
        "metrics_samples_path": str((out_dir / "demo-metrics-samples.json").relative_to(ROOT)),
        "volumes": volumes,
    }
    write_json(out_dir / "demo-metrics-samples.json", metrics_samples)
    dest = out_dir / "demo-report.json"
    write_json(dest, report)
    print(json.dumps({
        "output": str(dest.relative_to(ROOT)),
        "total_memory_bytes_max": report["total_memory_bytes_max"],
        "query_lag_slopes_s": metrics_summary["query_lag_slopes_s"],
        "p50_latency_ms": metrics_summary["p50_latency_ms"],
        "p95_latency_ms": metrics_summary["p95_latency_ms"],
    }, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
