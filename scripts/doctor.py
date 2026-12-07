#!/usr/bin/env python3
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIMES = {
    "python3": ["python3", "--version"],
    "node": ["node", "--version"],
    "npm": ["npm", "--version"],
    "go": ["go", "version"],
    "docker": ["docker", "--version"],
}
DEFAULT_PORTS = {
    "web": ("WEB_PUBLISH_PORT", 5173),
    "api_gateway": ("GATEWAY_PUBLISH_PORT", 8000),
    "data_processor": ("CORE_PUBLISH_PORT", 8001),
    "ai_service": ("AI_PUBLISH_PORT", 8080),
    "mosquitto": ("MQTT_PUBLISH_PORT", 1883),
    "kafka": ("KAFKA_PUBLISH_PORT", 9094),
}
HEALTH_PATHS = {"web": "/health", "api_gateway": "/health", "data_processor": "/health", "ai_service": "/health"}


class Report:
    def __init__(self):
        self.failures = 0

    def add(self, status, name, detail):
        if status == "FAIL":
            self.failures += 1
        print(f"{status:4} | {name}: {detail}")


def run(command, timeout=20):
    return subprocess.run(command, cwd=ROOT, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout, check=False)


def published_ports(report):
    result = run(["docker", "compose", "ps", "--format", "json"])
    if result.returncode:
        report.add("WARN", "Docker Compose ps", "không đọc được trạng thái container")
        return {}
    services = {}
    for line in result.stdout.splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        publishers = item.get("Publishers") or []
        ports = sorted({int(p["PublishedPort"]) for p in publishers if p.get("PublishedPort")})
        if ports:
            services[item.get("Service", "")] = ports
    return services


def check_port(host, port):
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def main():
    parser = argparse.ArgumentParser(description="Kiểm tra môi trường local mà không in biến môi trường/secret")
    parser.add_argument("--mode", default=os.environ.get("MODE", "bigdata"),
                        choices=["bigdata", "legacy", "ai", "tools", "pipeline", "backfill"])
    parser.add_argument("--require-live", action="store_true", help="FAIL nếu HTTP/TCP endpoint không sẵn sàng")
    parser.add_argument("--min-free-gb", type=float, default=2.0)
    args = parser.parse_args()
    report = Report()

    for name, command in RUNTIMES.items():
        if not shutil.which(name):
            report.add("FAIL", f"runtime {name}", "không có trong PATH")
            continue
        result = run(command)
        version = (result.stdout or result.stderr).strip().splitlines()
        report.add("PASS" if result.returncode == 0 else "FAIL", f"runtime {name}",
                   version[0] if version else f"exit {result.returncode}")

    if shutil.which("docker"):
        result = run(["docker", "info", "--format", "{{.ServerVersion}}"])
        report.add("PASS" if result.returncode == 0 else "FAIL", "Docker daemon",
                   result.stdout.strip() if result.returncode == 0 else "không kết nối được")

    compose = ["docker", "compose", "-f", "compose.yaml"]
    if args.mode == "legacy":
        compose += ["-f", "infra/compose/legacy.yaml"]
    result = run(compose + ["--profile", args.mode, "config", "--quiet"])
    report.add("PASS" if result.returncode == 0 else "FAIL", f"Compose/{args.mode}",
               "cú pháp, biến bắt buộc và interpolation hợp lệ" if result.returncode == 0
               else f"config exit {result.returncode}; chạy make bootstrap hoặc kiểm tra tên biến bắt buộc")

    live = published_ports(report)
    checked = set()
    for service, (env_name, default_port) in DEFAULT_PORTS.items():
        ports = live.get(service) or [int(os.environ.get(env_name, default_port))]
        for port in ports:
            if (service, port) in checked:
                continue
            checked.add((service, port))
            reachable = check_port("127.0.0.1", port)
            if service in HEALTH_PATHS and reachable:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}{HEALTH_PATHS[service]}", timeout=3) as response:
                        reachable = 200 <= response.status < 500
                except (OSError, urllib.error.URLError):
                    reachable = False
            source = "container" if service in live else "cấu hình mặc định/environment"
            if reachable:
                report.add("PASS", f"{service} 127.0.0.1:{port}", f"đang phản hồi ({source})")
            else:
                status = "FAIL" if args.require_live and service in live else "WARN"
                detail = "container đã publish nhưng endpoint không phản hồi" if service in live else "chưa có dịch vụ lắng nghe; cổng có thể dùng khi start"
                report.add(status, f"{service} 127.0.0.1:{port}", detail)

    usage = shutil.disk_usage(ROOT)
    free_gb = usage.free / 1024**3
    report.add("PASS" if free_gb >= args.min_free_gb else "FAIL", "disk",
               f"{free_gb:.1f} GiB trống (ngưỡng {args.min_free_gb:.1f} GiB)")
    if shutil.which("docker"):
        result = run(["docker", "system", "df", "--format", "{{.Type}}={{.Size}}"])
        if result.returncode == 0:
            print(f"INFO | Docker disk: {result.stdout.strip().replace(chr(10), ', ')}")

    print(f"\nKết quả: {report.failures} FAIL. Không có giá trị biến môi trường nào được in.")
    return 1 if report.failures else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
