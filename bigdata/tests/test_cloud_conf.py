"""Cấu hình pipeline khi Kafka, Redis, lake là dịch vụ cloud (ADR-0014): Python thuần, không cần Spark hay mạng.

Phần chạy thật trên S3 ở test_spark_s3_lake.py.
"""
import importlib.util
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))
sys.path.insert(0, str(ROOT / "bigdata" / "ingestion"))

from common import kafka_conf, lake, redis_conf  # noqa: E402
from common.cassandra_conf import spark_conf as cassandra_spark_conf  # noqa: E402
from mqtt_bridge.config import from_env  # noqa: E402

SASL = {"KAFKA_SECURITY_PROTOCOL": "SASL_SSL", "KAFKA_SASL_MECHANISM": "PLAIN",
        "KAFKA_SASL_USERNAME": "$ConnectionString",
        "KAFKA_SASL_PASSWORD": 'Endpoint=sb://ns.example/;SharedAccessKeyName=app;SharedAccessKey=a"b\\c=='}
R2 = {"LAKE_URI": "s3a://greenhouse/iot", "LAKE_S3_ENDPOINT": "https://acc.r2.cloudflarestorage.com/",
      "LAKE_S3_ACCESS_KEY_ID": "id", "LAKE_S3_SECRET_ACCESS_KEY": "secret"}


def without(env, *keys):
    return {k: v for k, v in env.items() if k not in keys}


def load_script(relative):
    path = ROOT / relative
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SparkKafkaTest(unittest.TestCase):
    def test_local_kafka_only_needs_the_address(self):
        self.assertEqual(kafka_conf.options("kafka:9092", {}), {"kafka.bootstrap.servers": "kafka:9092"})

    def test_sasl_ssl(self):
        options = kafka_conf.options("ns.example:9093", SASL)
        self.assertEqual((options["kafka.bootstrap.servers"], options["kafka.security.protocol"],
                          options["kafka.sasl.mechanism"]), ("ns.example:9093", "SASL_SSL", "PLAIN"))
        self.assertEqual(options["kafka.sasl.jaas.config"],
                         'org.apache.kafka.common.security.plain.PlainLoginModule required '
                         'username="$ConnectionString" password="Endpoint=sb://ns.example/;SharedAccessKeyName=app;'
                         'SharedAccessKey=a\\"b\\\\c==";')
        # Event Hubs đóng kết nối rảnh sau 240 s: client phải đóng trước.
        self.assertLess(int(options["kafka.connections.max.idle.ms"]), 240_000)
        # Request rơi vào kết nối đã chết hết hạn sau request.timeout; position() phải còn thời gian nối lại và gửi lại.
        self.assertGreaterEqual(int(options["kafka.default.api.timeout.ms"]),
                                2 * int(options["kafka.request.timeout.ms"]))
        self.assertTrue(all(key.startswith("kafka.") for key in options))

    def test_pooled_consumers_close_before_event_hubs_drops_them(self):
        class Builder:
            def __init__(self):
                self.conf = {}

            def config(self, key, value):
                self.conf[key] = value
                return self

        conf = kafka_conf.configure(Builder()).conf
        seconds = {key: int(value.rstrip("s")) for key, value in conf.items()}
        # Consumer rảnh bị đóng chậm nhất sau timeout + một chu kỳ evictor, phải trước mốc 240 s của Azure.
        self.assertLess(seconds["spark.kafka.consumer.cache.timeout"]
                        + seconds["spark.kafka.consumer.cache.evictorThreadRunInterval"], 240)

    def test_scram_uses_its_own_login_module(self):
        options = kafka_conf.security_options({**SASL, "KAFKA_SASL_MECHANISM": "scram-sha-512"})
        self.assertIn("scram.ScramLoginModule", options["kafka.sasl.jaas.config"])

    def test_incomplete_or_contradictory_settings_fail(self):
        for env in (without(SASL, "KAFKA_SASL_PASSWORD"), without(SASL, "KAFKA_SASL_USERNAME"),
                    without(SASL, "KAFKA_SASL_MECHANISM"), without(SASL, "KAFKA_SECURITY_PROTOCOL"),
                    {**SASL, "KAFKA_SECURITY_PROTOCOL": "PLAINTEXT"}, {"KAFKA_SECURITY_PROTOCOL": "TLS"}):
            with self.assertRaises(ValueError):
                kafka_conf.security_options(env)


