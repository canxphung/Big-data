"""Giữ cấu hình giám sát (profile monitoring, docs/runbooks/monitoring.md) khớp với compose, code phát metric và Caddy.

- Mỗi target Prometheus là một service của compose.yaml, đúng cổng metrics của service đó.
- Dashboard dùng datasource đã provision, uid không trùng, panel không chồng lên nhau.
- Metric `api_gateway_*` và `bridge_*` mà dashboard truy vấn có trong code phát ra chúng: đổi tên metric mà quên
  dashboard thì panel lặng lẽ thành "No data".
- Không bật giám sát thì không cần GRAFANA_ADMIN_PASSWORD (deploy hiện tại không vỡ). Server: Grafana và Prometheus
  không publish cổng host, Caddy chuyển /grafana/ tới đúng cổng và đường dẫn Grafana phục vụ.
"""
import json
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
PROMETHEUS = (ROOT / "infra/prometheus/prometheus.yml").read_text(encoding="utf-8")
DATASOURCES = (ROOT / "infra/grafana/provisioning/datasources/prometheus.yaml").read_text(encoding="utf-8")
DASHBOARD_FILES = sorted((ROOT / "infra/grafana/dashboards").glob("*.json"))
COMPOSE = (ROOT / "compose.yaml").read_text(encoding="utf-8")
CADDYFILE = (ROOT / "infra/caddy/Caddyfile").read_text(encoding="utf-8")


def scrape_targets():
    """{job_name: "host:port"} từ prometheus.yml (mỗi job một target tĩnh)."""
    jobs = re.findall(r"job_name:\s*(\S+)\s+static_configs:\s+-\s*targets:\s*\[\"([^\"]+)\"\]", PROMETHEUS)
    return dict(jobs)


def compose_services():
    block = COMPOSE.split("\nservices:\n", 1)[1].split("\nnetworks:\n", 1)[0]
    return set(re.findall(r"^  ([a-z0-9_]+):\s*$", block, re.M))


def panels():
    for path in DASHBOARD_FILES:
        board = json.loads(path.read_text(encoding="utf-8"))
        for panel in board["panels"]:
            yield path.name, board, panel


def emitted_gateway_metrics():
    source = (ROOT / "services/api-gateway/internal/middleware/metrics.go").read_text(encoding="utf-8")
    namespace = re.search(r'namespace\s*=\s*"(\w+)"', source).group(1)
    names = set()
    for name in re.findall(r'Name:\s*"(\w+)"', source):
        names.add(f"{namespace}_{name}")
        names.update(f"{namespace}_{name}{suffix}" for suffix in ("_bucket", "_sum", "_count"))
    return names


def emitted_bridge_metrics():
    pkg = ROOT / "bigdata/ingestion/mqtt_bridge"
    metrics_py = (pkg / "metrics.py").read_text(encoding="utf-8")
    names = set(re.findall(r'metric\("(\w+)"', metrics_py))
    names.update(re.findall(r'"\$SYS/[^"]+":\s*"(\w+)"', metrics_py))
    for module in ("uplink.py", "downlink.py"):
        body = (pkg / module).read_text(encoding="utf-8").split("def gauges(", 1)[1].split("\n    def ", 1)[0]
        names.update(re.findall(r'"(\w+)":', body))
    return {f"bridge_{name}" for name in names}


class PrometheusConfigTest(unittest.TestCase):
    def test_every_target_is_a_compose_service(self):
        services = compose_services()
        for job, target in scrape_targets().items():
            host = target.split(":")[0]
            if host != "localhost":
                self.assertIn(host, services, job)

    def test_ports_match_the_services(self):
        targets = scrape_targets()
        gateway_port = re.search(r'GATEWAY_PORT:\s*"(\d+)"', COMPOSE).group(1)
        self.assertEqual(targets["api_gateway"], f"api_gateway:{gateway_port}")
        config_py = (ROOT / "bigdata/ingestion/mqtt_bridge/config.py").read_text(encoding="utf-8")
        bridge_port = re.search(r'BRIDGE_METRICS_PORT",\s*"(\d+)"', config_py).group(1)
        self.assertEqual(targets["mqtt_bridge"], f"mqtt_bridge:{bridge_port}")

    def test_both_metric_endpoints_and_exporters_are_scraped(self):
        self.assertLessEqual({"api_gateway", "mqtt_bridge", "cadvisor", "node"}, set(scrape_targets()))


