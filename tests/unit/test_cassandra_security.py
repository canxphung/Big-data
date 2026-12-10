"""Đăng nhập/TLS cho session Cassandra của core (`cassandra_security.py` và `create_cassandra_session`).

Không cần Cassandra hay driver: module driver là bản giả. Phần nạp file CA cần `openssl` để sinh chứng chỉ thử.
"""
import os
import pathlib
import shutil
import ssl
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

CORE_PATH = pathlib.Path(__file__).resolve().parents[2] / 'services' / 'core-operations'
sys.path.insert(0, str(CORE_PATH))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from src.adapters.bigdata.cassandra_security import cluster_security_options, describe  # noqa: E402
from src.core.ports import DependencyUnavailable  # noqa: E402
from test_dependency_recovery import FakeCluster, fake_driver_modules  # noqa: E402


class FakePlainTextAuthProvider:
    def __init__(self, username, password):
        self.username, self.password = username, password


def fake_auth_module():
    auth = types.ModuleType("cassandra.auth")
    auth.PlainTextAuthProvider = FakePlainTextAuthProvider
    return {"cassandra.auth": auth}


def make_ca(directory: str) -> str:
    """Chứng chỉ CA tự ký (PEM) để thử nạp CASSANDRA_SSL_CA_FILE."""
    key, cert = os.path.join(directory, "ca.key"), os.path.join(directory, "ca.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
                    "-days", "1", "-subj", "/CN=test-cassandra-ca"], check=True, capture_output=True)
    return cert


class ClusterSecurityOptionsTest(unittest.TestCase):
    def setUp(self):
        p = patch.dict(sys.modules, fake_auth_module())
        p.start()
        self.addCleanup(p.stop)

    def test_empty_env_changes_nothing(self):
        self.assertEqual(cluster_security_options({}), {})
        self.assertEqual(cluster_security_options({"CASSANDRA_USERNAME": "", "CASSANDRA_SSL": "false"}), {})

    def test_username_and_password_give_plain_text_auth(self):
        options = cluster_security_options({"CASSANDRA_USERNAME": "app", "CASSANDRA_PASSWORD": "s3cret"})
        self.assertEqual(set(options), {"auth_provider"})
        self.assertEqual((options["auth_provider"].username, options["auth_provider"].password), ("app", "s3cret"))

    def test_only_one_of_username_password_is_an_error(self):
        for env in ({"CASSANDRA_USERNAME": "app"}, {"CASSANDRA_PASSWORD": "s3cret"}):
            with self.assertRaises(ValueError):
                cluster_security_options(env)

    def test_ssl_requires_certificate_and_checks_hostname_by_default(self):
        context = cluster_security_options({"CASSANDRA_SSL": "true"})["ssl_context"]
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertGreaterEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)

    def test_hostname_check_can_be_turned_off_but_certificate_is_still_required(self):
        context = cluster_security_options({"CASSANDRA_SSL": "TRUE",
                                            "CASSANDRA_SSL_CHECK_HOSTNAME": "false"})["ssl_context"]
        self.assertFalse(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_ca_file_without_ssl_is_an_error_not_plaintext(self):
        with self.assertRaisesRegex(ValueError, "CASSANDRA_SSL=true"):
            cluster_security_options({"CASSANDRA_SSL_CA_FILE": "/etc/ca.pem"})

    def test_missing_ca_file_is_an_error(self):
        with self.assertRaises(FileNotFoundError):
            cluster_security_options({"CASSANDRA_SSL": "true", "CASSANDRA_SSL_CA_FILE": "/khong/co/ca.pem"})

    def test_unknown_flag_value_is_an_error(self):
        for env in ({"CASSANDRA_SSL": "ture"}, {"CASSANDRA_SSL": "true", "CASSANDRA_SSL_CHECK_HOSTNAME": "maybe"}):
            with self.assertRaises(ValueError):
                cluster_security_options(env)

    @unittest.skipUnless(shutil.which("openssl"), "cần openssl để sinh CA thử")
    def test_ca_file_is_loaded_as_the_only_trusted_ca(self):
        with tempfile.TemporaryDirectory() as tmp:
            context = cluster_security_options({"CASSANDRA_SSL": "true",
                                                "CASSANDRA_SSL_CA_FILE": make_ca(tmp)})["ssl_context"]
        subjects = [dict(field[0] for field in ca["subject"]) for ca in context.get_ca_certs()]
        self.assertEqual(subjects, [{"commonName": "test-cassandra-ca"}])

    def test_describe_never_contains_credentials(self):
        options = cluster_security_options({"CASSANDRA_USERNAME": "app", "CASSANDRA_PASSWORD": "s3cret",
                                            "CASSANDRA_SSL": "true"})
        text = describe(options)
        self.assertEqual(text, "auth, TLS + kiểm hostname")
        self.assertNotIn("s3cret", text)
        self.assertNotIn("app", text)
        self.assertEqual(describe({}), "không auth, không TLS")


class SessionUsesSecurityOptionsTest(unittest.TestCase):
    def setUp(self):
        from src.infrastructure import get_service_factory

        self.factory = get_service_factory()
        self.saved = dict(self.factory.services)
        self.saved_retry_at = self.factory._cassandra_retry_at
        self.factory.services.pop('cassandra_session', None)
        self.factory._cassandra_retry_at = 0.0
        FakeCluster.instances, FakeCluster.fail = [], False
        p = patch.dict(sys.modules, {**fake_driver_modules(), **fake_auth_module()})
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        self.factory.services.clear()
        self.factory.services.update(self.saved)
        self.factory._cassandra_retry_at = self.saved_retry_at

    def test_cluster_gets_auth_provider_and_ssl_context(self):
        with patch.dict(os.environ, {"CASSANDRA_HOST": "db.example", "CASSANDRA_USERNAME": "app",
                                     "CASSANDRA_PASSWORD": "s3cret", "CASSANDRA_SSL": "true"}):
            self.factory.create_cassandra_session()
        kwargs = FakeCluster.instances[0].kwargs
        self.assertEqual(kwargs["auth_provider"].username, "app")
        self.assertIsInstance(kwargs["ssl_context"], ssl.SSLContext)

    def test_default_env_passes_no_security_options(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("CASSANDRA_")}
        with patch.dict(os.environ, {**env, "CASSANDRA_HOST": "cassandra"}, clear=True):
            self.factory.create_cassandra_session()
        self.assertNotIn("auth_provider", FakeCluster.instances[0].kwargs)
        self.assertNotIn("ssl_context", FakeCluster.instances[0].kwargs)

    def test_bad_config_is_503_without_connecting_and_backs_off(self):
        with patch.dict(os.environ, {"CASSANDRA_HOST": "db.example", "CASSANDRA_SSL_CA_FILE": "/etc/ca.pem",
                                     "CASSANDRA_RETRY_COOLDOWN_S": "60"}):
            with self.assertRaisesRegex(DependencyUnavailable, "Cấu hình Cassandra sai"):
                self.factory.create_cassandra_session()
            with self.assertRaisesRegex(DependencyUnavailable, "thử lại sau"):
                self.factory.create_cassandra_session()
        self.assertEqual(FakeCluster.instances, [])


if __name__ == "__main__":
    unittest.main()
