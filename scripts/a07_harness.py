#!/usr/bin/env python3
"""Khung harness dùng chung cho A07 (fault, benchmark, resource, env capture).

Quản lý Compose project cô lập theo `run_id`, env tạm với secret ngẫu nhiên, chờ
healthy có timeout, lấy mẫu theo thời gian, tính hệ số góc lag, phân vị, tổng
hợp report JSON và luôn giữ volume khi teardown (không bao giờ dùng `down -v`).
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import secrets
import shutil
import statistics
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, TypeVar

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ISOLATED_OVERLAY = ROOT / "infra" / "compose" / "test-isolated.yaml"

# Địa chỉ và đăng nhập của dịch vụ dữ liệu: đặt sẵn trong shell thì project test sẽ ghi vào dịch vụ cloud thật.
USER_ENV_STRIP_PREFIXES = ("KAFKA_", "REDIS_", "CASSANDRA_", "LAKE_")
# Không cho biến môi trường hoặc .env của người dùng lọt vào project test cô lập.
USER_ENV_STRIP_KEYS = (
    "COMPOSE_PROFILES",
    "COMPOSE_FILE",
    "COMPOSE_ENV_FILES",
    "COMPOSE_PROJECT_NAME",
    "JWT_SECRET",
    "MONGO_USERNAME",
    "MONGO_PASSWORD",
    "MONGO_DB",
    "WEB_PUBLISH_PORT",
    "GATEWAY_PUBLISH_PORT",
    "CORE_PUBLISH_PORT",
    "AI_PUBLISH_PORT",
    "MQTT_PUBLISH_PORT",
    "KAFKA_PUBLISH_PORT",
    "CASSANDRA_PUBLISH_PORT",
    "HDFS_UI_PUBLISH_PORT",
    "SPARK_UI_PUBLISH_PORT",
    "SPARK_BRONZE_UI_PUBLISH_PORT",
    "SIM_PROFILE",
    "SIM_GREENHOUSES",
    "SIM_ZONES_PER_GREENHOUSE",
    "SIM_TIME_SCALE",
    "SIM_SEED",
    "SIM_PRIMARY_ZONES",
    "SIM_FAULTS",
    "SIM_FAULT_COMMANDS",
    "SIM_RUN_ID",
    "SIM_TZ_OFFSET_HOURS",
    "SIM_TANK_AUTO_REFILL",
    "TRIGGER_INTERVAL",
    "Q1_TRIGGER_INTERVAL",
    "Q6_TRIGGER_INTERVAL",
    "Q5_STARTING_OFFSETS",
    "Q2_STARTING_OFFSETS",
    "Q3_STARTING_OFFSETS",
    "Q4_STARTING_OFFSETS",
    "Q1_STARTING_OFFSETS",
    "Q1_MAX_OFFSETS_PER_TRIGGER",
    "Q2_MAX_OFFSETS_PER_TRIGGER",
    "MAX_OFFSETS_PER_TRIGGER",
    "SPARK_SHUFFLE_PARTITIONS",
    "LAKE_URI",
    "LAKE_REPLICATION",
    "DOMAIN",
    "CORE_WRITE_ROLES",
)

JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
T = TypeVar("T")


def new_run_id() -> str:
    """Sinh run_id duy nhất theo giờ UTC-local hiện tại + 8 ký tự hex."""
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]


def make_project_name(kind: str, run_id: str) -> str:
    """Tên Compose project hợp lệ từ kind (fault/bench/...) và run_id."""
    raw = f"greenhouse-{kind}-{run_id}".lower()
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", raw).strip("-_")
    if not cleaned or not cleaned[0].isalnum():
        cleaned = "g" + cleaned
    return cleaned


def redact_secrets(text: str, secret_values: Sequence[str] = ()) -> str:
    """Ẩn mọi secret đã biết và chuỗi JWT trước khi ghi log/report."""
    out = text
    for value in secret_values:
        if value and len(value) >= 4:
            out = out.replace(value, "[REDACTED]")
    return JWT_RE.sub("[JWT]", out)


def parse_docker_ps_json(output: str) -> List[Dict[str, Any]]:
    """Đọc đầu ra `docker compose ps --format json` (hỗ trợ cả JSON array lẫn NDJSON)."""
    text = (output or "").strip()
    if not text:
        return []
    if text.startswith("["):
        parsed = json.loads(text)
        return list(parsed) if isinstance(parsed, list) else []
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows


def wait_for(
    name: str,
    predicate: Callable[[], T],
    timeout_s: float = 120.0,
    interval_s: float = 1.0,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
) -> T:
    """Chờ có giới hạn thời gian tới khi `predicate()` trả về giá trị truthy."""
    deadline = clock() + timeout_s
    last_error: Optional[BaseException] = None
    while True:
        try:
            result = predicate()
            if result:
                return result
            last_error = None
        except Exception as exc:  # noqa: BLE001
            last_error = exc
        now = clock()
        if now >= deadline:
            suffix = f" (lỗi cuối: {last_error})" if last_error is not None else ""
            raise TimeoutError(f"Hết thời gian chờ {name} sau {timeout_s:g}s{suffix}")
        sleeper(min(interval_s, max(0.0, deadline - now)))


def sample_series(
    duration_s: float,
    interval_s: float,
    sampler: Callable[[float], T],
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
) -> List[T]:
    """Lấy mẫu định kỳ trong `duration_s` giây; truyền elapsed_s vào `sampler`."""
    if duration_s <= 0 or interval_s <= 0:
        raise ValueError("duration_s và interval_s phải > 0")
    started = clock()
    samples: List[T] = []
    while True:
        elapsed = max(0.0, clock() - started)
        samples.append(sampler(elapsed))
        now_elapsed = clock() - started
        if now_elapsed >= duration_s:
            break
        remaining = duration_s - now_elapsed
        sleeper(min(interval_s, max(0.0, remaining)))
    return samples


def percentile(values: Sequence[float], q: float) -> Optional[float]:
    """Phân vị nearest-rank (khớp pipeline_metrics.percentile); None nếu rỗng."""
    if not (0.0 <= q <= 1.0):
        raise ValueError(f"q phải nằm trong [0, 1], nhận {q}")
    clean = sorted(float(v) for v in values if v is not None and math.isfinite(float(v)))
    if not clean:
        return None
    if q == 0.0:
        return clean[0]
    rank = max(1, math.ceil(q * len(clean)))
    return clean[rank - 1]


def summarize_series(values: Sequence[float]) -> Dict[str, Any]:
    """Thống kê gọn (count, min, max, mean, p50, p95, p99) cho một chuỗi số."""
    clean = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    if not clean:
        return {"count": 0, "min": None, "max": None, "mean": None, "p50": None, "p95": None, "p99": None}
    return {
        "count": len(clean),
        "min": min(clean),
        "max": max(clean),
        "mean": statistics.fmean(clean),
        "p50": percentile(clean, 0.50),
        "p95": percentile(clean, 0.95),
        "p99": percentile(clean, 0.99),
    }


def lag_slope(points: Sequence[Tuple[float, float]]) -> Optional[float]:
    """Hệ số góc hồi quy tuyến tính (đơn vị y / giây) cho chuỗi (t_s, lag).

    Bỏ qua điểm thiếu/non-finite; trả về None nếu < 2 điểm hoặc phương sai t = 0.
    """
    clean: List[Tuple[float, float]] = []
    for t_val, y_val in points:
        if t_val is None or y_val is None:
            continue
        t_f, y_f = float(t_val), float(y_val)
        if math.isfinite(t_f) and math.isfinite(y_f):
            clean.append((t_f, y_f))
    if len(clean) < 2:
        return None
    mean_t = sum(t for t, _ in clean) / len(clean)
    mean_y = sum(y for _, y in clean) / len(clean)
    denom = sum((t - mean_t) ** 2 for t, _ in clean)
    if denom <= 0.0:
        return None
    numer = sum((t - mean_t) * (y - mean_y) for t, y in clean)
    return numer / denom


def p95_trend(points: Sequence[Tuple[float, float]]) -> Dict[str, Any]:
    """Đánh giá xu hướng p95 theo thời gian để phát hiện tình trạng tăng đều."""
    clean = [
        (float(t), float(y))
        for t, y in points
        if t is not None and y is not None and math.isfinite(float(t)) and math.isfinite(float(y))
    ]
    if len(clean) < 2:
        return {
            "samples": len(clean),
            "slope_per_s": None,
            "delta": None,
            "increasing_steps": 0,
            "total_steps": 0,
            "steadily_increasing": False,
        }
    clean.sort(key=lambda item: item[0])
    slope = lag_slope(clean)
    delta = clean[-1][1] - clean[0][1]
    inc_steps = sum(1 for i in range(1, len(clean)) if clean[i][1] > clean[i - 1][1])
    total_steps = len(clean) - 1
    # Tăng đều khi đủ mẫu (>= 3), độ dốc dương, mức cuối cao hơn đầu, và >= 75% bước đi lên.
    steadily = (
        len(clean) >= 3
        and slope is not None
        and slope > 0.0
        and delta > 0.0
        and (inc_steps / total_steps) >= 0.75
    )
    return {
        "samples": len(clean),
        "slope_per_s": slope,
        "delta": delta,
        "increasing_steps": inc_steps,
        "total_steps": total_steps,
        "steadily_increasing": steadily,
    }


def evaluate_e1_stability(
    ingress_rate_s: float,
    query_lag_points: Mapping[str, Sequence[Tuple[float, float]]],
    p95_points: Sequence[Tuple[float, float]],
    restarts: int = 0,
    oom_killed: int = 0,
    nominal_rate_s: Optional[float] = None,
    slope_ratio_limit: float = 0.005,
    min_generator_ratio: float = 0.90,
) -> Dict[str, Any]:
    """Đánh giá tiêu chí ổn định của bậc benchmark E1."""
    reasons: List[str] = []
    if oom_killed > 0:
        reasons.append(f"container bị OOM ({oom_killed})")
    if restarts > 0:
        reasons.append(f"có container restart ({restarts})")

    limit_slope = slope_ratio_limit * ingress_rate_s if ingress_rate_s > 0 else 0.0
    slopes: Dict[str, Optional[float]] = {}
    if not query_lag_points:
        reasons.append("thiếu chuỗi mẫu offsets_behind của query streaming")
    for qname, pts in sorted(query_lag_points.items()):
        s = lag_slope(pts)
        slopes[qname] = round(s, 6) if s is not None else None
        if s is None:
            reasons.append(f"{qname}: không đủ mẫu lag để tính hệ số góc")
        elif ingress_rate_s > 0 and s > limit_slope:
            reasons.append(f"{qname}: hệ số góc lag {s:.4f}/s > ngưỡng {limit_slope:.4f}/s")
        elif ingress_rate_s <= 0 and s > 0:
            reasons.append(f"{qname}: hệ số góc lag dương ({s:.4f}/s) khi tốc độ vào <= 0")

    trend = p95_trend(p95_points)
    if trend["steadily_increasing"]:
        reasons.append(
            f"p95 tăng đều (delta={trend['delta']:.1f}ms, {trend['increasing_steps']}/{trend['total_steps']} bước)"
        )

    generator_ratio = (ingress_rate_s / nominal_rate_s) if (nominal_rate_s and nominal_rate_s > 0) else None
    generator_limited = generator_ratio is not None and generator_ratio < min_generator_ratio

    return {
        "stable": len(reasons) == 0,
        "reasons": reasons,
        "ingress_rate_s": ingress_rate_s,
        "lag_slope_limit_s": limit_slope,
        "query_lag_slopes_s": slopes,
        "p95_trend": trend,
        "generator_attainment_ratio": round(generator_ratio, 4) if generator_ratio is not None else None,
        "generator_limited": generator_limited,
    }


def aggregate_fault_matrix(
    cases: Sequence[Mapping[str, Any]],
    run_id: str,
    commit: str,
    volumes: Sequence[Mapping[str, Any]] = (),
) -> Dict[str, Any]:
    """Gộp danh sách kết quả F1..F11 thành report matrix tổng hợp."""
    counts = {"PASS": 0, "FAIL": 0, "NOT_RUN": 0, "OTHER": 0}
    rows = []
    for item in cases:
        status = str(item.get("status", "NOT_RUN")).upper()
        if status in counts:
            counts[status] += 1
        else:
            counts["OTHER"] += 1
        rows.append({
            "case": item.get("case"),
            "status": status,
            "fault": item.get("fault"),
            "sent_count": item.get("sent_count"),
            "ingested_count": item.get("ingested_count"),
            "missing_count": item.get("missing_count"),
            "duplicate_count": item.get("duplicate_count"),
            "recovery_s": item.get("recovery_s"),
            "recovery_definition": item.get("recovery_definition"),
            "boundary": item.get("boundary"),
            "evidence": item.get("evidence"),
            "error": item.get("error"),
        })
    overall = "PASS" if counts["FAIL"] == 0 and counts["OTHER"] == 0 and counts["PASS"] > 0 else (
        "FAIL" if counts["FAIL"] > 0 else "NOT_RUN"
    )
    return {
        "schema_version": 1,
        "run_id": run_id,
        "commit": commit,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "status": overall,
        "counts": counts,
        "total_cases": len(rows),
        "cases": rows,
        "volumes": list(volumes),
    }


def aggregate_bench_e1_steps(
    steps: Sequence[Mapping[str, Any]],
    target_rate_s: float = 5000.0,
) -> Dict[str, Any]:
    """Tổng hợp các bậc E1: tìm max_stable_rate, kiểm mục tiêu 5.000 msg/s và lý do dừng."""
    stable_rates = [
        float(step["ingress_rate_s"])
        for step in steps
        if step.get("stable") and step.get("ingress_rate_s") is not None
    ]
    max_stable = max(stable_rates) if stable_rates else None
    generator_limited = any(bool(step.get("generator_limited")) for step in steps)
    oom_hit = any(int(step.get("oom_killed") or 0) > 0 for step in steps)
    return {
        "steps_count": len(steps),
        "stable_steps_count": len(stable_rates),
        "max_stable_rate_s": max_stable,
        "target_rate_s": target_rate_s,
        "target_achieved": max_stable is not None and max_stable >= target_rate_s,
        "generator_limited": generator_limited,
        "oom_hit": oom_hit,
    }


def write_json(path: Path, payload: Any) -> Path:
    """Ghi JSON UTF-8 vào `path`, tự tạo thư mục cha."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def _command_output(command: Sequence[str], timeout: int = 30, cwd: Path = ROOT) -> Dict[str, Any]:
    result = subprocess.run(command, cwd=cwd, text=True, capture_output=True, timeout=timeout, check=False)
    return {
        "command": list(command),
        "returncode": result.returncode,
        "stdout": result.stdout.strip(),
        "stderr": result.stderr.strip(),
    }