class SparkRedisTest(unittest.TestCase):
    CFG = types.SimpleNamespace(redis_host="r", redis_port=10000, redis_db=0, redis_password="pw")

    def test_tls_verifies_certificate_and_hostname(self):
        kwargs = redis_conf.connection_kwargs(self.CFG, {"REDIS_SSL": "true"})
        self.assertEqual((kwargs["ssl"], kwargs["ssl_cert_reqs"], kwargs["ssl_check_hostname"]),
                         (True, "required", True))
        self.assertEqual((kwargs["host"], kwargs["port"], kwargs["password"]), ("r", 10000, "pw"))

    def test_local_default_has_no_tls_and_typos_fail(self):
        self.assertNotIn("ssl", redis_conf.connection_kwargs(self.CFG, {}))
        with self.assertRaises(ValueError):
            redis_conf.connection_kwargs(self.CFG, {"REDIS_SSL": "ture"})


class LakeStorageTest(unittest.TestCase):
    def test_hdfs_and_local_files_need_nothing(self):
        for env in ({}, {"LAKE_URI": "hdfs://namenode:8020/iot"}, {"LAKE_URI": "file:///tmp/iot"}):
            self.assertEqual(lake.storage_conf(env), {})

    def test_r2(self):
        conf = lake.storage_conf(R2)
        s3a = "spark.hadoop.fs.s3a."
        self.assertEqual(conf[s3a + "endpoint"], "https://acc.r2.cloudflarestorage.com")
        self.assertEqual((conf[s3a + "endpoint.region"], conf[s3a + "path.style.access"]), ("auto", "true"))
        self.assertEqual((conf[s3a + "access.key"], conf[s3a + "secret.key"]), ("id", "secret"))
        self.assertEqual(conf["spark.sql.streaming.checkpointFileManagerClass"], lake.S3_CHECKPOINT_MANAGER)

    def test_mistakes_fail_before_spark_starts(self):
        bad = [without(R2, key) for key in ("LAKE_S3_ENDPOINT", "LAKE_S3_ACCESS_KEY_ID", "LAKE_S3_SECRET_ACCESS_KEY")]
        bad += [{**R2, "LAKE_URI": uri} for uri in ("s3://greenhouse/iot", "s3a://greenhouse", "s3a:///iot")]
        bad += [{**R2, "LAKE_S3_ENDPOINT": endpoint} for endpoint in
                ("acc.r2.cloudflarestorage.com", "https://acc.r2.cloudflarestorage.com/greenhouse")]
        for env in bad:
            with self.assertRaises(ValueError, msg=str(env)):
                lake.storage_conf(env)

    def test_every_spark_session_gets_the_lake_settings(self):
        """Job dựng SparkSession mà quên lake.configure vẫn chạy trên HDFS nhưng hỏng trên R2."""
        # stream_processor (Q2–Q5) không chạm lake: checkpoint của nó nằm trên volume cục bộ.
        for path in sorted((ROOT / "bigdata" / "spark").rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            if "SparkSession.builder" in text and path.name != "stream_processor.py":
                self.assertIn("lake.configure(", text, path.name)


class SparkCassandraTest(unittest.TestCase):
    def test_write_limits(self):
        conf = cassandra_spark_conf({"CASSANDRA_WRITE_CONCURRENCY": "2", "CASSANDRA_WRITE_BATCH_ROWS": "1"})
        self.assertEqual((conf["spark.cassandra.output.concurrent.writes"], conf["spark.cassandra.output.batch.size.rows"]),
                         ("2", "1"))
        for value in ("0", "-1", "nhiều"):
            with self.assertRaises(ValueError):
                cassandra_spark_conf({"CASSANDRA_WRITE_CONCURRENCY": value})


class BridgeKafkaTest(unittest.TestCase):
    def test_local_defaults_unchanged(self):
        conf = from_env({}).producer_config()
        self.assertEqual(conf["compression.type"], "zstd")
        self.assertFalse(any(key.startswith(("sasl.", "security.", "socket.")) for key in conf))

    def test_event_hubs(self):
        config = from_env({**SASL, "KAFKA_COMPRESSION": "none"})
        for conf in (config.producer_config(), config.consumer_config()):
            self.assertEqual((conf["security.protocol"], conf["sasl.username"], conf["sasl.password"]),
                             ("SASL_SSL", "$ConnectionString", SASL["KAFKA_SASL_PASSWORD"]))
            self.assertLess(conf["metadata.max.age.ms"], 240_000)
        self.assertEqual(config.producer_config()["compression.type"], "none")

    def test_mistakes_fail(self):
        for env in ({"KAFKA_COMPRESSION": "brotli"}, without(SASL, "KAFKA_SECURITY_PROTOCOL"),
                    without(SASL, "KAFKA_SASL_PASSWORD")):
            with self.assertRaises(ValueError):
                from_env(env)


class CheckTopicsTest(unittest.TestCase):
    def setUp(self):
        self.module = load_script("infra/kafka/check_topics.py")

    def test_topic_list_comes_from_create_topics(self):
        expected = self.module.expected_topics((ROOT / "infra/kafka/create-topics.sh").read_text(encoding="utf-8"))
        self.assertEqual(len(expected), 8)
        self.assertEqual((expected["iot.sensor.raw"], expected["iot.actuator.state"]), (6, 3))
        with self.assertRaises(ValueError):
            self.module.expected_topics("echo")

    def test_missing_topic_or_partition_is_reported(self):
        expected = {"a": 6, "b": 1}
        self.assertEqual(self.module.problems(expected, {"a": 6, "b": 3, "khác": 1}), [])
        found = self.module.problems(expected, {"a": 4})
        self.assertEqual(len(found), 2)
        self.assertIn("có 4 partition, cần 6", found[0])


class CosmosSchemaTest(unittest.TestCase):
    def setUp(self):
        self.module = load_script("infra/cassandra/apply_schema.py")
        self.source = self.module.statements((ROOT / "packages/contracts/cql/schema.cql").read_text(encoding="utf-8"))
        self.adapted = [self.module.for_cosmos(s, 1000) for s in self.source]

    def test_only_replication_and_compaction_change(self):
        self.assertEqual(len(self.adapted), 6)  # keyspace + 5 bảng
        self.assertEqual(self.adapted[0],
                         "CREATE KEYSPACE IF NOT EXISTS iot\n  WITH cosmosdb_provisioned_throughput=1000")
        for before, after in zip(self.source[1:], self.adapted[1:]):
            self.assertNotIn("compaction", after)
            self.assertTrue(before.startswith(after.rstrip()), after[:60])  # chỉ cắt đuôi, không đổi khóa/cột/TTL
            self.assertIn("CLUSTERING ORDER BY", after)
            self.assertIn("default_time_to_live", after)

    def test_every_table_gets_its_ttl_again_after_creation(self):
        plan = self.module.build_plan((ROOT / "packages/contracts/cql/schema.cql").read_text(encoding="utf-8"), 1000)
        self.assertEqual(len(plan), 1 + 5 * 2)
        for create, alter in zip(plan[1::2], plan[2::2]):
            name = create.split("EXISTS ")[1].split(" ")[0]
            ttl = create.split("default_time_to_live = ")[1].split()[0]
            self.assertEqual(alter, f"ALTER TABLE {name} WITH default_time_to_live = {ttl}")
        self.assertIn("ALTER TABLE iot.sensor_readings WITH default_time_to_live = 2592000", plan)
        with self.assertRaises(ValueError):
            self.module.ttl_statement("CREATE TABLE IF NOT EXISTS iot.x (a int PRIMARY KEY)")

    def test_statements_without_comments(self):
        self.assertFalse(any("--" in s for s in self.source))

    def test_throughput_is_validated(self):
        self.assertEqual(self.module.keyspace_rus("400"), 400)
        for raw in ("300", "450", "", "nhiều"):
            with self.assertRaises(ValueError):
                self.module.keyspace_rus(raw)

    def test_serverless_never_provisions_throughput_and_preserves_schema_and_ttl(self):
        cql = (ROOT / "packages/contracts/cql/schema.cql").read_text(encoding="utf-8")
        # RU/s không có ý nghĩa ở serverless: giá trị sót lại từ provisioned không được đọc hay đưa vào CQL.
        plan = self.module.plan_from_env(cql, {"COSMOS_CAPACITY_MODE": "serverless", "COSMOS_KEYSPACE_RUS": "unused"})
        self.assertEqual(plan[0], self.source[0])
        self.assertIn("WITH replication", plan[0])  # cú pháp CQL chuẩn, Cosmos bỏ qua thiết lập replication
        self.assertFalse(any("throughput" in statement.lower() for statement in plan))
        self.assertEqual(plan[1:], self.module.build_plan(cql, 1000)[1:])

    def test_existing_provisioned_configuration_keeps_shared_throughput(self):
        cql = (ROOT / "packages/contracts/cql/schema.cql").read_text(encoding="utf-8")
        self.assertEqual(self.module.plan_from_env(cql, {}), self.module.build_plan(cql, 1000))
        plan = self.module.plan_from_env(cql, {"COSMOS_CAPACITY_MODE": "provisioned", "COSMOS_KEYSPACE_RUS": "400"})
        self.assertIn("cosmosdb_provisioned_throughput=400", plan[0])
        with self.assertRaises(ValueError):
            self.module.plan_from_env(cql, {"COSMOS_CAPACITY_MODE": "provisioned", "COSMOS_KEYSPACE_RUS": "300"})

    def test_invalid_capacity_mode_fails_instead_of_allocating_throughput(self):
        for mode in ("serverles", "autoscale", "unknown"):
            with self.assertRaisesRegex(ValueError, "COSMOS_CAPACITY_MODE"):
                self.module.plan_from_env("", {"COSMOS_CAPACITY_MODE": mode})


if __name__ == "__main__":
    unittest.main()
