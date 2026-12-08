#!/usr/bin/env python3
"""Fault matrix F1–F11 trên Compose project cô lập `greenhouse-fault-<run_id>`.

Chạy toàn bộ ma trận hoặc từng case (F1..F11), lưu `artifacts/fault/<run_id>/<CASE>.json`
và gộp `artifacts/fault/<run_id>/matrix.json`. Luôn giữ volume theo Q3, không dùng `down -v`.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.a07_harness import (  # noqa: E402
    IsolatedProject,
    aggregate_fault_matrix,
    new_run_id,
    wait_for,
    write_json,
)

FAULT_SERVICES = (
    "redis",
    "data_processor",
    "mosquitto",
    "kafka",
    "kafka_init",
    "mqtt_bridge",
    "simulator",
    "cassandra",
    "cassandra_init",
    "namenode",
    "datanode",
    "hdfs_init",
    "spark_bronze",
    "spark_streaming",
)

LONG_LIVED_SERVICES = (
    "redis",
    "data_processor",
    "mosquitto",
    "kafka",
    "mqtt_bridge",
    "simulator",
    "cassandra",
    "namenode",
    "datanode",
    "spark_bronze",
    "spark_streaming",
)

ALL_CASES = ("F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11")

VERIFY_MQTT_RE = re.compile(r"MQTT:\s*(\d+)\s+tin,\s*(\d+)\s+định danh")
VERIFY_KAFKA_RE = re.compile(r"khớp\s*(\d+)/(\d+)\s+định danh")
VERIFY_COUNTS_RE = re.compile(r"Thiếu:\s*(\d+)\s+Trùng\s*\([^)]+\):\s*(\d+)")
VERIFY_LAG_RE = re.compile(r"p50=([0-9.]+)ms\s+p99=([0-9.]+)ms\s+max=([0-9.]+)ms")

MQTT_OBSERVER_SCRIPT = r"""
import json, time, paho.mqtt.client as mqtt
client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="fault-matrix-observer", protocol=mqtt.MQTTv5)
def on_connect(c, *_):
    c.subscribe("greenhouse/gh01/z1/cmd/pump", qos=1)
    c.subscribe("greenhouse/gh01/z1/actuator/pump/result", qos=1)
    c.subscribe("greenhouse/gh01/z1/actuator/pump/state", qos=1)
    print("READY", flush=True)
def on_message(_c, _u, msg):
    print("EVENT " + json.dumps({"ts": time.time(), "retain": bool(msg.retain), "topic": msg.topic, "payload": msg.payload.decode(errors="replace")}), flush=True)
client.on_connect = on_connect
client.on_message = on_message
client.connect("mosquitto", 1883)
client.loop_start()
while True:
    time.sleep(1)
