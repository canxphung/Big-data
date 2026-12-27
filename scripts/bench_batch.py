#!/usr/bin/env python3
"""E8: nhánh lô chạy lâu hơn thế nào khi lịch sử dài ra. Dữ liệu thật USCRN 5 phút (scripts/fetch_uscrn.py).

    python3 scripts/bench_batch.py --data .cache/datasets/uscrn --lake /tmp/e8lake \\
        --level m01=2024-06-01:2024-07-01 --level y1=2024-01-01:2025-01-01 --out artifacts/bench/<id>-e8

Mỗi mức chạy hai tiến trình Spark riêng, cùng cấu hình với lịch batch (`local[2]`, driver 1 GB):
1. `batch/uscrn_load.py`: file nguồn → bronze (cùng code kiểm tra bản tin với Q1), rồi B0 từng ngày → silver.
2. `batch/uscrn_daily_stats.py`: B1 từng ngày trên silver.
Mức nào có kiểm tra không đạt thì dừng cả lượt. Lake là thư mục cục bộ, nên số đo KHÔNG gồm mạng tới HDFS/R2, Kafka hay
Cassandra; nó cho biết thời gian tăng thế nào theo dữ liệu, không phải tốc độ trên VM.

`--cgroup` (tùy chọn, cgroup v1 memory đã tạo và đặt giới hạn sẵn): chạy Spark trong cgroup đó và ghi RAM ẩn danh đỉnh
(`total_rss`), số lần chạm OOM. Ví dụ giới hạn 2 GB như `spark_batch` trong compose.yaml:
    mkdir /sys/fs/cgroup/memory/e8 && echo 2G > /sys/fs/cgroup/memory/e8/memory.limit_in_bytes
"""
import argparse
import csv
import json
import os
import pathlib
import platform
import shutil
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
BATCH = ROOT / "bigdata" / "spark" / "batch"
STEP_FIELDS = ("level", "days", "readings", "bronze_rows", "bronze_mb", "bronze_files", "silver_rows", "silver_mb",
               "silver_files", "source_count_s", "bronze_s", "b0_s", "b0_day_p50_s", "b0_day_last_s", "b1_s", "b1_days",
               "b1_day_p50_s", "b1_day_last_s", "peak_anon_mb", "oom_kills", "load_wall_s", "b1_wall_s")


def parse_level(text: str) -> dict:
    name, _, span = text.partition("=")
    start, _, end = span.partition(":")
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if not name or last <= first:
        raise argparse.ArgumentTypeError(f"mức {text!r} cần dạng tên=YYYY-MM-DD:YYYY-MM-DD, ngày sau lớn hơn ngày trước")
    return {"name": name, "start": start, "end": end, "days": (last - first).days}


