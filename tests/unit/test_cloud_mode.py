"""Chế độ cloud (ADR-0014): core nối Kafka SASL và Redis TLS; overlay infra/compose/cloud-*.yaml chỉ thay phần được chọn.

Phần overlay dùng `docker compose config` (không cần Docker daemon); máy không có Docker CLI thì bỏ qua.
"""
import itertools
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "core-operations"))

from src.adapters.bigdata.kafka_security import client_security_options  # noqa: E402
from src.infrastructure.database import connections, redis_client  # noqa: E402

PARTS = ("lake", "kafka", "cassandra", "redis", "mongo")
LOCAL_ONLY = {"lake": {"namenode", "datanode"}, "kafka": {"kafka"}, "cassandra": {"cassandra"},
              "redis": {"redis"}, "mongo": {"mongodb"}}
BASE_ENV = {"MONGO_PASSWORD": "x", "JWT_SECRET": "x" * 40}
CLOUD_ENV = {
    "lake": {"LAKE_URI": "s3a://bucket/iot", "LAKE_S3_ENDPOINT": "https://acc.r2.cloudflarestorage.com",
             "LAKE_S3_ACCESS_KEY_ID": "lake-id", "LAKE_S3_SECRET_ACCESS_KEY": "lake-secret"},
    "kafka": {"KAFKA_BOOTSTRAP_SERVERS": "ns.example:9093", "KAFKA_SECURITY_PROTOCOL": "SASL_SSL",
              "KAFKA_SASL_MECHANISM": "PLAIN", "KAFKA_SASL_USERNAME": "$ConnectionString",
              "KAFKA_SASL_PASSWORD": "Endpoint=sb://ns.example/;SharedAccessKey=a+/b=="},
    "cassandra": {"CASSANDRA_HOST": "acc.cassandra.example", "CASSANDRA_PORT": "10350",
                  "CASSANDRA_USERNAME": "acc", "CASSANDRA_PASSWORD": "cassandra-secret"},
    "redis": {"REDIS_HOST": "r.example", "REDIS_PORT": "10000", "REDIS_PASSWORD": "redis-secret", "REDIS_SSL": "true"},
    "mongo": {"MONGODB_URI": "mongodb+srv://app:p%40ss@cluster.example/auth_db?retryWrites=true&w=majority"},
}
ALL_CLOUD_ENV = {k: v for part in PARTS for k, v in CLOUD_ENV[part].items()}
# Giá trị client nhận khi phần đó chạy local (compose.yaml), cùng các khóa với CLOUD_ENV.
LOCAL_ENV = {
    "lake": {"LAKE_URI": "hdfs://namenode:8020/iot", "LAKE_S3_ENDPOINT": "", "LAKE_S3_ACCESS_KEY_ID": "",
             "LAKE_S3_SECRET_ACCESS_KEY": ""},
    "kafka": {"KAFKA_BOOTSTRAP_SERVERS": "kafka:9092", "KAFKA_SECURITY_PROTOCOL": "", "KAFKA_SASL_MECHANISM": "",
              "KAFKA_SASL_USERNAME": "", "KAFKA_SASL_PASSWORD": ""},
    "cassandra": {"CASSANDRA_HOST": "cassandra", "CASSANDRA_PORT": "9042", "CASSANDRA_USERNAME": "",
                  "CASSANDRA_PASSWORD": ""},
    "redis": {"REDIS_HOST": "redis", "REDIS_PORT": "6379", "REDIS_PASSWORD": "", "REDIS_SSL": "false"},
    "mongo": {"MONGODB_URI": "mongodb://root:x@mongodb:27017/auth_db?authSource=admin"},
}
CLIENTS = {
    "kafka": ("mqtt_bridge", "spark_bronze", "spark_streaming", "data_processor", "kafka_init"),
    "lake": ("spark_bronze", "spark_batch", "hdfs_init"),
    "cassandra": ("spark_streaming", "spark_batch", "data_processor", "cassandra_init"),
    "redis": ("spark_bronze", "spark_streaming", "data_processor"),
    "mongo": ("user_auth_service",),
}
# hdfs_init local là lệnh init của image Hadoop (LAKE_ROOT), không đọc LAKE_URI.
LOCAL_CLIENTS = {**CLIENTS, "lake": ("spark_bronze", "spark_batch")}


class CoreKafkaTest(unittest.TestCase):
    def test_empty_env_changes_nothing(self):
        self.assertEqual(client_security_options({}), {})

    def test_sasl_ssl(self):
        options = client_security_options(CLOUD_ENV["kafka"])
        self.assertEqual((options["security.protocol"], options["sasl.mechanism"], options["sasl.username"],
                          options["sasl.password"]),
                         ("SASL_SSL", "PLAIN", "$ConnectionString", CLOUD_ENV["kafka"]["KAFKA_SASL_PASSWORD"]))

    def test_never_falls_back_to_plaintext(self):
        for key in ("KAFKA_SECURITY_PROTOCOL", "KAFKA_SASL_MECHANISM", "KAFKA_SASL_USERNAME", "KAFKA_SASL_PASSWORD"):
            with self.assertRaises(ValueError, msg=key):
                client_security_options({k: v for k, v in CLOUD_ENV["kafka"].items() if k != key})


