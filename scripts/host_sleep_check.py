#!/usr/bin/env python3
"""Kiểm tra hành vi Spark khi host ngủ (tái hiện bằng `docker pause` 10 phút rồi `unpause` 5 phút).

Chạy trên project cô lập `greenhouse-bench-<run_id>`, không chạm `da_cnpm_242`, giữ volume.
Lưu kết quả + trích đoạn log vào `artifacts/a07/<run_id>/host-sleep.json`.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.a07_harness import IsolatedProject, new_run_id, write_json  # noqa: E402
from scripts.fault_matrix import (  # noqa: E402
    FAULT_SERVICES,
    container_inspect,
    git_commit,
    http_get_json,
    utc_now_iso,
    wait_steady_baseline,
)

ERROR_KEYWORDS = (
    "TimeoutException",
    "StreamingQueryException",
    "OffsetOutOfRange",
    "listOffsets",
    "KafkaException",
    "ERROR ",
    "Exception",
    "Traceback",
)


def extract_error_lines(logs: str, max_lines: int = 120) -> List[str]:
    hits = [line for line in logs.splitlines() if any(k in line for k in ERROR_KEYWORDS)]
    if len(hits) <= max_lines:
        return hits
    half = max_lines // 2
    return hits[:half] + ["... (truncated) ..."] + hits[-half:]


def observe_service(
    project: IsolatedProject,
    core_url: str,
    service: str,
    pause_s: float,
    observe_s: float,
) -> Dict[str, Any]:
    """Pause `service` trong `pause_s` giây, unpause rồi theo dõi `observe_s` giây."""
    before_inspect = container_inspect(project, service)
    _, before_metrics = http_get_json(core_url, "/api/bigdata/pipeline/metrics")
    before_total = before_metrics.get("total_ingested") if isinstance(before_metrics, dict) else None
    before_metrics_started = before_metrics.get("started_at") if isinstance(before_metrics, dict) else None
    before_logs_len = len(project.logs([service]).splitlines())

    paused_at = utc_now_iso()
    project.run("pause", service, timeout=30)
    time.sleep(pause_s)
    unpaused_at = utc_now_iso()
    project.run("unpause", service, timeout=30)

    timeline: List[Dict[str, Any]] = []
    restarted = False
    counter_reset = False
    t0 = time.monotonic()
    while True:
        elapsed = round(time.monotonic() - t0, 2)
        insp = container_inspect(project, service)
        if insp["restart_count"] > before_inspect["restart_count"] or insp["id"] != before_inspect["id"]:
            restarted = True
        st, metrics = http_get_json(core_url, "/api/bigdata/pipeline/metrics")
        cur_total = metrics.get("total_ingested") if st == 200 and isinstance(metrics, dict) else None
        cur_started = metrics.get("started_at") if st == 200 and isinstance(metrics, dict) else None
        if service == "spark_streaming" and (
            (before_total and cur_total is not None and cur_total < before_total)
            or (before_metrics_started and cur_started and cur_started != before_metrics_started)
        ):
            counter_reset = True
        queries = {}
        if st == 200 and isinstance(metrics, dict):
            for q in metrics.get("queries") or []:
                if q.get("name"):
                    queries[q["name"]] = {
                        "batch_id": q.get("batch_id"),
                        "offsets_behind": q.get("offsets_behind"),
                        "last_progress_at": q.get("last_progress_at"),
                    }
        timeline.append({
            "elapsed_s": elapsed,
            "restart_count": insp["restart_count"],
            "status": insp["status"],
            "oom_killed": insp["oom_killed"],
            "metrics_http": st,
            "metrics_status": metrics.get("status") if isinstance(metrics, dict) else None,
            "metrics_started_at": cur_started,
            "total_ingested": cur_total,
            "queries": queries,
        })
        if time.monotonic() - t0 >= observe_s:
            break
        time.sleep(min(10.0, max(0.0, observe_s - (time.monotonic() - t0))))

    all_logs = project.logs([service])
    new_lines = all_logs.splitlines()[before_logs_len:]
    new_log_text = "\n".join(new_lines)
    error_lines = extract_error_lines(new_log_text)
    query_died = any(
        k in new_log_text
        for k in ("StreamingQueryException", "TimeoutException", "Terminating", "stopped with error", "listOffsets")
    )
    reproduced = restarted or counter_reset or query_died

    return {
        "service": service,
        "paused_at": paused_at,
        "unpaused_at": unpaused_at,
        "pause_s": pause_s,
        "observe_s": observe_s,
        "before": {
            "restart_count": before_inspect["restart_count"],
            "total_ingested": before_total,
            "metrics": before_metrics,
        },
        "restarted": restarted,
        "counter_reset_to_zero": counter_reset,
        "query_died_in_logs": query_died,
        "reproduced": reproduced,
        "error_lines": error_lines,
        "log_head": new_lines[:60],
        "log_tail": new_lines[-60:],
        "timeline": timeline,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", default=new_run_id())
    parser.add_argument("--pause-s", type=float, default=600.0)
    parser.add_argument("--observe-s", type=float, default=300.0)
    parser.add_argument("--streaming-master", default=None, help="ví dụ local[4,4]")
    parser.add_argument("--bronze-master", default=None, help="ví dụ local[2,4]")
    parser.add_argument("--no-build", action="store_true")
    parser.add_argument("--keep-running", action="store_true")
    args = parser.parse_args()

    commit = git_commit()
    out_dir = ROOT / "artifacts" / "a07" / args.run_id
    out_dir.mkdir(parents=True, exist_ok=True)

    overlays = [ROOT / "infra" / "compose" / "test-isolated.yaml"]
    if args.streaming_master or args.bronze_master:
        overlay_lines = ["services:"]
        if args.streaming_master:
            overlay_lines.extend([
                "  spark_streaming:",
                f'    command: ["/opt/spark/bin/spark-submit", "--master", "{args.streaming_master}", '
                '"--driver-memory", "1536m", "/opt/app/streaming/stream_processor.py"]',
            ])
        if args.bronze_master:
            overlay_lines.extend([
                "  spark_bronze:",
                f'    command: ["/opt/spark/bin/spark-submit", "--master", "{args.bronze_master}", '
                '"--driver-memory", "1g", "/opt/app/streaming/bronze_stream.py"]',
            ])
        overlay_path = out_dir / "spark-master-overlay.yaml"
        overlay_path.write_text("\n".join(overlay_lines) + "\n", encoding="utf-8")
        overlays.append(overlay_path)

    project = IsolatedProject(
        "bench",
        run_id=args.run_id,
        overlays=overlays,
        profiles=("bigdata", "pipeline"),
        env_overrides={"SIM_PROFILE": "demo", "SIM_FAULTS": "off", "SIM_SEED": "42"},
        keep_running=args.keep_running,
    )
    with project:
        if not args.no_build:
            project.run("build", *FAULT_SERVICES, capture=False, timeout=1800)
        project.up(FAULT_SERVICES, build=False, wait_timeout_s=300)
        core_url = "http://" + project.port("data_processor", 8000)
        wait_steady_baseline(project, core_url)
        # Chờ thêm 30 s để các bộ đếm total_* tích lũy rõ ràng trước khi pause
        time.sleep(30)

        print(f"\n=== Pause spark_streaming {args.pause_s:g}s ===", flush=True)
        res_streaming = observe_service(project, core_url, "spark_streaming", args.pause_s, args.observe_s)
        print(f"spark_streaming reproduced={res_streaming['reproduced']}", flush=True)

        wait_steady_baseline(project, core_url)
        print(f"\n=== Pause spark_bronze {args.pause_s:g}s ===", flush=True)
        res_bronze = observe_service(project, core_url, "spark_bronze", args.pause_s, args.observe_s)
        print(f"spark_bronze reproduced={res_bronze['reproduced']}", flush=True)

        volumes = project.list_volumes()

    reproduced_any = res_streaming["reproduced"] or res_bronze["reproduced"]
    report = {
        "schema_version": 1,
        "run_id": args.run_id,
        "project": project.project,
        "commit": commit,
        "master_override": {"spark_streaming": args.streaming_master, "spark_bronze": args.bronze_master},
        "reproduced": reproduced_any,
        "verdict": "REPRODUCED" if reproduced_any else "NOT_RUN: không tái hiện bằng docker pause",
        "spark_streaming": res_streaming,
        "spark_bronze": res_bronze,
        "volumes": volumes,
    }
    dest = out_dir / "host-sleep.json"
    write_json(dest, report)
    print(json.dumps({
        "output": str(dest.relative_to(ROOT)),
        "verdict": report["verdict"],
        "spark_streaming_reproduced": res_streaming["reproduced"],
        "spark_bronze_reproduced": res_bronze["reproduced"],
        "volumes": volumes,
    }, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