class DashboardTest(unittest.TestCase):
    def test_dashboards_exist_with_unique_uids(self):
        self.assertGreaterEqual(len(DASHBOARD_FILES), 3)
        uids = [json.loads(p.read_text(encoding="utf-8"))["uid"] for p in DASHBOARD_FILES]
        self.assertEqual(len(uids), len(set(uids)), uids)

    def test_queries_use_the_provisioned_datasource(self):
        uid = re.search(r"^\s*uid:\s*(\S+)", DATASOURCES, re.M).group(1)
        for name, _, panel in panels():
            if panel["type"] == "row":
                continue
            self.assertEqual(panel["datasource"]["uid"], uid, (name, panel["title"]))
            self.assertTrue(panel["targets"], (name, panel["title"]))
            for target in panel["targets"]:
                self.assertEqual(target["datasource"]["uid"], uid, (name, panel["title"]))
                self.assertTrue(target["expr"].strip(), (name, panel["title"]))

    def test_panels_fit_the_grid_without_overlapping(self):
        taken = {}
        for name, _, panel in panels():
            pos = panel["gridPos"]
            self.assertLessEqual(pos["x"] + pos["w"], 24, (name, panel["title"]))
            for x in range(pos["x"], pos["x"] + pos["w"]):
                for y in range(pos["y"], pos["y"] + pos["h"]):
                    other = taken.setdefault((name, x, y), panel["title"])
                    self.assertEqual(other, panel["title"], (name, x, y))

    def test_queried_metrics_are_emitted(self):
        emitted = emitted_gateway_metrics() | emitted_bridge_metrics()
        unknown = set()
        for name, _, panel in panels():
            for target in panel.get("targets", []):
                for metric in re.findall(r"\b(api_gateway_\w+|bridge_\w+)\b", target["expr"]):
                    if metric not in emitted:
                        unknown.add((name, panel["title"], metric))
        self.assertEqual(sorted(unknown), [])


@unittest.skipIf(shutil.which("docker") is None, "cần Docker CLI (docker compose config)")
class ComposeTest(unittest.TestCase):
    BASE_ENV = {"JWT_SECRET": "x" * 40, "MONGO_PASSWORD": "test", "DOMAIN": "example.com"}

    def config(self, env, *args):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = pathlib.Path(tmp, ".env")
            env_file.write_text("".join(f"{k}={v}\n" for k, v in env.items()), encoding="utf-8")
            return subprocess.run(
                ["docker", "compose", "--env-file", str(env_file), "-f", "compose.yaml", *args,
                 "config", "--format", "json"], cwd=ROOT, capture_output=True, text=True,
                env={"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": tmp})

    def test_grafana_password_not_needed_without_monitoring(self):
        result = self.config(self.BASE_ENV, "-f", "infra/compose/server.yaml", "--profile", "bigdata",
                             "--profile", "pipeline")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("grafana", json.loads(result.stdout)["services"])

    def test_grafana_refuses_to_start_without_password(self):
        result = self.config(self.BASE_ENV, "--profile", "monitoring")
        self.assertEqual(result.returncode, 0, result.stderr)
        grafana = json.loads(result.stdout)["services"]["grafana"]
        self.assertEqual(grafana["environment"]["GF_SECURITY_ADMIN_PASSWORD"], "")
        script = grafana["entrypoint"][-1]
        self.assertIn("GF_SECURITY_ADMIN_PASSWORD", script)
        self.assertIn("exit 1", script)
        self.assertTrue(script.rstrip().endswith("exec /run.sh"), script)

    def test_server_exposes_grafana_only_through_caddy(self):
        result = self.config({**self.BASE_ENV, "GRAFANA_ADMIN_PASSWORD": "secret"}, "-f", "infra/compose/server.yaml",
                             "--profile", "bigdata", "--profile", "monitoring")
        self.assertEqual(result.returncode, 0, result.stderr)
        services = json.loads(result.stdout)["services"]
        published = sorted(name for name, svc in services.items() if svc.get("ports"))
        self.assertEqual(published, ["caddy"])

        grafana = services["grafana"]
        env = grafana["environment"]
        self.assertEqual(env["GF_SERVER_ROOT_URL"], "https://example.com/grafana/")
        self.assertEqual(env["GF_SERVER_SERVE_FROM_SUB_PATH"], "true")
        self.assertEqual(env["GF_SECURITY_COOKIE_SECURE"], "true")
        self.assertIn("http://127.0.0.1:3000/grafana/", " ".join(grafana["healthcheck"]["test"]))
        self.assertIn("handle /grafana/* {", CADDYFILE)
        self.assertIn("reverse_proxy grafana:3000", CADDYFILE)

    def test_local_ports_bind_loopback_only(self):
        result = self.config({**self.BASE_ENV, "GRAFANA_ADMIN_PASSWORD": "secret"}, "--profile", "monitoring")
        self.assertEqual(result.returncode, 0, result.stderr)
        services = json.loads(result.stdout)["services"]
        for name in ("grafana", "prometheus", "cadvisor", "node_exporter"):
            for port in services[name].get("ports", []):
                self.assertEqual(port.get("host_ip"), "127.0.0.1", name)


if __name__ == "__main__":
    unittest.main()