class CoreRedisTest(unittest.TestCase):
    def connect(self, env):
        with patch.object(redis_client.redis, "Redis") as fake, patch.dict("os.environ", env, clear=True):
            connections.init_redis_connection()
        return fake.call_args.kwargs

    def test_tls(self):
        kwargs = self.connect(CLOUD_ENV["redis"])
        self.assertEqual((kwargs["host"], kwargs["port"], kwargs["password"]), ("r.example", 10000, "redis-secret"))
        self.assertEqual((kwargs["ssl"], kwargs["ssl_cert_reqs"], kwargs["ssl_check_hostname"]),
                         (True, "required", True))

    def test_local_default_has_no_tls(self):
        self.assertNotIn("ssl", self.connect({"REDIS_HOST": "redis", "REDIS_PASSWORD": "", "REDIS_SSL": "false"}))


def env_line(key, value):
    return f"{key}='{value}'\n"


@unittest.skipIf(shutil.which("docker") is None, "cần Docker CLI (docker compose config)")
class OverlayTest(unittest.TestCase):
    def config(self, parts, env, check=True):
        files = ["-f", "compose.yaml"]
        for part in parts:
            files += ["-f", f"infra/compose/cloud-{part}.yaml"]
        with tempfile.TemporaryDirectory() as tmp:
            env_file = pathlib.Path(tmp, ".env")
            env_file.write_text("".join(env_line(k, v) for k, v in {**BASE_ENV, **env}.items()), encoding="utf-8")
            result = subprocess.run(
                ["docker", "compose", "--env-file", str(env_file), *files, "--profile", "bigdata", "--profile",
                 "pipeline", "config", "--format", "json"], cwd=ROOT, capture_output=True, text=True,
                env={"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": tmp})
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)["services"]
        return result

    def assert_endpoints(self, services, cloud_parts):
        """Phần được bật dùng đúng giá trị cloud ở mọi client; phần không bật dùng container local."""
        for part in PARTS:
            for name in (CLIENTS if part in cloud_parts else LOCAL_CLIENTS)[part]:
                env = services[name]["environment"]
                expected = CLOUD_ENV[part] if part in cloud_parts else LOCAL_ENV[part]
                for key, value in expected.items():
                    # `config` viết `$` thành `$$`; container nhận lại một dấu `$`.
                    self.assertEqual(env.get(key, "").replace("$$", "$"), value, (sorted(cloud_parts), name, key))

    def test_each_part_replaces_only_its_own_container(self):
        local = set(self.config((), {}))
        for size in range(1, len(PARTS) + 1):
            for parts in itertools.combinations(PARTS, size):
                # .env có đủ thông tin của MỌI dịch vụ cloud, như máy đã chạy CLOUD=1: phần không chọn vẫn phải local.
                services = self.config(parts, ALL_CLOUD_ENV)
                removed = set().union(*(LOCAL_ONLY[part] for part in parts))
                self.assertEqual(set(services), local - removed, parts)
                self.assert_endpoints(services, set(parts))
                # Không service nào còn chờ một container đã tắt, và các bước kiểm tra vẫn chặn pipeline.
                for name, service in services.items():
                    self.assertFalse(set(service.get("depends_on") or {}) & removed, (parts, name))
                self.assertLessEqual({"kafka_init", "hdfs_init"}, set(services["spark_bronze"]["depends_on"]))
                self.assertLessEqual({"kafka_init", "cassandra_init"}, set(services["spark_streaming"]["depends_on"]))

    def test_local_mode_ignores_cloud_settings_in_env(self):
        # CLOUD=0 với .env chứa thông tin cloud thật: không client nào được nối ra cloud (ghi nhầm dữ liệu thật).
        services = self.config((), ALL_CLOUD_ENV)
        self.assertLessEqual({"kafka", "redis", "cassandra", "namenode", "datanode", "mongodb"}, set(services))
        self.assert_endpoints(services, set())
        secrets = [v for part in PARTS for k, v in CLOUD_ENV[part].items() if "PASSWORD" in k or "SECRET" in k]
        for name, service in services.items():
            values = [str(v).replace("$$", "$") for v in (service.get("environment") or {}).values()]
            for secret in secrets:
                self.assertFalse(any(secret in value for value in values), (name, secret))

    def test_every_client_gets_the_cloud_address(self):
        self.assert_endpoints(self.config(PARTS, ALL_CLOUD_ENV), set(PARTS))

    def test_missing_settings_stop_before_anything_starts(self):
        for part in PARTS:
            result = self.config((part,), {}, check=False)
            self.assertNotEqual(result.returncode, 0, part)
            self.assertIn("trong .env", result.stderr)

    def test_cosmos_capacity_mode_reaches_schema_initializer(self):
        for mode in ("provisioned", "serverless"):
            env = {**CLOUD_ENV["cassandra"], "COSMOS_CAPACITY_MODE": mode}
            services = self.config(("cassandra",), env)
            self.assertEqual(services["cassandra_init"]["environment"]["COSMOS_CAPACITY_MODE"], mode)

    def test_mongo_uri_does_not_replace_local_database_without_cloud_flag(self):
        services = self.config((), CLOUD_ENV["mongo"])
        self.assertIn("mongodb", services)
        self.assertEqual(services["user_auth_service"]["environment"]["MONGODB_URI"],
                         "mongodb://root:x@mongodb:27017/auth_db?authSource=admin")
        self.assertIn("mongodb", services["user_auth_service"]["depends_on"])


if __name__ == "__main__":
    unittest.main()
