#!/usr/bin/env python3
"""Đo CPU/RAM/disk của một Compose project; không đọc environment hay secret."""
import argparse
import datetime as dt
import json
import pathlib
import re
import shutil
import statistics
import subprocess
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
UNITS = {"b": 1, "kb": 1000, "kib": 1024, "mb": 1000**2, "mib": 1024**2,
         "gb": 1000**3, "gib": 1024**3, "tb": 1000**4, "tib": 1024**4}


def run(command, timeout=30):
    result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, timeout=timeout, check=False)
    if result.returncode:
        raise RuntimeError(f"{command[0]} exit {result.returncode}: {result.stderr.strip()}")
    return result.stdout


def byte_count(value):
    match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?)\s*([kmgt]?i?b)\s*", value, re.IGNORECASE)
    if not match:
        raise ValueError(f"Dung lượng không đọc được: {value!r}")
    return int(float(match[1]) * UNITS[match[2].lower()])


def io_bytes(value):
    return [byte_count(part) for part in value.split("/")]


def containers(project):
    lines = run(["docker", "ps", "--size", "--filter", f"label=com.docker.compose.project={project}",
                 "--format", "{{json .}}"]).splitlines()
    if not lines:
        raise RuntimeError(f"Compose project {project} không có container đang chạy")
    items = [json.loads(line) for line in lines]
    inspected = json.loads(run(["docker", "inspect", *[item["ID"] for item in items]]))
    labels = {item["Id"][:12]: item["Config"].get("Labels") or {} for item in inspected}
    return [{"id": item["ID"], "name": item["Names"],
             "service": labels[item["ID"]].get("com.docker.compose.service", item["Names"]),
             "rw_bytes": byte_count(item["Size"].split("(")[0])} for item in items]


def docker_info():
    info = json.loads(run(["docker", "info", "--format", "{{json .}}"]))
    return {key: info.get(key) for key in ("ServerVersion", "OperatingSystem", "Architecture", "NCPU", "MemTotal",
                                           "DockerRootDir", "CgroupVersion")}


def sample(project, started):
    running = containers(project)
    lines = run(["docker", "stats", "--no-stream", "--format", "{{json .}}",
                 *[item["id"] for item in running]]).splitlines()
    stats = {item["ID"]: item for item in map(json.loads, lines)}
    free = shutil.disk_usage(ROOT).free
    rows = []
    for container in running:
        item = stats[container["id"]]
        memory, limit = io_bytes(item["MemUsage"])
        read, written = io_bytes(item["BlockIO"])
        received, sent = io_bytes(item["NetIO"])
        rows.append({**container, "memory_bytes": memory, "reported_limit_bytes": limit,
                     "memory_percent": float(item["MemPerc"].rstrip("%")),
                     "cpu_percent": float(item["CPUPerc"].rstrip("%")), "pids": int(item["PIDs"]),
                     "block_read_bytes": read, "block_write_bytes": written,
                     "network_receive_bytes": received, "network_send_bytes": sent})
    return {"elapsed_s": round(time.monotonic() - started, 3),
            "time": dt.datetime.now(dt.timezone.utc).isoformat(), "containers": rows,
            "total_memory_bytes": sum(row["memory_bytes"] for row in rows),
            "total_cpu_percent": round(sum(row["cpu_percent"] for row in rows), 2),
            "host_disk_free_bytes": free}


def percentile95(values):
    values = sorted(values)
    if not values:
        return 0
    index = max(0, int(len(values) * 0.95 + 0.999999) - 1)
    return values[index]


def summarize(samples):
    services = {}
    for name in sorted({row["service"] for sample in samples for row in sample["containers"]}):
        rows = [row for sample in samples for row in sample["containers"] if row["service"] == name]
        services[name] = {"samples": len(rows), "cpu_percent_avg": statistics.fmean(row["cpu_percent"] for row in rows),
                          "cpu_percent_max": max(row["cpu_percent"] for row in rows),
                          "memory_bytes_avg": int(statistics.fmean(row["memory_bytes"] for row in rows)),
                          "memory_bytes_max": max(row["memory_bytes"] for row in rows),
                          "rw_bytes_last": rows[-1]["rw_bytes"]}
    return {"services": services,
            "total_memory_bytes_max": max(sample["total_memory_bytes"] for sample in samples),
            "total_memory_bytes_p95": percentile95([sample["total_memory_bytes"] for sample in samples]),
            "total_cpu_percent_avg": statistics.fmean(sample["total_cpu_percent"] for sample in samples),
            "total_cpu_percent_max": max(sample["total_cpu_percent"] for sample in samples),
            "host_disk_free_bytes_min": min(sample["host_disk_free_bytes"] for sample in samples),
            "host_disk_free_bytes_max": max(sample["host_disk_free_bytes"] for sample in samples)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--duration", type=float, default=60)
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--output", type=pathlib.Path)
    args = parser.parse_args()
    if args.duration <= 0 or args.interval <= 0:
        parser.error("duration và interval phải > 0")
    output = args.output or ROOT / "artifacts" / "resources" / (
        f"{time.strftime('%Y%m%d-%H%M%S')}-{args.project}-{args.label}.json")
    started = time.monotonic()
    samples = []
    while True:
        samples.append(sample(args.project, started))
        if time.monotonic() - started >= args.duration:
            break
        time.sleep(min(args.interval, max(0, args.duration - (time.monotonic() - started))))
    revision = run(["git", "rev-parse", "HEAD"]).strip()
    dirty = bool(run(["git", "status", "--porcelain"]).strip())
    report = {"schema_version": 1, "project": args.project, "label": args.label, "commit": revision,
              "source_dirty": dirty, "host": docker_info(), "samples": samples, "summary": summarize(samples)}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"output": str(output.relative_to(ROOT) if output.is_relative_to(ROOT) else output),
                      "samples": len(samples), **report["summary"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