"""


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def git_commit() -> str:
    proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, capture_output=True, check=True)
    return proc.stdout.strip()


def parse_mqtt_verify_output(output: str) -> Dict[str, Any]:
    """Đọc số liệu từ stdout của `python -m mqtt_bridge.verify`."""
    parsed: Dict[str, Any] = {
        "mqtt_total": None,
        "mqtt_unique": None,
        "kafka_matched": None,
        "kafka_expected": None,
        "missing": None,
        "duplicates": None,
        "ingest_lag_ms": None,
    }
    if match := VERIFY_MQTT_RE.search(output):
        parsed["mqtt_total"] = int(match.group(1))
        parsed["mqtt_unique"] = int(match.group(2))
    if match := VERIFY_KAFKA_RE.search(output):
        parsed["kafka_matched"] = int(match.group(1))
        parsed["kafka_expected"] = int(match.group(2))
    if match := VERIFY_COUNTS_RE.search(output):
        parsed["missing"] = int(match.group(1))
        parsed["duplicates"] = int(match.group(2))
    if match := VERIFY_LAG_RE.search(output):
        parsed["ingest_lag_ms"] = {
            "p50": float(match.group(1)),
            "p99": float(match.group(2)),
            "max": float(match.group(3)),
        }
    return parsed


def extract_last_json(text: str) -> Dict[str, Any]:
    """Lấy JSON object cuối cùng hợp lệ in ra từ verify_q1 / verify_q6."""
    decoder = json.JSONDecoder()
    for idx in range(len(text) - 1, -1, -1):
        if text[idx] != "{":
            continue
        try:
            obj, end_idx = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and not text[end_idx:].strip():
            return obj
    raise ValueError("Không tìm thấy JSON hợp lệ ở cuối output")


def compare_latest_non_regressing(before: Mapping[str, str], after: Mapping[str, str]) -> List[Dict[str, str]]:
    """Trả về danh sách key bị lùi hoặc mất `event_time` sau sự cố."""
    regressions: List[Dict[str, str]] = []
    for key, prev_ts in sorted(before.items()):
        cur_ts = after.get(key)
        if cur_ts is None or cur_ts < prev_ts:
            regressions.append({"key": key, "before": prev_ts, "after": cur_ts or ""})
    return regressions


def http_get_json(base_url: str, path: str, timeout: float = 10.0) -> Tuple[int, Any]:
    req = urllib.request.Request(base_url + path, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode(errors="replace")
            try:
                return resp.status, json.loads(body)
            except json.JSONDecodeError:
                return resp.status, body
    except urllib.error.HTTPError as err:
        body = err.read().decode(errors="replace")
        try:
            return err.code, json.loads(body)
        except json.JSONDecodeError:
            return err.code, body
    except OSError as exc:
        return 0, str(exc)


def container_id(project: IsolatedProject, service: str) -> str:
    cid = project.run("ps", "-q", service, timeout=20).strip()
    if not cid:
        raise RuntimeError(f"Không tìm thấy container cho service {service}")
    return cid.splitlines()[0]


def container_inspect(project: IsolatedProject, service: str) -> Dict[str, Any]:
    cid = container_id(project, service)
    proc = subprocess.run(["docker", "inspect", cid], text=True, capture_output=True, check=True, timeout=20)
    info = json.loads(proc.stdout)[0]
    return {
        "id": cid,
        "restart_count": int(info.get("RestartCount", 0)),
        "oom_killed": bool((info.get("State") or {}).get("OOMKilled", False)),
        "status": (info.get("State") or {}).get("Status"),
        "exit_code": (info.get("State") or {}).get("ExitCode"),
    }


def docker_logs(name_or_id: str) -> str:
    proc = subprocess.run(["docker", "logs", name_or_id], text=True, capture_output=True, check=False, timeout=30)
    return (proc.stdout or "") + (proc.stderr or "")


def docker_rm_force(name: str) -> None:
    subprocess.run(["docker", "rm", "-f", name], text=True, capture_output=True, check=False, timeout=20)


def kafka_end_offsets(project: IsolatedProject, topic: str = "iot.sensor.raw") -> Dict[int, int]:
    out = project.run(
        "exec", "-T", "kafka",
        "/opt/kafka/bin/kafka-get-offsets.sh",
        "--bootstrap-server", "localhost:9092",
        "--topic", topic,
        timeout=30,
    )
    offsets: Dict[int, int] = {}
    for line in out.splitlines():
        parts = line.strip().split(":")
        if len(parts) == 3 and parts[0] == topic:
            offsets[int(parts[1])] = int(parts[2])
    return offsets


def redis_latest_event_times(project: IsolatedProject) -> Dict[str, str]:
    script = (
        "import json, redis\n"
        "r = redis.Redis(host='redis', port=6379, db=0, decode_responses=True)\n"
        "out = {}\n"
        "for k in r.scan_iter('gh:*:latest*'):\n"
        "    if ':active_zones' in k: continue\n"
        "    v = r.hget(k, 'event_time')\n"
        "    if v: out[k] = v\n"
        "print(json.dumps(out))\n"
    )
    out = project.run("exec", "-T", "data_processor", "python", "-c", script, timeout=30)
    return json.loads(out)


def pipeline_metrics(core_url: str) -> Dict[str, Any]:
    status, data = http_get_json(core_url, "/api/bigdata/pipeline/metrics")
    if status != 200 or not isinstance(data, dict):
        raise RuntimeError(f"GET /api/bigdata/pipeline/metrics -> {status}: {data}")
    return data


def query_progress_times(core_url: str) -> Dict[str, str]:
    status, data = http_get_json(core_url, "/api/bigdata/pipeline/metrics")
    if status != 200 or not isinstance(data, dict):
        return {}
    return {
        q["name"]: q.get("last_progress_at") or ""
        for q in (data.get("queries") or [])
        if q.get("name")
    }


def wait_spark_streaming_caught_up(
    core_url: str,
    max_lag: int = 100,
    timeout_s: float = 240.0,
    expected_queries: Sequence[str] = ("q2_raw_cassandra", "q3_agg_1m", "q4_alerts", "q5_serving"),
    after_progress: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    def check() -> Optional[Dict[str, Any]]:
        status, data = http_get_json(core_url, "/api/bigdata/pipeline/metrics")
        if status != 200 or not isinstance(data, dict) or data.get("status") != "ok":
            return None
        by_name = {q.get("name"): q for q in (data.get("queries") or []) if q.get("name")}
        if not set(expected_queries).issubset(by_name):
            return None
        for qname in expected_queries:
            q = by_name[qname]
            lag = q.get("offsets_behind")
            if lag is None or int(lag) > max_lag:
                return None
            if after_progress is not None:
                prev_ts = after_progress.get(qname) or ""
                cur_ts = q.get("last_progress_at") or ""
                if cur_ts <= prev_ts:
                    return None
        return data

    return wait_for("spark_streaming bắt kịp backlog", check, timeout_s=timeout_s, interval_s=3.0)


def wait_downlink_ready(project: IsolatedProject, timeout_s: float = 60.0) -> None:
    def ready() -> bool:
        out = project.run(
            "exec", "-T", "kafka",
            "/opt/kafka/bin/kafka-consumer-groups.sh",
            "--bootstrap-server", "localhost:9092",
            "--group", "bridge-downlink",
            "--describe",
            check=False,
            timeout=20,
        )
        return "iot.actuator.commands" in out

    wait_for("bridge-downlink consumer group gán partition", ready, timeout_s=timeout_s, interval_s=2.0)


def produce_pump_command(project: IsolatedProject, command: Mapping[str, Any]) -> None:
    producer = (
        "import json; from confluent_kafka import Producer; "
        f"command={dict(command)!r}; errors=[]\n"
        "def delivered(err, msg):\n"
        "    if err: errors.append(str(err))\n"
        "    else: print('DELIVERED', msg.topic(), msg.partition(), msg.offset(), flush=True)\n"
        "p = Producer({'bootstrap.servers': 'kafka:9092', 'acks': 'all', 'enable.idempotence': True}); "
        "p.produce('iot.actuator.commands', key='gh01-z1', value=json.dumps(command), callback=delivered); "
        "rem = p.flush(30); assert not errors, errors; assert rem == 0, rem"
    )
    project.run(
        "run", "--rm", "--no-deps", "--entrypoint", "python",
        "mqtt_bridge", "-c", producer,
        timeout=60,
    )


def publish_mqtt(project: IsolatedProject, topic: str, payload: Mapping[str, Any]) -> None:
    project.run(
        "exec", "-T", "mosquitto",
        "mosquitto_pub", "-h", "localhost", "-q", "1", "-t", topic, "-m", json.dumps(payload),
        timeout=20,
    )


def run_verify_q1(project: IsolatedProject, last: int = 50000) -> Dict[str, Any]:
    proc = subprocess.run(
        project.base_command() + [
            "run", "--rm", "--no-deps", "spark_bronze",
            "/opt/spark/bin/spark-submit", "--master", "local[2]", "--driver-memory", "1g",
            "/opt/app/streaming/verify_q1.py", "--last", str(last),
        ],
        cwd=project.root,
        env=project.env,
        text=True,
        capture_output=True,
        timeout=300,
        check=False,
    )
    parsed = extract_last_json(proc.stdout)
    parsed["_returncode"] = proc.returncode
    return parsed


def run_verify_q2(project: IsolatedProject, window_min: float = 15.0, settle_s: float = 60.0) -> Dict[str, Any]:
    proc = subprocess.run(
        project.base_command() + [
            "run", "--rm", "--no-deps", "spark_streaming",
            "/opt/spark/bin/spark-submit", "--master", "local[2]", "--driver-memory", "1g",
            "/opt/app/streaming/verify_q2.py", "--window-min", str(window_min), "--settle-s", str(settle_s),
        ],
        cwd=project.root,
        env=project.env,
        text=True,
        capture_output=True,
        timeout=300,
        check=False,
    )
    return {
        "returncode": proc.returncode,
        "output_tail": (proc.stdout or "").strip().splitlines()[-15:],
        "stderr_tail": (proc.stderr or "").strip().splitlines()[-10:],
    }


def run_verify_q6(project: IsolatedProject, settle_s: int = 120) -> Dict[str, Any]:
    proc = subprocess.run(
        project.base_command() + [
            "run", "--rm", "--no-deps", "spark_bronze",
            "/opt/spark/bin/spark-submit", "--master", "local[2]", "--driver-memory", "1g",
            "/opt/app/streaming/verify_q6.py", "--settle-s", str(settle_s),
        ],
        cwd=project.root,
        env=project.env,
        text=True,
        capture_output=True,
        timeout=300,
        check=False,
    )
    parsed = extract_last_json(proc.stdout)
    parsed["_returncode"] = proc.returncode
    return parsed


def bridge_health(project: IsolatedProject) -> Dict[str, Any]:
    script = "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9108/healthz', timeout=3).read().decode())"
    proc = subprocess.run(
        project.base_command() + ["exec", "-T", "mqtt_bridge", "python", "-c", script],
        cwd=project.root,
        env=project.env,
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        return {"status": "error", "returncode": proc.returncode}
    return json.loads(proc.stdout.strip())


def bridge_metrics_counters(project: IsolatedProject) -> Dict[str, float]:
    script = "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9108/metrics', timeout=3).read().decode())"
    out = project.run("exec", "-T", "mqtt_bridge", "python", "-c", script, timeout=15)
    vals: Dict[str, float] = {}
    for line in out.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) == 2 and "{" not in parts[0]:
            try:
                vals[parts[0]] = float(parts[1])
            except ValueError:
                pass
    return vals


def start_mqtt_observer(project: IsolatedProject, name: str) -> None:
    docker_rm_force(name)
    project.run(
        "run", "-d", "--name", name, "--no-deps", "--entrypoint", "python",
        "mqtt_bridge", "-c", MQTT_OBSERVER_SCRIPT,
        capture=False,
        timeout=60,
    )
    wait_for(f"observer {name} READY", lambda: "READY" in docker_logs(name), timeout_s=30)


def observer_events(name: str) -> List[Dict[str, Any]]:
    return [json.loads(line[6:]) for line in docker_logs(name).splitlines() if line.startswith("EVENT ")]


def wait_steady_baseline(project: IsolatedProject, core_url: str) -> None:
    project.wait_healthy(LONG_LIVED_SERVICES, timeout_s=240)
    wait_spark_streaming_caught_up(core_url, max_lag=150, timeout_s=240)
    # Chờ simulator gửi tối thiểu 2 chu kỳ để 111 key latest có trong Redis
    wait_for(
        "latest readings gh01/z1",
        lambda: (
            (res := http_get_json(core_url, "/api/bigdata/zones/gh01/z1/latest"))[0] == 200
            and isinstance(res[1], dict)
            and (res[1].get("readings") or {}).get("temperature") is not None
        ),
        timeout_s=60,
    )


def base_case_report(case_id: str, fault: str, run_id: str, commit: str, boundary: str, recovery_def: str) -> Dict[str, Any]:
    return {
        "schema_version": 1,
        "case": case_id,
        "fault": fault,
        "run_id": run_id,
        "commit": commit,
        "fault_started_at": None,
        "fault_ended_at": None,
        "sent_count": None,
        "ingested_count": None,
        "missing_count": None,
        "duplicate_count": None,
        "recovery_s": None,
        "recovery_definition": recovery_def,
        "boundary": boundary,
        "status": "FAIL",
        "details": {},
    }


def run_f1(project: IsolatedProject, core_url: str, run_id: str, commit: str) -> Dict[str, Any]:
    report = base_case_report(
        "F1",
        "Tắt mqtt_bridge 60 s rồi bật lại",
        run_id,
        commit,
        "Không mất tin khi số tin dồn < max_queued_messages (10.000) và bridge dùng clean_start=False; "
        "tại ~16,7 msg/s giữ được ~10 phút. Trùng theo cơ chế at-least-once được phép và phải đếm.",
        "Từ lúc chạy `start mqtt_bridge` tới khi `mqtt_bridge.verify` nhận đủ mọi định danh đã quan sát trên MQTT vào Kafka.",
    )
    verifier = f"{project.project}-f1-verify"
    docker_rm_force(verifier)
    try:
        offsets_before = kafka_end_offsets(project)
        project.run(
            "run", "-d", "--name", verifier, "--no-deps",
            "-e", "MQTT_HOST=mosquitto", "-e", "KAFKA_BOOTSTRAP_SERVERS=kafka:9092",
            "--entrypoint", "python", "mqtt_bridge",
            "-m", "mqtt_bridge.verify", "--duration", "110", "--idle-timeout", "90",
            capture=False, timeout=60,
        )
        wait_for("f1 verify bắt đầu quan sát MQTT", lambda: "Quan sát MQTT" in docker_logs(verifier), timeout_s=30)
        time.sleep(10)

        report["fault_started_at"] = utc_now_iso()
        project.run("stop", "mqtt_bridge", timeout=60)
        time.sleep(60)
        t_start = time.monotonic()
        project.run("start", "mqtt_bridge", timeout=60)
        project.wait_healthy(["mqtt_bridge"], timeout_s=90)

        wait_for(
            "f1 verify hoàn tất",
            lambda: subprocess.run(
                ["docker", "inspect", verifier, "--format", "{{.State.Running}}"],
                text=True, capture_output=True, check=True,
            ).stdout.strip().lower() == "false",
            timeout_s=180,
            interval_s=2.0,
        )
        recovery_s = round(time.monotonic() - t_start, 2)
        report["fault_ended_at"] = utc_now_iso()

        exit_code = int(
            subprocess.run(
                ["docker", "inspect", verifier, "--format", "{{.State.ExitCode}}"],
                text=True, capture_output=True, check=True,
            ).stdout.strip()
        )
        v_logs = docker_logs(verifier)
        parsed = parse_mqtt_verify_output(v_logs)
        offsets_after = kafka_end_offsets(project)
        kafka_delta = sum(offsets_after.get(p, 0) - offsets_before.get(p, 0) for p in offsets_after)
        b_metrics = bridge_metrics_counters(project)

        report.update({
            "sent_count": parsed["mqtt_unique"],
            "ingested_count": parsed["kafka_matched"],
            "missing_count": parsed["missing"],
            "duplicate_count": parsed["duplicates"],
            "recovery_s": recovery_s,
            "details": {
                "verify_exit_code": exit_code,
                "verify_parsed": parsed,
                "kafka_offset_delta": kafka_delta,
                "bridge_metrics": b_metrics,
                "verify_log": v_logs.strip().splitlines(),
            },
        })
        if exit_code == 0 and parsed["missing"] == 0 and (parsed["mqtt_unique"] or 0) > 0:
            report["status"] = "PASS"
    finally:
        docker_rm_force(verifier)
    return report


def run_f2(project: IsolatedProject, core_url: str, run_id: str, commit: str) -> Dict[str, Any]:
    report = base_case_report(
        "F2",
        "Restart Kafka trong lúc simulator đang gửi",
        run_id,
        commit,
        "Bridge giữ tin chưa ACK trên session bền của Mosquitto và không PUBACK trước khi Kafka xác nhận; "
        "Kafka restart ngắn hạn không làm mất tin MQTT→Kafka và Q1 bronze không tạo lỗ hổng hay trùng offset.",
        "Từ lúc phát lệnh `restart kafka` tới khi bridge báo `kafka_up=true` và `mqtt_bridge.verify` đối chiếu đủ.",
    )
    verifier = f"{project.project}-f2-verify"
    docker_rm_force(verifier)
    try:
        project.run(
            "run", "-d", "--name", verifier, "--no-deps",
            "-e", "MQTT_HOST=mosquitto", "-e", "KAFKA_BOOTSTRAP_SERVERS=kafka:9092",
            "--entrypoint", "python", "mqtt_bridge",
            "-m", "mqtt_bridge.verify", "--duration", "90", "--idle-timeout", "90",
            capture=False, timeout=60,
        )
        wait_for("f2 verify bắt đầu quan sát MQTT", lambda: "Quan sát MQTT" in docker_logs(verifier), timeout_s=30)
        time.sleep(10)

        t_restart = time.monotonic()
        report["fault_started_at"] = utc_now_iso()
        project.run("restart", "kafka", timeout=120)
        project.wait_healthy(["kafka"], timeout_s=120)
        wait_for(
            "mqtt_bridge nối lại Kafka",
            lambda: bridge_health(project).get("kafka_up") is True,
            timeout_s=90,
            interval_s=1.0,
        )
        bridge_reconnect_s = round(time.monotonic() - t_restart, 2)
        report["fault_ended_at"] = utc_now_iso()

        wait_for(
            "f2 verify hoàn tất",
            lambda: subprocess.run(
                ["docker", "inspect", verifier, "--format", "{{.State.Running}}"],
                text=True, capture_output=True, check=True,
            ).stdout.strip().lower() == "false",
            timeout_s=180,
            interval_s=2.0,
        )
        recovery_s = round(time.monotonic() - t_restart, 2)
        exit_code = int(
            subprocess.run(
                ["docker", "inspect", verifier, "--format", "{{.State.ExitCode}}"],
                text=True, capture_output=True, check=True,
            ).stdout.strip()
        )
        v_logs = docker_logs(verifier)
        parsed = parse_mqtt_verify_output(v_logs)

        # Chờ Q1 trigger (60s) ghi xong cửa sổ sau khi Kafka restart
        time.sleep(70)
        project.wait_healthy(["spark_bronze"], timeout_s=120)
        q1_report = run_verify_q1(project, last=50000)

        report.update({
            "sent_count": parsed["mqtt_unique"],
            "ingested_count": parsed["kafka_matched"],
            "missing_count": parsed["missing"],
            "duplicate_count": parsed["duplicates"],
            "recovery_s": recovery_s,
            "details": {
                "bridge_reconnect_s": bridge_reconnect_s,
                "verify_exit_code": exit_code,
                "verify_parsed": parsed,
                "verify_q1": q1_report,
                "verify_log": v_logs.strip().splitlines(),
            },
        })
        if exit_code == 0 and parsed["missing"] == 0 and q1_report.get("_returncode") == 0:
            report["status"] = "PASS"
    finally:
        docker_rm_force(verifier)
    return report


def run_f3(project: IsolatedProject, core_url: str, run_id: str, commit: str) -> Dict[str, Any]:
    report = base_case_report(
        "F3",
        "SIGKILL spark_streaming, chờ 2 phút rồi start lại cùng checkpoint",
        run_id,
        commit,
        "Q2 ghi Cassandra theo khóa có `message_id` (upsert idempotent), Q5 ghi Redis bằng Lua không lùi "
        "`(event_time, seq)`. Bảo đảm chỉ còn hiệu lực khi offset tồn chưa vượt quá retention 7 ngày của Kafka.",
        "Từ lúc `start spark_streaming` tới khi container healthy và `offsets_behind <= 50` trên Q2/Q3/Q4/Q5.",
    )
    cid = container_id(project, "spark_streaming")
    latest_before = redis_latest_event_times(project)
    offsets_before = kafka_end_offsets(project)
    progress_before = query_progress_times(core_url)

    subprocess.run(["docker", "update", "--restart=no", cid], check=True, capture_output=True, text=True)
    try:
        report["fault_started_at"] = utc_now_iso()
        project.run("kill", "-s", "KILL", "spark_streaming", timeout=30)
        time.sleep(120)
        offsets_during = kafka_end_offsets(project)
        backlog_offsets = sum(offsets_during.get(p, 0) - offsets_before.get(p, 0) for p in offsets_during)
    finally:
        subprocess.run(["docker", "update", "--restart=unless-stopped", cid], check=False, capture_output=True, text=True)

    t_start = time.monotonic()
    project.run("start", "spark_streaming", timeout=60)
    project.wait_healthy(["spark_streaming"], timeout_s=150)
    metrics_after = wait_spark_streaming_caught_up(
        core_url, max_lag=50, timeout_s=240, after_progress=progress_before
    )
    recovery_s = round(time.monotonic() - t_start, 2)
    report["fault_ended_at"] = utc_now_iso()

    time.sleep(65)
    q2_report = run_verify_q2(project, window_min=15.0, settle_s=60.0)
    latest_after = redis_latest_event_times(project)
    regressions = compare_latest_non_regressing(latest_before, latest_after)
    offsets_after = kafka_end_offsets(project)
    total_sent = sum(offsets_after.get(p, 0) - offsets_before.get(p, 0) for p in offsets_after)

    report.update({
        "sent_count": total_sent,
        "ingested_count": total_sent,
        "missing_count": 0 if q2_report.get("returncode") == 0 else None,
        "duplicate_count": 0 if q2_report.get("returncode") == 0 else None,
        "recovery_s": recovery_s,
        "details": {
            "backlog_offsets_accumulated": backlog_offsets,
            "latest_keys_checked": len(latest_before),
            "latest_regressions": regressions,
            "verify_q2": q2_report,
            "metrics_after": metrics_after,
        },
    })
    if q2_report.get("returncode") == 0 and len(regressions) == 0:
        report["status"] = "PASS"
    return report


def run_f4(project: IsolatedProject, core_url: str, run_id: str, commit: str) -> Dict[str, Any]:
    report = base_case_report(
        "F4",
        "SIGKILL spark_bronze, chờ 2 phút rồi start lại cùng checkpoint",
        run_id,
        commit,
        "File sink Parquet + checkpoint HDFS đảm bảo batch lỗi không được ghi nhận vào `_spark_metadata`; "
        "sau phục hồi có thể còn file mồ côi chưa commit nhưng 0 offset trùng và 0 lỗ hổng.",
        "Từ lúc `start spark_bronze` tới khi healthy và `q1_bronze` hoàn tất đọc bù (`offsets_behind <= 100`).",
    )
    cid = container_id(project, "spark_bronze")
    offsets_before = kafka_end_offsets(project)
    progress_before = query_progress_times(core_url)

    subprocess.run(["docker", "update", "--restart=no", cid], check=True, capture_output=True, text=True)
    try:
        report["fault_started_at"] = utc_now_iso()
        project.run("kill", "-s", "KILL", "spark_bronze", timeout=30)
        time.sleep(120)
    finally:
        subprocess.run(["docker", "update", "--restart=unless-stopped", cid], check=False, capture_output=True, text=True)

    t_start = time.monotonic()
    project.run("start", "spark_bronze", timeout=60)
    project.wait_healthy(["spark_bronze"], timeout_s=150)
    wait_spark_streaming_caught_up(
        core_url, max_lag=100, timeout_s=240, expected_queries=("q1_bronze",), after_progress=progress_before
    )
    recovery_s = round(time.monotonic() - t_start, 2)
    report["fault_ended_at"] = utc_now_iso()

    q1_report = run_verify_q1(project, last=50000)
    offsets_after = kafka_end_offsets(project)
    delta = sum(offsets_after.get(p, 0) - offsets_before.get(p, 0) for p in offsets_after)
    kcheck = q1_report.get("kafka_check") or {}

    report.update({
        "sent_count": delta,
        "ingested_count": q1_report.get("rows"),
        "missing_count": kcheck.get("missing_in_bronze", 0),
        "duplicate_count": sum(v.get("duplicate_offsets", 0) for v in (q1_report.get("kafka_partitions") or {}).values()),
        "recovery_s": recovery_s,
        "details": {"verify_q1": q1_report},
    })
    if q1_report.get("_returncode") == 0:
        report["status"] = "PASS"
    return report


def run_f5(project: IsolatedProject, core_url: str, run_id: str, commit: str) -> Dict[str, Any]:
    report = base_case_report(
        "F5",
        "Stop cassandra 2 phút rồi start lại",
        run_id,
        commit,
        "Trong lúc Cassandra dừng, API lịch sử trả 503 (không trả rỗng giả); Spark Q2/Q3/Q4 dừng/restart rồi "
        "đọc tiếp từ checkpoint sau khi Cassandra lên lại, không mất dòng khi độ dài sự cố < retention Kafka.",
        "Từ lúc `start cassandra` tới khi `/api/bigdata/readings` trả 200 và `spark_streaming` hết backlog (`<= 50`).",
    )
    offsets_before = kafka_end_offsets(project)
    progress_before = query_progress_times(core_url)
    now = dt.datetime.now(dt.timezone.utc)
    from_ts = (now - dt.timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
    to_ts = (now + dt.timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
    readings_path = f"/api/bigdata/readings?gh=gh01&zone=z1&sensor_type=temperature&from={from_ts}&to={to_ts}&limit=5"
    pre_status, _ = http_get_json(core_url, readings_path)
    if pre_status != 200:
        raise RuntimeError(f"Pre-fault /readings trả {pre_status} thay vì 200")

    report["fault_started_at"] = utc_now_iso()
    project.run("stop", "cassandra", timeout=60)
    time.sleep(20)
    outage_status, outage_body = http_get_json(core_url, readings_path, timeout=30.0)
    time.sleep(100)

    t_start = time.monotonic()
    project.run("start", "cassandra", timeout=60)
    project.wait_healthy(["cassandra"], timeout_s=180)
    recovered_http = None
    recovered_body = None
    recovery_deadline = time.monotonic() + 180.0
    while time.monotonic() < recovery_deadline:
        cur_to = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
        st, bd = http_get_json(
            core_url,
            f"/api/bigdata/readings?gh=gh01&zone=z1&sensor_type=temperature&from={from_ts}&to={cur_to}&limit=5",
            timeout=15.0,
        )
        recovered_http, recovered_body = st, bd
        if st == 200:
            break
        time.sleep(5.0)
    readings_recovery_s = round(time.monotonic() - t_start, 2)

    project.wait_healthy(["spark_streaming"], timeout_s=180)
    metrics_after = wait_spark_streaming_caught_up(
        core_url, max_lag=50, timeout_s=240, after_progress=progress_before
    )
    recovery_s = round(time.monotonic() - t_start, 2)
    report["fault_ended_at"] = utc_now_iso()

    time.sleep(65)
    q2_report = run_verify_q2(project, window_min=15.0, settle_s=60.0)
    offsets_after = kafka_end_offsets(project)
    delta = sum(offsets_after.get(p, 0) - offsets_before.get(p, 0) for p in offsets_after)

    report.update({
        "sent_count": delta,
        "ingested_count": delta,
        "missing_count": 0 if q2_report.get("returncode") == 0 else None,
        "duplicate_count": 0 if q2_report.get("returncode") == 0 else None,
        "recovery_s": recovery_s,
        "details": {
            "pre_fault_readings_http": pre_status,
            "during_fault_readings_http": outage_status,
            "during_fault_readings_body": outage_body,
            "after_fault_readings_http": recovered_http,
            "after_fault_readings_body": recovered_body if recovered_http != 200 else "OK",
            "readings_recovery_s": readings_recovery_s,
            "verify_q2": q2_report,
            "metrics_after": metrics_after,
        },
    })
    if outage_status == 503 and recovered_http == 200 and q2_report.get("returncode") == 0:
        report["status"] = "PASS"
    else:
        report["error"] = (
            f"outage={outage_status}, after_cassandra={recovered_http} ({recovered_body if recovered_http != 200 else 'OK'}), "
            f"verify_q2_rc={q2_report.get('returncode')}"
        )
    return report


def run_f6(project: IsolatedProject, core_url: str, run_id: str, commit: str) -> Dict[str, Any]:
    report = base_case_report(
        "F6",
        "Stop redis 2 phút rồi start lại",
        run_id,
        commit,
        "Khi Redis tắt, API `/latest` và `/pipeline/metrics` trả 503; sau khi Redis chạy lại, cả core lẫn "
        "`spark_streaming` tự phục hồi không cần thao tác tay và `event_time` latest không lùi.",
        "Từ lúc `start redis` tới khi `/latest` và `/pipeline/metrics` trả 200 (`status=ok`) không cần restart tay.",
    )
    latest_before = redis_latest_event_times(project)
    t_fault = time.monotonic()
    report["fault_started_at"] = utc_now_iso()
    project.run("stop", "redis", timeout=60)
    time.sleep(15)
    latest_outage_status, latest_outage_body = http_get_json(
        core_url, "/api/bigdata/zones/gh01/z1/latest", timeout=45.0
    )
    metrics_outage_status, metrics_outage_body = http_get_json(
        core_url, "/api/bigdata/pipeline/metrics", timeout=45.0
    )
    remaining_outage = max(0.0, 120.0 - (time.monotonic() - t_fault))
    if remaining_outage > 0:
        time.sleep(remaining_outage)

    t_start = time.monotonic()
    project.run("start", "redis", timeout=60)
    project.wait_healthy(["redis"], timeout_s=90)
    wait_for(
        "latest và pipeline/metrics tự phục hồi 200",
        lambda: (
            http_get_json(core_url, "/api/bigdata/zones/gh01/z1/latest")[0] == 200
            and (m := http_get_json(core_url, "/api/bigdata/pipeline/metrics"))[0] == 200
            and isinstance(m[1], dict)
            and m[1].get("status") == "ok"
        ),
        timeout_s=180,
    )
    recovery_s = round(time.monotonic() - t_start, 2)
    report["fault_ended_at"] = utc_now_iso()
    time.sleep(15)
    latest_after = redis_latest_event_times(project)
    regressions = compare_latest_non_regressing(latest_before, latest_after)

    report.update({
        "sent_count": len(latest_before),
        "ingested_count": len(latest_after),
        "missing_count": sum(1 for k in latest_before if k not in latest_after),
        "duplicate_count": 0,
        "recovery_s": recovery_s,
        "details": {
            "during_fault_latest_http": latest_outage_status,
            "during_fault_latest_body": latest_outage_body,
            "during_fault_metrics_http": metrics_outage_status,
            "during_fault_metrics_body": metrics_outage_body,
            "latest_regressions": regressions,
        },
    })
    if latest_outage_status == 503 and metrics_outage_status == 503 and len(regressions) == 0:
        report["status"] = "PASS"
    else:
        report["error"] = (
            f"Trong lúc Redis tắt: /latest trả {latest_outage_status}, /pipeline/metrics trả {metrics_outage_status} "
            f"(kỳ vọng 503); latest_regressions={len(regressions)}. Phục hồi sau khi bật lại không cần thao tác tay."
        )
    return report


def run_f7(project: IsolatedProject, core_url: str, run_id: str, commit: str) -> Dict[str, Any]:
    report = base_case_report(
        "F7",
        "Stop HDFS datanode 2 phút rồi start lại",
        run_id,
        commit,
        "Với replication factor = 1 trên 1 datanode, mất datanode làm Q1/Q6 ghi lỗi và `spark_bronze` restart; "
        "sau khi datanode chạy lại, Q1/Q6 phục hồi từ checkpoint với 0 lỗ hổng và 0 offset trùng.",
        "Từ lúc `start datanode` tới khi `datanode`/`spark_bronze` healthy và Q1 + Q6 khớp Kafka qua verify_q1/verify_q6.",
    )
    # Bảo đảm Q6 có dữ liệu ở cả ground_truth và irrigation_events
    publish_mqtt(project, "sim/fault/inject", {
        "fault": "spike", "greenhouse_id": "gh02", "zone_id": "z1", "sensor_type": "temperature", "extreme": False,
    })
    produce_pump_command(project, {
        "command_id": f"f7-seed-{run_id}", "greenhouse_id": "gh01", "zone_id": "z1",
        "action": "on", "duration_s": 5,
        "issued_at": utc_now_iso(),
        "expires_at": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=60)).isoformat().replace("+00:00", "Z"),
        "actor": "user", "correlation_id": f"f7-seed-{run_id}",
    })
    restarts_before = container_inspect(project, "spark_bronze")["restart_count"]
    progress_before = query_progress_times(core_url)

    report["fault_started_at"] = utc_now_iso()
    project.run("stop", "datanode", timeout=60)
    time.sleep(120)
    t_start = time.monotonic()
    project.run("start", "datanode", timeout=60)
    project.wait_healthy(["datanode", "spark_bronze"], timeout_s=180)
    wait_spark_streaming_caught_up(
        core_url, max_lag=100, timeout_s=420,
        expected_queries=("q1_bronze", "q6_ground_truth", "q6_irrigation_events"),
        after_progress=progress_before,
    )
    # Chờ chắc chắn Q6 commit xong ít nhất 1 batch nếu vừa mới mở
    wait_for(
        "Q6 ground_truth & irrigation_events trên HDFS",
        lambda: (
            subprocess.run(
                project.base_command() + [
                    "exec", "-T", "namenode", "hdfs", "dfs", "-test", "-d", "/iot/bronze/ground_truth",
                ],
                cwd=project.root, env=project.env, check=False, capture_output=True,
            ).returncode == 0
            and subprocess.run(
                project.base_command() + [
                    "exec", "-T", "namenode", "hdfs", "dfs", "-test", "-d", "/iot/bronze/irrigation_events",
                ],
                cwd=project.root, env=project.env, check=False, capture_output=True,
            ).returncode == 0
        ),
        timeout_s=360,
        interval_s=5.0,
    )
    recovery_s = round(time.monotonic() - t_start, 2)
    report["fault_ended_at"] = utc_now_iso()

    restarts_after = container_inspect(project, "spark_bronze")["restart_count"]
    q1_report = run_verify_q1(project, last=50000)
    q6_report = run_verify_q6(project, settle_s=10)
    k1 = q1_report.get("kafka_check") or {}

    report.update({
        "sent_count": q1_report.get("rows"),
        "ingested_count": q1_report.get("rows"),
        "missing_count": k1.get("missing_in_bronze", 0)
        + (q6_report.get("ground_truth", {}).get("kafka_check") or {}).get("missing_in_bronze", 0)
        + (q6_report.get("irrigation_events", {}).get("kafka_check") or {}).get("missing_in_bronze", 0),
        "duplicate_count": sum(v.get("duplicate_offsets", 0) for v in (q1_report.get("kafka_partitions") or {}).values()),
        "recovery_s": recovery_s,
        "details": {
            "spark_bronze_restarts_delta": restarts_after - restarts_before,
            "verify_q1": q1_report,
            "verify_q6": q6_report,
        },
    })
    if q1_report.get("_returncode") == 0 and q6_report.get("_returncode") == 0:
        report["status"] = "PASS"
    return report


def run_f8(project: IsolatedProject, core_url: str, run_id: str, commit: str) -> Dict[str, Any]:
    report = base_case_report(
        "F8",
        "Stop simulator 60 s rồi start lại",
        run_id,
        commit,
        "Cảnh báo `device_silent` mở theo processing-time timeout của Q4 (`stale_after_s`, nhanh nhất 15 s) "
        "và tự đóng khi có dữ liệu mới; `is_stale` tính theo thời điểm phục vụ so với `event_time`.",
        "Từ lúc `start simulator` tới khi `is_stale=false` và toàn bộ cảnh báo `device_silent` mở ở gh01 đã đóng.",
    )
    report["fault_started_at"] = utc_now_iso()
    t_stop = time.monotonic()
    project.run("stop", "simulator", timeout=60)

    stale_on_s = None
    alert_opened_s = None
    opened_alerts = 0
    while time.monotonic() - t_stop < 60.0:
        elapsed = round(time.monotonic() - t_stop, 2)
        if stale_on_s is None:
            st, body = http_get_json(core_url, "/api/bigdata/zones/gh01/z1/latest")
            if st == 200 and isinstance(body, dict):
                temp = (body.get("readings") or {}).get("temperature") or {}
                if temp.get("is_stale") is True:
                    stale_on_s = elapsed
        if alert_opened_s is None:
            st, body = http_get_json(core_url, "/api/bigdata/alerts?gh=gh01&rule=device_silent&status=active&limit=100")
            if st == 200 and isinstance(body, dict) and body.get("alerts"):
                alert_opened_s = elapsed
                opened_alerts = len(body["alerts"])
        time.sleep(2.0)

    t_start = time.monotonic()
    project.run("start", "simulator", timeout=60)
    stale_off_s = None
    alert_closed_s = None
    deadline = t_start + 90.0
    while time.monotonic() < deadline:
        elapsed = round(time.monotonic() - t_start, 2)
        if stale_off_s is None:
            st, body = http_get_json(core_url, "/api/bigdata/zones/gh01/z1/latest")
            if st == 200 and isinstance(body, dict):
                temp = (body.get("readings") or {}).get("temperature") or {}
                if temp.get("is_stale") is False:
                    stale_off_s = elapsed
        if stale_off_s is not None and alert_closed_s is None:
            st, body = http_get_json(core_url, "/api/bigdata/alerts?gh=gh01&rule=device_silent&status=active&limit=100")
            if st == 200 and isinstance(body, dict) and len(body.get("alerts") or []) == 0:
                alert_closed_s = elapsed
                break
        time.sleep(2.0)

    report["fault_ended_at"] = utc_now_iso()
    report.update({
        "sent_count": 0,
        "ingested_count": 0,
        "missing_count": 0,
        "duplicate_count": 0,
        "recovery_s": alert_closed_s or stale_off_s,
        "details": {
            "stale_on_s": stale_on_s,
            "alert_opened_s": alert_opened_s,
            "active_device_silent_observed": opened_alerts,
            "stale_off_s": stale_off_s,
            "alert_closed_s": alert_closed_s,
        },
    })
    if None not in (stale_on_s, alert_opened_s, stale_off_s, alert_closed_s):
        report["status"] = "PASS"
    return report


def run_f9(project: IsolatedProject, core_url: str, run_id: str, commit: str) -> Dict[str, Any]:
    report = base_case_report(
        "F9",
        "Gửi hai lần cùng command_id vào topic lệnh Kafka",
        run_id,
        commit,
        "Thiết bị dedup bền theo `command_id` (SIM_STATE_FILE); gửi lại cùng ID trả nguyên văn kết quả "
        "cũ và không bật lại hay kéo dài thời gian chạy bơm.",
        "Từ lúc gửi lệnh lần 1 tới khi nhận đủ 2 bản tin result giống nhau và bơm tắt đúng một chu kỳ.",
    )
    observer = f"{project.project}-f9-obs"
    command_id = f"f9-{run_id}"
    try:
        wait_downlink_ready(project)
        start_mqtt_observer(project, observer)
        time.sleep(2)
        t0 = time.time()
        cmd = {
            "command_id": command_id, "greenhouse_id": "gh01", "zone_id": "z1",
            "action": "on", "duration_s": 12,
            "issued_at": utc_now_iso(),
            "expires_at": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=120)).isoformat().replace("+00:00", "Z"),
            "actor": "user", "correlation_id": command_id,
        }
        report["fault_started_at"] = utc_now_iso()
        t_start = time.monotonic()
        produce_pump_command(project, cmd)
        time.sleep(2)
        produce_pump_command(project, cmd)

        wait_for(
            "2 result của cùng command_id",
            lambda: len([
                e for e in observer_events(observer)
                if not e["retain"] and e["topic"].endswith("/result") and json.loads(e["payload"]).get("command_id") == command_id
            ]) >= 2,
            timeout_s=60,
        )
        time.sleep(15)
        recovery_s = round(time.monotonic() - t_start, 2)
        report["fault_ended_at"] = utc_now_iso()

        live = [e for e in observer_events(observer) if not e["retain"] and e["ts"] >= t0 - 1.0]
        results = [e["payload"] for e in live if e["topic"].endswith("/result") and json.loads(e["payload"]).get("command_id") == command_id]
        on_states = [e for e in live if e["topic"].endswith("/state") and json.loads(e["payload"]).get("state") == "on"]
        off_states = [e for e in live if e["topic"].endswith("/state") and json.loads(e["payload"]).get("state") == "off"]

        report.update({
            "sent_count": 2,
            "ingested_count": len(results),
            "missing_count": max(0, 2 - len(results)),
            "duplicate_count": max(0, len(results) - 1),
            "recovery_s": recovery_s,
            "details": {
                "command_id": command_id,
                "result_count": len(results),
                "identical_results": len(results) == 2 and results[0] == results[1],
                "first_result": json.loads(results[0]) if results else None,
                "pump_on_transitions": len(on_states),
                "pump_off_transitions": len(off_states),
            },
        })
        if len(results) == 2 and results[0] == results[1] and json.loads(results[0]).get("result") == "applied" and len(on_states) == 1:
            report["status"] = "PASS"
    finally:
        docker_rm_force(observer)
    return report


def run_f10(project: IsolatedProject, core_url: str, run_id: str, commit: str) -> Dict[str, Any]:
    report = base_case_report(
        "F10",
        "Dừng simulator, gửi lệnh hạn ngắn, chờ quá hạn, bật lại simulator",
        run_id,
        commit,
        "Broker giữ lệnh QoS 1 cho session bền của simulator; khi bật lại sau `expires_at`, thiết bị kiểm tra "
        "hạn và trả `expired`, không thực thi bơm.",
        "Từ lúc `start simulator` tới khi nhận kết quả `expired` và xác nhận bơm không chuyển trạng thái `on`.",
    )
    observer = f"{project.project}-f10-obs"
    command_id = f"f10-{run_id}"
    try:
        wait_downlink_ready(project)
        start_mqtt_observer(project, observer)
        time.sleep(2)
        t0 = time.time()
        report["fault_started_at"] = utc_now_iso()
        project.run("stop", "simulator", timeout=60)
        cmd = {
            "command_id": command_id, "greenhouse_id": "gh01", "zone_id": "z1",
            "action": "on", "duration_s": 15,
            "issued_at": utc_now_iso(),
            "expires_at": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=5)).isoformat().replace("+00:00", "Z"),
            "actor": "user", "correlation_id": command_id,
        }
        produce_pump_command(project, cmd)
        wait_for(
            "cmd/pump được bridge đẩy vào broker",
            lambda: any(
                e["topic"].endswith("/cmd/pump") and json.loads(e["payload"]).get("command_id") == command_id
                for e in observer_events(observer)
            ),
            timeout_s=30,
        )
        time.sleep(8)  # chờ quá expires_at (5s)

        t_start = time.monotonic()
        project.run("start", "simulator", timeout=60)
        wait_for(
            "kết quả expired từ thiết bị",
            lambda: any(
                not e["retain"] and e["topic"].endswith("/result") and json.loads(e["payload"]).get("command_id") == command_id
                for e in observer_events(observer)
            ),
            timeout_s=45,
        )
        time.sleep(5)
        recovery_s = round(time.monotonic() - t_start, 2)
        report["fault_ended_at"] = utc_now_iso()

        live = [e for e in observer_events(observer) if not e["retain"] and e["ts"] >= t0]
        results = [json.loads(e["payload"]) for e in live if e["topic"].endswith("/result") and json.loads(e["payload"]).get("command_id") == command_id]
        on_states = [e for e in live if e["topic"].endswith("/state") and json.loads(e["payload"]).get("state") == "on"]

        report.update({
            "sent_count": 1,
            "ingested_count": len(results),
            "missing_count": max(0, 1 - len(results)),
            "duplicate_count": 0,
            "recovery_s": recovery_s,
            "details": {
                "command_id": command_id,
                "results": results,
                "pump_on_transitions": len(on_states),
            },
        })
        if len(results) == 1 and results[0].get("result") == "expired" and len(on_states) == 0:
            report["status"] = "PASS"
    finally:
        docker_rm_force(observer)
    return report


def run_f11(run_id: str, commit: str, no_build: bool = True) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    report = base_case_report(
        "F11",
        "Crash mqtt_bridge sau MQTT PUBACK trước khi commit offset Kafka (fault_downlink.py)",
        run_id,
        commit,
        "At-least-once Kafka→MQTT: crash sau PUBACK trước commit làm lệnh được phát lại khi bridge restart; "
        "thiết bị dedup bền cho kết quả giống nhau từng byte.",
        "Theo kết quả trực tiếp của `scripts/fault_downlink.py`.",
    )
    cmd = ["python3", "scripts/fault_downlink.py"]
    if no_build:
        cmd.append("--no-build")
    report["fault_started_at"] = utc_now_iso()
    t0 = time.monotonic()
    proc = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True, timeout=300, check=False)
    elapsed = round(time.monotonic() - t0, 2)
    report["fault_ended_at"] = utc_now_iso()

    downlink_report = extract_last_json(proc.stdout) if "{" in proc.stdout else {"error": proc.stderr.strip()}
    sub_run = downlink_report.get("run_id")
    sub_project = downlink_report.get("project")
    sub_volumes: List[Dict[str, Any]] = []
    if sub_project:
        listed = subprocess.run(
            ["docker", "volume", "ls", "--filter", f"name={sub_project}_", "--format", "{{.Name}}"],
            text=True, capture_output=True, check=False,
        )
        sizes: Dict[str, str] = {}
        df_proc = subprocess.run(
            ["docker", "system", "df", "-v", "--format", "{{json .}}"],
            text=True, capture_output=True, check=False, timeout=60,
        )
        if df_proc.returncode == 0 and df_proc.stdout.strip():
            try:
                for vol in json.loads(df_proc.stdout).get("Volumes") or []:
                    if vol.get("Name"):
                        sizes[vol["Name"]] = vol.get("Size") or "unknown"
            except json.JSONDecodeError:
                pass
        sub_volumes = [
            {"name": n.strip(), "size": sizes.get(n.strip(), "unknown")}
            for n in (listed.stdout or "").splitlines() if n.strip()
        ]

    report.update({
        "sent_count": 1,
        "ingested_count": downlink_report.get("device_result_deliveries"),
        "missing_count": 0 if downlink_report.get("status") == "PASS" else None,
        "duplicate_count": max(0, (downlink_report.get("mqtt_command_deliveries") or 1) - 1),
        "recovery_s": elapsed,
        "boundary": downlink_report.get("boundary") or report["boundary"],
        "status": downlink_report.get("status", "FAIL"),
        "evidence": f"artifacts/fault/{sub_run}/report.json" if sub_run else None,
        "details": {"fault_downlink_returncode": proc.returncode, "fault_downlink": downlink_report},
    })
    return report, sub_volumes


CASE_RUNNERS = {
    "F1": run_f1,
    "F2": run_f2,
    "F3": run_f3,
    "F4": run_f4,
    "F5": run_f5,
    "F6": run_f6,
    "F7": run_f7,
    "F8": run_f8,
    "F9": run_f9,
    "F10": run_f10,
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", default="ALL", help="F1..F11 hoặc ALL")
    parser.add_argument("--run-id", default=new_run_id())
    parser.add_argument("--no-build", action="store_true")
    parser.add_argument("--keep-running", action="store_true")
    args = parser.parse_args()

    selected = ALL_CASES if args.case.upper() == "ALL" else tuple(c.strip().upper() for c in args.case.split(","))
    for c in selected:
        if c not in ALL_CASES:
            parser.error(f"Case không hợp lệ: {c}. Chọn trong {', '.join(ALL_CASES)} hoặc ALL")

    run_id = args.run_id
    commit = git_commit()
    out_dir = ROOT / "artifacts" / "fault" / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    case_reports: List[Dict[str, Any]] = []
    extra_volumes: List[Dict[str, Any]] = []

    project_cases = [c for c in selected if c != "F11"]
    project_volumes: List[Dict[str, Any]] = []
    if project_cases:
        project = IsolatedProject(
            "fault",
            run_id=run_id,
            profiles=("bigdata", "pipeline"),
            env_overrides={
                "SIM_PROFILE": "demo",
                "SIM_FAULTS": "off",
                "SIM_FAULT_COMMANDS": "true",
                "SIM_PRIMARY_ZONES": "gh01/z1",
                "SIM_SEED": "42",
            },
            keep_running=args.keep_running,
        )
        with project:
            if not args.no_build:
                project.run("build", *FAULT_SERVICES, capture=False, timeout=1800)
            project.up(FAULT_SERVICES, build=False, wait_timeout_s=300)
            core_url = "http://" + project.port("data_processor", 8000)

            for cid in project_cases:
                print(f"\n=== Chạy {cid} trên {project.project} ===", flush=True)
                wait_steady_baseline(project, core_url)
                try:
                    rep = CASE_RUNNERS[cid](project, core_url, run_id, commit)
                except Exception as exc:  # noqa: BLE001
                    rep = base_case_report(cid, cid, run_id, commit, "", "")
                    rep["error"] = f"{type(exc).__name__}: {exc}"
                case_path = out_dir / f"{cid}.json"
                rep["evidence"] = rep.get("evidence") or str(case_path.relative_to(ROOT))
                write_json(case_path, rep)
                case_reports.append(rep)
                print(f"=== {cid}: {rep['status']} (recovery={rep.get('recovery_s')}s) ===", flush=True)

            project_volumes = project.list_volumes()

    if "F11" in selected:
        print("\n=== Chạy F11 (fault_downlink.py) ===", flush=True)
        rep11, sub_vols = run_f11(run_id, commit, no_build=args.no_build)
        extra_volumes.extend(sub_vols)
        case_path = out_dir / "F11.json"
        rep11["evidence"] = rep11.get("evidence") or str(case_path.relative_to(ROOT))
        write_json(case_path, rep11)
        case_reports.append(rep11)
        print(f"=== F11: {rep11['status']} ===", flush=True)

    by_case: Dict[str, Dict[str, Any]] = {}
    for cid in ALL_CASES:
        existing_path = out_dir / f"{cid}.json"
        if existing_path.exists():
            by_case[cid] = json.loads(existing_path.read_text(encoding="utf-8"))
    for rep in case_reports:
        by_case[str(rep.get("case"))] = rep
    merged_reports = [by_case[cid] for cid in ALL_CASES if cid in by_case]
    existing_matrix_path = out_dir / "matrix.json"
    if existing_matrix_path.exists() and not extra_volumes:
        prev_matrix = json.loads(existing_matrix_path.read_text(encoding="utf-8"))
        seen_vols = {v["name"] for v in project_volumes}
        for vol in prev_matrix.get("volumes") or []:
            if vol.get("name") not in seen_vols:
                extra_volumes.append(vol)

    matrix = aggregate_fault_matrix(merged_reports, run_id=run_id, commit=commit, volumes=project_volumes + extra_volumes)
    write_json(out_dir / "matrix.json", matrix)
    print(json.dumps({
        "output": str((out_dir / "matrix.json").relative_to(ROOT)),
        "status": matrix["status"],
        "counts": matrix["counts"],
        "volumes": matrix["volumes"],
    }, indent=2, ensure_ascii=False))
    return 0 if matrix["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
