"""Cấu hình Spark Cassandra Connector từ env (`common/cassandra_conf.py`): Python thuần, không cần Spark.

Phần đổi PEM sang truststore cần `openssl` (sinh CA thử) và `keytool` (có trong image Spark); thiếu thì bỏ qua.
"""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigdata" / "spark"))

from common import cassandra_conf  # noqa: E402
from common.cassandra_conf import TRUSTSTORE_PASSWORD, build_truststore, configure, spark_conf  # noqa: E402

HAS_TOOLS = shutil.which("openssl") is not None and (
    shutil.which("keytool") is not None or os.path.exists(os.path.join(os.environ.get("JAVA_HOME", ""), "bin", "keytool")))


def make_ca(directory: str, name: str) -> str:
    key, cert = os.path.join(directory, f"{name}.key"), os.path.join(directory, f"{name}.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
                    "-days", "1", "-subj", f"/CN={name}"], check=True, capture_output=True)
    return cert


class SparkConfTest(unittest.TestCase):
    def test_defaults_are_the_same_as_before(self):
        self.assertEqual(spark_conf({}), {"spark.cassandra.connection.host": "cassandra",
                                          "spark.cassandra.connection.port": "9042"})

    def test_host_port_from_env_or_arguments(self):
        env = {"CASSANDRA_HOST": "db.example", "CASSANDRA_PORT": "9142"}
        self.assertEqual(spark_conf(env)["spark.cassandra.connection.host"], "db.example")
        self.assertEqual(spark_conf(env)["spark.cassandra.connection.port"], "9142")
        conf = spark_conf(env, host="other", port=19042)
        self.assertEqual((conf["spark.cassandra.connection.host"], conf["spark.cassandra.connection.port"]),
                         ("other", "19042"))

    def test_credentials(self):
        conf = spark_conf({"CASSANDRA_USERNAME": "app", "CASSANDRA_PASSWORD": "s3cret"})
        self.assertEqual(conf["spark.cassandra.auth.username"], "app")
        self.assertEqual(conf["spark.cassandra.auth.password"], "s3cret")
        self.assertNotIn("spark.cassandra.connection.ssl.enabled", conf)

    def test_only_one_of_username_password_is_an_error(self):
        for env in ({"CASSANDRA_USERNAME": "app"}, {"CASSANDRA_PASSWORD": "s3cret"}):
            with self.assertRaises(ValueError):
                spark_conf(env)

    def test_ssl_without_ca_uses_jvm_trust_store(self):
        conf = spark_conf({"CASSANDRA_SSL": "true"})
        self.assertEqual(conf["spark.cassandra.connection.ssl.enabled"], "true")
        self.assertFalse(any("trustStore" in key for key in conf))

    def test_ssl_replaces_the_connector_cbc_only_cipher_default(self):
        # Mặc định của connector (TLS_RSA_*_CBC_SHA) bị JDK 11 bản mới tắt: handshake thất bại.
        suites = spark_conf({"CASSANDRA_SSL": "true"})["spark.cassandra.connection.ssl.enabledAlgorithms"].split(",")
        self.assertIn("TLS_AES_128_GCM_SHA256", suites)
        self.assertFalse([s for s in suites if s.startswith("TLS_RSA_") or "CBC" in s])

    def test_ca_file_without_ssl_is_an_error_not_plaintext(self):
        with self.assertRaisesRegex(ValueError, "CASSANDRA_SSL=true"):
            spark_conf({"CASSANDRA_SSL_CA_FILE": "/etc/ca.pem"})

    def test_missing_ca_file_is_an_error(self):
        with self.assertRaises(FileNotFoundError):
            spark_conf({"CASSANDRA_SSL": "true", "CASSANDRA_SSL_CA_FILE": "/khong/co/ca.pem"})

    def test_unknown_flag_value_is_an_error(self):
        with self.assertRaises(ValueError):
            spark_conf({"CASSANDRA_SSL": "ture"})

    def test_ca_file_without_certificate_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ca.pem")
            pathlib.Path(path).write_text("not a certificate\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "BEGIN CERTIFICATE"):
                build_truststore(path, tmp, keytool="/bin/false")

    def test_configure_sets_every_key_on_the_builder(self):
        class Builder:
            def __init__(self):
                self.conf = {}

            def config(self, key, value):
                self.conf[key] = value
                return self

        builder = configure(Builder(), {"CASSANDRA_USERNAME": "app", "CASSANDRA_PASSWORD": "s3cret"}, host="h")
        self.assertEqual(builder.conf, {"spark.cassandra.connection.host": "h",
                                        "spark.cassandra.connection.port": "9042",
                                        "spark.cassandra.auth.username": "app",
                                        "spark.cassandra.auth.password": "s3cret"})


@unittest.skipUnless(HAS_TOOLS, "cần openssl và keytool")
class TruststoreTest(unittest.TestCase):
    def list_aliases(self, store):
        out = subprocess.run([cassandra_conf.find_keytool(), "-list", "-keystore", store, "-storepass",
                              TRUSTSTORE_PASSWORD], check=True, capture_output=True, text=True).stdout
        return sorted(line.split(",")[0] for line in out.splitlines() if "trustedCertEntry" in line)

    def test_every_certificate_of_a_bundle_is_imported(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = os.path.join(tmp, "bundle.pem")
            pathlib.Path(bundle).write_text("".join(pathlib.Path(make_ca(tmp, n)).read_text() for n in ("root", "sub")),
                                            encoding="utf-8")
            out = os.path.join(tmp, "out")
            os.mkdir(out)
            conf = spark_conf({"CASSANDRA_SSL": "true", "CASSANDRA_SSL_CA_FILE": bundle}, truststore_dir=out)
            store = conf["spark.cassandra.connection.ssl.trustStore.path"]
            self.assertEqual(os.path.dirname(store), out)
            self.assertEqual(conf["spark.cassandra.connection.ssl.trustStore.type"], "JKS")
            self.assertEqual(self.list_aliases(store), ["cassandra-ca-0", "cassandra-ca-1"])


if __name__ == "__main__":
    unittest.main()
