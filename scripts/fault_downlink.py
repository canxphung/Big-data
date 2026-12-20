#!/usr/bin/env python3
"""Crash downlink giữa PUBACK và Kafka commit trên Compose project/volume riêng."""
import argparse
import json
import os
import pathlib
import secrets
import subprocess
import tempfile
import time
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[1]

OBSERVER = r'''
import json, time
import paho.mqtt.client as mqtt
client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="downlink-fault-observer",
                     protocol=mqtt.MQTTv5)
def on_connect(c, *_):
    c.subscribe("greenhouse/gh01/z1/cmd/pump", qos=1)
    c.subscribe("greenhouse/gh01/z1/actuator/pump/result", qos=1)
    print("READY", flush=True)
def on_message(_c, _u, message):
    print("EVENT " + json.dumps({"topic": message.topic, "payload": message.payload.decode()}), flush=True)
client.on_connect = on_connect
client.on_message = on_message
client.connect("mosquitto", 1883)
client.loop_start()
while True:
    time.sleep(1)
'''

CRASH_BEFORE_COMMIT = r'''
import os
from mqtt_bridge.downlink import DownlinkBridge
original_step = DownlinkBridge.step
ticks = 0
assigned = False
def crash_before_commit(self):
    global ticks, assigned
    if self._held is not None and self._held[2] is not None and self._held[2].is_published():
        print("CRASH_AFTER_PUBACK_BEFORE_COMMIT", flush=True)
        os._exit(70)
    before = self._held
    result = original_step(self)
    if before is None and self._held is not None:
        print("KAFKA_COMMAND_POLLED", self._held[0].partition(), self._held[0].offset(), flush=True)
    elif before is not None and before[2] is None and self._held is not None and self._held[2] is not None:
        print("MQTT_PUBLISH_CALLED", self._held[1], flush=True)
    if not assigned and self.consumer.assignment():
        assigned = True
        print("DOWNLINK_ASSIGNED", flush=True)
    ticks += 1
    if ticks % 100 == 0:
        print("DOWNLINK_TICK", "held=" + str(self._held is not None), "connected=" + str(self.is_connected()),
              "position=" + str(self.consumer.position(self.consumer.assignment())), flush=True)
    return result
DownlinkBridge.step = crash_before_commit
from mqtt_bridge.__main__ import main
raise SystemExit(main())
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-build", action="store_true")
    parser.add_argument("--keep-running", action="store_true")
    args = parser.parse_args()
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    project = "downlink-fault-" + run_id.lower()
    report_dir = ROOT / "artifacts" / "fault" / run_id
    report_dir.mkdir(parents=True)
    report = {"run_id": run_id, "project": project, "status": "FAIL", "volumes_retained": True}

    with tempfile.TemporaryDirectory(prefix="downlink-fault-") as temp:
        temp = pathlib.Path(temp)
        env_file = temp / ".env"
        env_file.write_text(f"JWT_SECRET={secrets.token_hex(32)}\nMONGO_PASSWORD={secrets.token_hex(24)}\n"
                            "SIM_FAULTS=off\nSIM_PRIMARY_ZONES=gh01/z1\n")
        overlay = temp / "fault.yaml"
        overlay.write_text("services:\n  mosquitto:\n    ports: !override []\n  kafka:\n    ports: !override []\n")
        env = os.environ.copy()
        for key in ("COMPOSE_PROFILES", "COMPOSE_FILE", "COMPOSE_ENV_FILES", "JWT_SECRET", "MONGO_PASSWORD"):
            env.pop(key, None)
        for key in [k for k in env if k.startswith(("KAFKA_", "REDIS_", "CASSANDRA_", "LAKE_"))]:
            del env[key]  # không để project thử ghi vào dịch vụ cloud đặt sẵn trong shell
        compose = ["docker", "compose", "--project-name", project, "--env-file", str(env_file),
                   "-f", str(ROOT / "compose.yaml"), "-f", str(overlay), "--profile", "pipeline"]

        def run(*command, capture=True, timeout=120, check=True):
            result = subprocess.run(compose + list(command), cwd=ROOT, env=env, text=True,
                                    capture_output=capture, timeout=timeout, check=check)
            return result.stdout if capture else ""

        def logs(name):
            result = subprocess.run(["docker", "logs", name], text=True, capture_output=True, check=False)
            return result.stdout + result.stderr

        def events(name):
            return [json.loads(line[6:]) for line in logs(name).splitlines() if line.startswith("EVENT ")]

        def wait_for(name, predicate, timeout_s=90):
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                if predicate():
                    return
                time.sleep(1)
            raise RuntimeError(f"Hết thởi gian chờ {name}")

        observer = project + "-observer"
        crasher = project + "-crash-before-commit"
        try:
            if not args.no_build:
                run("build", "mqtt_bridge", "simulator", capture=False, timeout=1200)
            run("up", "-d", "--wait", "--wait-timeout", "180", "mosquitto", "kafka", "kafka_init",
                capture=False, timeout=240)
            wait_for("Kafka topics", lambda: "iot.actuator.results" in run(
                "exec", "-T", "kafka", "/opt/kafka/bin/kafka-topics.sh",
                "--bootstrap-server", "localhost:9092", "--list", check=False), 60)
            run("run", "-d", "--name", observer, "--no-deps", "--entrypoint", "python",
                "mqtt_bridge", "-c", OBSERVER, capture=False)
            wait_for("observer MQTT", lambda: "READY" in logs(observer), 30)
            run("run", "-d", "--name", crasher, "--no-deps", "--entrypoint", "python",
                "mqtt_bridge", "-c", CRASH_BEFORE_COMMIT, capture=False)
            run("up", "-d", "--no-deps", "simulator", capture=False)
            wait_for("consumer downlink assignment", lambda: "DOWNLINK_ASSIGNED" in logs(crasher), 30)
            time.sleep(2)

            command = {
                "command_id": "fault-" + run_id,
                "greenhouse_id": "gh01", "zone_id": "z1", "action": "on", "duration_s": 30,
                "issued_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 120)),
                "actor": "user", "correlation_id": "fault-" + run_id,
            }
            producer = ("import json; from confluent_kafka import Producer; "
                        f"command={command!r}; "
                        "errors=[]\n"
                        "def delivered(err, message):\n"
                        "    if err: errors.append(str(err))\n"
                        "    else: print('DELIVERED', message.topic(), message.partition(), message.offset(), flush=True)\n"
                        "p=Producer({'bootstrap.servers':'kafka:9092','acks':'all','enable.idempotence':True}); "
                        "p.produce('iot.actuator.commands', key='gh01-z1', value=json.dumps(command), callback=delivered); "
                        "remaining=p.flush(30); assert not errors, errors; "
                        "assert remaining == 0, f'{remaining} lệnh chưa được Kafka ACK'; "
                        "print('PRODUCED', command['command_id'])")
            run("run", "--rm", "--no-deps", "--entrypoint", "python", "mqtt_bridge", "-c", producer,
                capture=False, timeout=60)
            wait_for("crash sau PUBACK", lambda: "CRASH_AFTER_PUBACK_BEFORE_COMMIT" in logs(crasher), 60)
            state = subprocess.run(["docker", "inspect", crasher, "--format", "{{.State.ExitCode}}"],
                                   text=True, capture_output=True, check=True).stdout.strip()
            if state != "70":
                raise RuntimeError(f"Crash container exit code {state}, kỳ vọng 70")
            wait_for("lệnh MQTT đầu tiên",
                     lambda: len([e for e in events(observer) if e["topic"].endswith("/cmd/pump")]) == 1, 30)
            wait_for("kết quả thiết bị đầu tiên",
                     lambda: len([e for e in events(observer) if e["topic"].endswith("/result")]) >= 1, 30)

            run("up", "-d", "--no-deps", "--force-recreate", "--wait", "--wait-timeout", "90",
                "mqtt_bridge", capture=False, timeout=120)
            wait_for("lệnh MQTT phát lại",
                     lambda: len([e for e in events(observer) if e["topic"].endswith("/cmd/pump")]) == 2, 60)
            wait_for("kết quả thiết bị phát lại",
                     lambda: len([e for e in events(observer) if e["topic"].endswith("/result")]) == 2, 60)
            observed = events(observer)
            commands = [json.loads(e["payload"]) for e in observed if e["topic"].endswith("/cmd/pump")]
            results = [e["payload"] for e in observed if e["topic"].endswith("/result")]
            assert len(commands) == 2 and all(c == command for c in commands)
            assert len(results) == 2 and results[0] == results[1]
            assert json.loads(results[0])["command_id"] == command["command_id"]
            assert json.loads(results[0])["result"] == "applied"
            group = run("exec", "-T", "kafka", "/opt/kafka/bin/kafka-consumer-groups.sh",
                        "--bootstrap-server", "localhost:9092", "--group", "bridge-downlink", "--describe")
            group_rows = [line.split() for line in group.splitlines() if line.startswith("bridge-downlink ")]
            empty_partitions = [row for row in group_rows if row[4] == "0"]
            assert len(group_rows) == 3 and all(row[3:6] == ["-", "0", "-"] for row in empty_partitions), group
            non_empty_partitions = [row for row in group_rows if row[4] != "0"]
            assert non_empty_partitions and all(row[3] == row[4] and row[5] == "0"
                                                for row in non_empty_partitions), group
            report.update({
                "status": "PASS",
                "crash_exit_code": int(state),
                "mqtt_command_deliveries": len(commands),
                "device_result_deliveries": len(results),
                "reused_command_id": commands[0]["command_id"] == commands[1]["command_id"],
                "identical_device_results": results[0] == results[1],
                "consumer_lag_zero": True,
                "consumer_group": group.strip().splitlines(),
                "boundary": "At-least-once Kafka→MQTT; crash sau PUBACK trước commit gửi lại cùng ID. "
                            "Thiết bị dedup bền cho kết quả giống nhau; không bảo đảm exactly-once transport.",
            })
            (report_dir / "observer.log").write_text(logs(observer))
            (report_dir / "crash.log").write_text(logs(crasher))
            (report_dir / "restart.log").write_text(logs(project + "-mqtt_bridge-1"))
            (report_dir / "simulator.log").write_text(logs(project + "-simulator-1"))
        except (AssertionError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
            report["error"] = str(exc) if isinstance(exc, (AssertionError, RuntimeError)) else type(exc).__name__
            report["diagnostics"] = {
                "consumer_group": run("exec", "-T", "kafka", "/opt/kafka/bin/kafka-consumer-groups.sh",
                                      "--bootstrap-server", "localhost:9092", "--group", "bridge-downlink",
                                      "--describe", check=False).strip().splitlines(),
                "commands_topic": run("exec", "-T", "kafka", "/opt/kafka/bin/kafka-topics.sh",
                                      "--bootstrap-server", "localhost:9092", "--topic", "iot.actuator.commands",
                                      "--describe", check=False).strip().splitlines(),
            }
            (report_dir / "observer.log").write_text(logs(observer))
            (report_dir / "crash.log").write_text(logs(crasher))
            (report_dir / "simulator.log").write_text(logs(project + "-simulator-1"))
        finally:
            if not args.keep_running:
                run("down", "--remove-orphans", capture=False, check=False)
            (report_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
            print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