def parse_meminfo_bytes() -> Dict[str, int]:
    """Đọc tổng/available RAM từ /proc/meminfo trên Linux."""
    info: Dict[str, int] = {}
    meminfo = Path("/proc/meminfo")
    if not meminfo.exists():
        return info
    for line in meminfo.read_text(encoding="utf-8").splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        parts = rest.strip().split()
        if not parts:
            continue
        try:
            val = int(parts[0])
        except ValueError:
            continue
        unit = parts[1].lower() if len(parts) > 1 else "kb"
        mult = 1024 if unit == "kb" else 1
        info[key] = val * mult
    return info


class IsolatedProject:
    """Vòng đời một Docker Compose project cô lập cho fault/bench/smoke.

    - Dùng `--project-name`, `--env-file` tạm với secret ngẫu nhiên, xóa sạch khi thoát.
    - Bỏ biến môi trường người dùng (USER_ENV_STRIP_KEYS) để tránh rò cấu hình host.
    - Teardown luôn gọi `down --remove-orphans`, KHÔNG BAO GIỜ truyền `-v`.
    """

    def __init__(
        self,
        kind: str,
        run_id: Optional[str] = None,
        project_name: Optional[str] = None,
        profiles: Sequence[str] = ("bigdata", "pipeline"),
        overlays: Sequence[Path] = (DEFAULT_ISOLATED_OVERLAY,),
        env_overrides: Optional[Mapping[str, str]] = None,
        keep_running: bool = False,
        root: Path = ROOT,
    ):
        self.kind = kind
        self.run_id = run_id or new_run_id()
        self.project = project_name or make_project_name(kind, self.run_id)
        self.profiles = tuple(profiles)
        self.overlays = tuple(Path(p) for p in overlays)
        self.env_overrides = dict(env_overrides or {})
        self.keep_running = keep_running
        self.root = Path(root)
        self._tempdir: Optional[tempfile.TemporaryDirectory] = None
        self.env_file: Optional[Path] = None
        self.secrets: List[str] = []
        self.env: Dict[str, str] = {}

    def __enter__(self) -> "IsolatedProject":
        self._tempdir = tempfile.TemporaryDirectory(prefix=f"{self.project}-")
        jwt_secret = secrets.token_hex(32)
        mongo_password = secrets.token_hex(24)
        self.secrets = [jwt_secret, mongo_password]
        lines = [
            f"JWT_SECRET={jwt_secret}",
            "MONGO_USERNAME=test",
            f"MONGO_PASSWORD={mongo_password}",
            "MONGO_DB=test",
            "BUILDX_NO_DEFAULT_ATTESTATIONS=1",
        ]
        for key, value in sorted(self.env_overrides.items()):
            lines.append(f"{key}={value}")
        self.env_file = Path(self._tempdir.name) / ".env"
        self.env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        env = os.environ.copy()
        for key in list(env):
            if key in USER_ENV_STRIP_KEYS or key.startswith(USER_ENV_STRIP_PREFIXES):
                del env[key]
        env["BUILDX_NO_DEFAULT_ATTESTATIONS"] = "1"
        self.env = env
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if not self.keep_running and self.env_file is not None:
                self.down()
        finally:
            if self._tempdir is not None:
                self._tempdir.cleanup()
                self._tempdir = None
                self.env_file = None

    def base_command(self) -> List[str]:
        if self.env_file is None:
            raise RuntimeError("IsolatedProject phải dùng trong khối `with`")
        cmd = [
            "docker", "compose",
            "--project-name", self.project,
            "--env-file", str(self.env_file),
            "-f", str(self.root / "compose.yaml"),
        ]
        for overlay in self.overlays:
            cmd.extend(["-f", str(overlay)])
        for profile in self.profiles:
            cmd.extend(["--profile", profile])
        return cmd

    def run(
        self,
        *command: str,
        capture: bool = True,
        timeout: int = 180,
        check: bool = True,
        input_text: Optional[str] = None,
    ) -> str:
        if any(arg in ("-v", "--volumes") for arg in command) and "down" in command:
            raise ValueError("Cấm truyền -v/--volumes vào docker compose down")
        result = subprocess.run(
            self.base_command() + list(command),
            cwd=self.root,
            env=self.env,
            text=True,
            input=input_text,
            capture_output=capture,
            timeout=timeout,
            check=check,
        )
        return (result.stdout or "").strip() if capture else ""

    def ps(self) -> List[Dict[str, Any]]:
        out = self.run("ps", "--all", "--format", "json", timeout=30, check=False)
        return parse_docker_ps_json(out)

    def up(self, services: Sequence[str] = (), build: bool = False, wait_timeout_s: int = 240) -> None:
        args: List[str] = ["up", "-d"]
        if build:
            args.append("--build")
        args.extend(["--wait", "--wait-timeout", str(wait_timeout_s)])
        args.extend(services)
        self.run(*args, capture=False, timeout=wait_timeout_s + 120)

    def wait_healthy(self, services: Sequence[str], timeout_s: float = 180.0, interval_s: float = 2.0) -> List[Dict[str, Any]]:
        expected = set(services)

        def check() -> Optional[List[Dict[str, Any]]]:
            rows = self.ps()
            by_service = {row.get("Service"): row for row in rows}
            if not expected.issubset(by_service):
                return None
            for name in expected:
                row = by_service[name]
                state = str(row.get("State", "")).lower()
                health = str(row.get("Health", "")).lower()
                if state != "running":
                    if state in ("exited", "dead"):
                        raise RuntimeError(f"Service {name} thoát bất thường (state={state}, status={row.get('Status')})")
                    return None
                if health and health != "healthy":
                    return None
            return rows

        return wait_for(f"services healthy ({', '.join(sorted(expected))})", check, timeout_s=timeout_s, interval_s=interval_s)

    def port(self, service: str, container_port: int) -> str:
        out = self.run("port", service, str(container_port), timeout=20)
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        if not lines:
            raise RuntimeError(f"Không tìm thấy cổng publish cho {service}:{container_port}")
        return lines[0]

    def logs(self, services: Sequence[str] = (), tail: Optional[int] = None) -> str:
        args = ["logs", "--no-color"]
        if tail is not None:
            args.extend(["--tail", str(tail)])
        args.extend(services)
        proc = subprocess.run(
            self.base_command() + args,
            cwd=self.root,
            env=self.env,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        return redact_secrets((proc.stdout or "") + (proc.stderr or ""), self.secrets)

    def down(self) -> None:
        """Dừng và xóa container/network của project test; luôn giữ nguyên volume."""
        subprocess.run(
            self.base_command() + ["down", "--remove-orphans"],
            cwd=self.root,
            env=self.env,
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )

    def list_volumes(self) -> List[Dict[str, Any]]:
        """Liệt kê tên và kích thước (nếu đọc được) các volume thuộc project test."""
        prefix = f"{self.project}_"
        listed = subprocess.run(
            ["docker", "volume", "ls", "--filter", f"name={prefix}", "--format", "{{.Name}}"],
            cwd=self.root,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        names = [line.strip() for line in (listed.stdout or "").splitlines() if line.strip()]
        sizes: Dict[str, str] = {}
        df_proc = subprocess.run(
            ["docker", "system", "df", "-v", "--format", "{{json .}}"],
            cwd=self.root,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        if df_proc.returncode == 0 and df_proc.stdout.strip():
            try:
                data = json.loads(df_proc.stdout)
                for vol in data.get("Volumes") or []:
                    vname = vol.get("Name")
                    if vname:
                        sizes[vname] = vol.get("Size") or ""
            except json.JSONDecodeError:
                pass
        return [{"name": name, "size": sizes.get(name, "unknown")} for name in sorted(names)]


def capture_env_snapshot(
    run_id: str,
    output_path: Optional[Path] = None,
    include_docker: bool = True,
    root: Path = ROOT,
) -> Dict[str, Any]:
    """Thu thập ảnh chụp môi trường cho Giai đoạn 0 (`artifacts/a07/<run_id>/env.json`)."""
    git_head = _command_output(["git", "rev-parse", "HEAD"], cwd=root)
    git_status = _command_output(["git", "status", "--porcelain"], cwd=root)
    nproc = os.cpu_count()
    meminfo = parse_meminfo_bytes()
    disk = shutil.disk_usage(root)
    free_cmd = _command_output(["free", "-g"], cwd=root)
    df_cmd = _command_output(["df", "-h", str(root)], cwd=root)

    snapshot: Dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "captured_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "commit": git_head["stdout"],
        "git_clean": git_status["returncode"] == 0 and git_status["stdout"] == "",
        "git_status_porcelain": git_status["stdout"].splitlines() if git_status["stdout"] else [],
        "host": {
            "nproc": nproc,
            "meminfo_bytes": {
                "MemTotal": meminfo.get("MemTotal"),
                "MemAvailable": meminfo.get("MemAvailable"),
                "SwapTotal": meminfo.get("SwapTotal"),
            },
            "disk_root_bytes": {"total": disk.total, "used": disk.used, "free": disk.free},
            "free_g": free_cmd["stdout"].splitlines(),
            "df_h": df_cmd["stdout"].splitlines(),
        },
    }

    if include_docker:
        doctor = _command_output(["python3", "scripts/doctor.py", "--mode", "bigdata"], timeout=60, cwd=root)
        docker_info_raw = _command_output(["docker", "info", "--format", "{{json .}}"], timeout=30, cwd=root)
        docker_info_parsed: Dict[str, Any] = {}
        if docker_info_raw["returncode"] == 0 and docker_info_raw["stdout"]:
            try:
                raw_info = json.loads(docker_info_raw["stdout"])
                docker_info_parsed = {
                    key: raw_info.get(key)
                    for key in ("ServerVersion", "OperatingSystem", "Architecture", "NCPU", "MemTotal", "CgroupVersion")
                }
            except json.JSONDecodeError:
                docker_info_parsed = {"error": "invalid docker info json"}
        else:
            docker_info_parsed = {"error": docker_info_raw["stderr"] or "docker info failed"}

        ps_raw = _command_output(["docker", "ps", "--format", "{{json .}}"], timeout=30, cwd=root)
        running_services = []
        if ps_raw["returncode"] == 0 and ps_raw["stdout"]:
            for line in ps_raw["stdout"].splitlines():
                try:
                    row = json.loads(line)
                    running_services.append({
                        "name": row.get("Names"),
                        "image": row.get("Image"),
                        "status": row.get("Status"),
                        "ports": row.get("Ports"),
                    })
                except json.JSONDecodeError:
                    continue

        with tempfile.TemporaryDirectory(prefix="a07-manifest-") as tmp:
            tmp_manifest = Path(tmp) / "runtime-manifest.json"
            manifest_cmd = _command_output(
                ["python3", "scripts/capture_versions.py", "--output", str(tmp_manifest)],
                timeout=180,
                cwd=root,
            )
            manifest_data = json.loads(tmp_manifest.read_text(encoding="utf-8")) if tmp_manifest.exists() else None

        snapshot["docker"] = {
            "info": docker_info_parsed,
            "running_containers": running_services,
            "doctor_returncode": doctor["returncode"],
            "doctor_lines": doctor["stdout"].splitlines(),
            "manifest_returncode": manifest_cmd["returncode"],
            "manifest": manifest_data,
        }

    dest = output_path or (root / "artifacts" / "a07" / run_id / "env.json")
    write_json(dest, snapshot)
    return snapshot