def median(values):
    values = sorted(values)
    n = len(values)
    if not n:
        return None
    return values[n // 2] if n % 2 else round((values[n // 2 - 1] + values[n // 2]) / 2, 2)


def tail_mean(values, share=0.1):
    """Trung bình của 10% ngày cuối: so với median thì thấy ngày sau có chậm dần khi lịch sử dài ra không."""
    last = list(values)[-max(1, int(len(values) * share)):]
    return round(sum(last) / len(last), 2)


def cgroup_stat(path: pathlib.Path, name: str) -> int:
    source = "memory.oom_control" if name == "oom_kill" else "memory.stat"
    for line in (path / source).read_text().splitlines():
        key, value = line.split()
        if key == name:
            return int(value)
    return 0


def run_step(command, env, log_path: pathlib.Path, cgroup, timeout_s: float) -> dict:
    """Chạy một spark-submit, ghi log ra file. Trả thời gian, mã thoát, RAM ẩn danh đỉnh (MB, None nếu không có cgroup)."""
    peak, stop = [0], threading.Event()

    def watch():
        while not stop.wait(0.5):
            peak[0] = max(peak[0], cgroup_stat(cgroup, "total_rss"))

    enter = (lambda: (cgroup / "cgroup.procs").write_text(str(os.getpid()))) if cgroup else None
    kills = cgroup_stat(cgroup, "oom_kill") if cgroup else 0
    watcher = threading.Thread(target=watch, daemon=True) if cgroup else None
    started = time.monotonic()
    with open(log_path, "w", encoding="utf-8") as handle:
        process = subprocess.Popen(command, env=env, stdout=handle, stderr=subprocess.STDOUT, preexec_fn=enter)
        if watcher:
            watcher.start()
        try:
            code = process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            process.kill()
            code = process.wait()
        finally:
            stop.set()
    return {"exit": code, "wall_s": round(time.monotonic() - started, 1),
            "peak_anon_mb": round(peak[0] / 2 ** 20) if cgroup else None,
            "oom_kills": cgroup_stat(cgroup, "oom_kill") - kills if cgroup else None}


def summarize(level: dict, manifest: dict, stats: dict, load: dict, b1: dict) -> dict:
    b, s, t = manifest["bronze"], manifest["silver"], manifest["timings_s"]
    b0_days = [v for _, v in sorted(s["seconds_by_date"].items())]
    b1_days = [d["duration_s"] for d in stats["days"]]
    return {
        "level": level["name"], "days": level["days"], "readings": manifest["source"]["readings"],
        "bronze_rows": b["rows"], "bronze_mb": round(b["files"]["bytes"] / 1e6, 1), "bronze_files": b["files"]["files"],
        "silver_rows": s["rows"], "silver_mb": round(s["files"]["bytes"] / 1e6, 1), "silver_files": s["files"]["files"],
        "source_count_s": t["source_count"], "bronze_s": t["bronze"], "b0_s": t["silver"],
        "b0_day_p50_s": median(b0_days), "b0_day_last_s": tail_mean(b0_days),
        "b1_s": stats["duration_s"], "b1_days": len(b1_days), "b1_day_p50_s": median(b1_days),
        "b1_day_last_s": tail_mean(b1_days),
        "peak_anon_mb": max(load["peak_anon_mb"], b1["peak_anon_mb"]) if load["peak_anon_mb"] is not None else None,
        "oom_kills": load["oom_kills"] + b1["oom_kills"] if load["oom_kills"] is not None else None,
        "load_wall_s": load["wall_s"], "b1_wall_s": b1["wall_s"]}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=pathlib.Path, default=ROOT / ".cache/datasets/uscrn")
    parser.add_argument("--lake", type=pathlib.Path, required=True, help="thư mục cục bộ cho lake của phép đo")
    parser.add_argument("--level", action="append", type=parse_level, required=True, metavar="TÊN=TỪ:ĐẾN")
    parser.add_argument("--out", type=pathlib.Path, required=True)
    parser.add_argument("--submit", default=os.environ.get("SPARK_SUBMIT", "spark-submit"))
    parser.add_argument("--master", default="local[2]")
    parser.add_argument("--driver-memory", default="1g")
    parser.add_argument("--cgroup", type=pathlib.Path)
    parser.add_argument("--timeout-s", type=float, default=4 * 3600, help="cho mỗi tiến trình Spark")
    parser.add_argument("--keep-lake", action="store_true", help="giữ lake của từng mức (mặc định xóa sau khi đo xong mức)")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "LAKE_URI": f"file://{args.lake.resolve()}", "MALLOC_ARENA_MAX": "2",
           "SENSOR_CATALOG_PATH": str(ROOT / "packages/contracts/sensor_catalog.json")}
    submit = [args.submit, "--master", args.master, "--driver-memory", args.driver_memory,
              "--conf", "spark.ui.enabled=false"]
    git = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True)
    report = {"experiment": "E8", "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "commit": git.stdout.strip(), "master": args.master, "driver_memory": args.driver_memory,
              "memory_limit_bytes": int((args.cgroup / "memory.limit_in_bytes").read_text()) if args.cgroup else None,
              "host": {"cpus": os.cpu_count(), "platform": platform.platform()}, "steps": []}
    seen = set()
    for number, level in enumerate(args.level, 1):
        run_id = f"e8-{number}-{level['name']}"
        root = args.lake / "backfills" / run_id
        if root.exists():
            print(f"{root} đã có; chọn --lake khác hoặc xóa lượt cũ", file=sys.stderr)
            return 2
        print(f"[{datetime.now():%H:%M:%S}] {level['name']}: {level['start']} → {level['end']}", flush=True)
        load = run_step([*submit, str(BATCH / "uscrn_load.py"), "--dir", str(args.data), "--run-id", run_id,
                         "--from", level["start"], "--to", level["end"]], env, args.out / f"{run_id}-load.log",
                        args.cgroup, args.timeout_s)
        b1 = None
        if load["exit"] == 0:
            b1 = run_step([*submit, str(BATCH / "uscrn_daily_stats.py"), "--run-id", run_id], env,
                          args.out / f"{run_id}-b1.log", args.cgroup, args.timeout_s)
        if load["exit"] != 0 or b1["exit"] != 0:
            print(f"  HỎNG: load={load} b1={b1}; xem log trong {args.out}, lake giữ ở {root}", file=sys.stderr)
            return 1
        manifest = json.loads((root / "_manifest.json").read_text(encoding="utf-8"))
        stats = json.loads((root / "gold/_reports/uscrn_daily_stats.json").read_text(encoding="utf-8"))
        row = summarize(level, manifest, stats, load, b1)
        report["steps"].append({**row, "start": level["start"], "end": level["end"],
                                "source_digest": manifest["source_digest"], "stations": manifest["source"]["stations"],
                                "invalid_by_reason": manifest["bronze"]["invalid_by_reason"],
                                "flagged": manifest["source"]["flagged"],
                                "b0_seconds_by_date": manifest["silver"]["seconds_by_date"],
                                "b1_seconds_by_day": {d["day"]: d["duration_s"] for d in stats["days"]}})
        (args.out / "E8.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        with open(args.out / "E8_steps.csv", "a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, STEP_FIELDS)
            if not seen:
                handle.truncate(0)
                writer.writeheader()
            seen.add(run_id)
            writer.writerow(row)
        print("  " + " ".join(f"{k}={row[k]}" for k in STEP_FIELDS[1:]), flush=True)
        if not args.keep_lake:
            shutil.rmtree(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
