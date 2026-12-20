"""Cấu hình Spark Cassandra Connector (host, đăng nhập, TLS) từ env, dùng chung cho Q2–Q4, B1 và B2.

Biến môi trường (để trống = không bật, như Cassandra local trong compose):
- `CASSANDRA_HOST`/`CASSANDRA_PORT`: mặc định `cassandra`/`9042`.
- `CASSANDRA_USERNAME`/`CASSANDRA_PASSWORD`: PasswordAuthenticator; phải đặt cả hai hoặc bỏ trống cả hai.
- `CASSANDRA_SSL`: `true` để mã hóa kết nối client và kiểm chứng chỉ của server.
- `CASSANDRA_SSL_CA_FILE`: file PEM chứa CA của cluster (một hoặc nhiều chứng chỉ). Trống thì dùng kho CA của JVM.
  Connector cần truststore Java nên file PEM được đổi sang JKS bằng `keytool` lúc tạo SparkSession.
- `CASSANDRA_WRITE_CONCURRENCY`/`CASSANDRA_WRITE_BATCH_ROWS`: số batch ghi đồng thời và số dòng mỗi batch của một task
  (trống = mặc định của connector). Cosmos DB tính tiền và giới hạn theo throughput nên cần ghi đều, từng dòng một.

Connector 3.5.1 luôn tắt kiểm hostname (`SSL_HOSTNAME_VALIDATION` = false, không có option để bật): Spark kiểm chứng
chỉ có do CA tin cậy ký, không kiểm tên. Core (driver Python) thì có kiểm, xem `CASSANDRA_SSL_CHECK_HOSTNAME`.

Phần dựng cấu hình là Python thuần (test không cần Spark); chỉ `build_truststore` cần `keytool`.
"""
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, Mapping, Optional

log = logging.getLogger(__name__)

# Truststore chỉ chứa chứng chỉ CA công khai, không chứa khóa bí mật: mật khẩu này không bảo vệ gì, keytool chỉ
# bắt buộc phải có (tối thiểu 6 ký tự).
TRUSTSTORE_PASSWORD = "changeit"
# Mặc định của connector 3.5.1 chỉ có TLS_RSA_WITH_AES_{128,256}_CBC_SHA, đã bị JDK 11 bản mới tắt: handshake báo
# "No appropriate protocol". Dùng TLS 1.3 và ECDHE + AES-GCM của TLS 1.2 (không có CHACHA20: JDK 11 chưa hỗ trợ).
CIPHER_SUITES = ("TLS_AES_256_GCM_SHA384", "TLS_AES_128_GCM_SHA256",
                 "TLS_ECDHE_ECDSA_WITH_AES_256_GCM_SHA384", "TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256",
                 "TLS_ECDHE_RSA_WITH_AES_256_GCM_SHA384", "TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256")
_PEM_CERT = re.compile(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.S)
_TRUE = ("1", "true", "yes", "on")
_FALSE = ("0", "false", "no", "off")


def env_flag(env: Mapping[str, str], name: str, default: bool) -> bool:
    """Cờ true/false. Giá trị lạ là lỗi cấu hình: không đoán, để TLS không bị tắt vì gõ nhầm."""
    raw = (env.get(name) or "").strip().lower()
    if not raw:
        return default
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise ValueError(f"{name} phải là true hoặc false, nhận {env.get(name)!r}")


def credentials(env: Mapping[str, str]) -> Optional[tuple]:
    """(username, password) hoặc None. Chỉ đặt một trong hai là lỗi: dễ tưởng đã bật đăng nhập mà không phải."""
    username, password = env.get("CASSANDRA_USERNAME") or "", env.get("CASSANDRA_PASSWORD") or ""
    if bool(username) != bool(password):
        raise ValueError("Cần đặt cả CASSANDRA_USERNAME lẫn CASSANDRA_PASSWORD, hoặc bỏ trống cả hai")
    return (username, password) if username else None


def ssl_ca_file(env: Mapping[str, str]) -> Optional[str]:
    """None khi tắt TLS; "" khi bật TLS và dùng kho CA mặc định; còn lại là đường dẫn file PEM."""
    use_ssl = env_flag(env, "CASSANDRA_SSL", False)
    ca_file = env.get("CASSANDRA_SSL_CA_FILE") or ""
    if ca_file and not use_ssl:
        # Có CA mà quên bật TLS thì kết nối vẫn chạy bằng plaintext: báo lỗi thay vì âm thầm gửi mật khẩu không mã hóa.
        raise ValueError("CASSANDRA_SSL_CA_FILE chỉ dùng được khi CASSANDRA_SSL=true")
    if not use_ssl:
        return None
    if ca_file and not Path(ca_file).is_file():
        raise FileNotFoundError(f"CASSANDRA_SSL_CA_FILE={ca_file} không tồn tại")
    return ca_file


def spark_conf(env: Optional[Mapping[str, str]] = None, host: Optional[str] = None, port: Optional[int] = None,
               truststore_dir: Optional[str] = None) -> Dict[str, str]:
    """Các key `spark.cassandra.*` cần đặt trên SparkSession. `host`/`port` ghi đè env (Config của Q2–Q4)."""
    env = os.environ if env is None else env
    conf = {"spark.cassandra.connection.host": host or env.get("CASSANDRA_HOST") or "cassandra",
            "spark.cassandra.connection.port": str(port or env.get("CASSANDRA_PORT") or "9042")}
    for name, key in (("CASSANDRA_WRITE_CONCURRENCY", "spark.cassandra.output.concurrent.writes"),
                      ("CASSANDRA_WRITE_BATCH_ROWS", "spark.cassandra.output.batch.size.rows")):
        raw = (env.get(name) or "").strip()
        if raw:
            if not raw.isdigit() or int(raw) < 1:
                raise ValueError(f"{name} phải là số nguyên ≥ 1, nhận {raw!r}")
            conf[key] = str(int(raw))
    creds = credentials(env)
    if creds:
        # Spark che giá trị của key có chữ "password" trong UI/log (spark.redaction.regex mặc định).
        conf["spark.cassandra.auth.username"], conf["spark.cassandra.auth.password"] = creds
    ca_file = ssl_ca_file(env)
    if ca_file is not None:
        conf["spark.cassandra.connection.ssl.enabled"] = "true"
        conf["spark.cassandra.connection.ssl.enabledAlgorithms"] = ",".join(CIPHER_SUITES)
        if ca_file:
            conf["spark.cassandra.connection.ssl.trustStore.path"] = build_truststore(ca_file, truststore_dir)
            conf["spark.cassandra.connection.ssl.trustStore.password"] = TRUSTSTORE_PASSWORD
            conf["spark.cassandra.connection.ssl.trustStore.type"] = "JKS"
        log.info("Cassandra TLS bật (CA: %s); connector không kiểm hostname của chứng chỉ",
                 ca_file or "kho CA của JVM")
    return conf


def configure(builder, env: Optional[Mapping[str, str]] = None, host: Optional[str] = None,
              port: Optional[int] = None):
    """Đặt `spark_conf` lên một `SparkSession.Builder`, trả lại builder."""
    for key, value in spark_conf(env, host=host, port=port).items():
        builder = builder.config(key, value)
    return builder


def build_truststore(ca_file: str, directory: Optional[str] = None, keytool: Optional[str] = None) -> str:
    """Đổi file PEM (một hoặc nhiều CA) thành truststore JKS, trả đường dẫn. Mỗi lần gọi một thư mục tạm mới.

    keytool chỉ nhập chứng chỉ đầu tiên của một file, nên tách từng chứng chỉ ra để nhập đủ cả chuỗi CA.
    """
    certs = _PEM_CERT.findall(Path(ca_file).read_text(encoding="utf-8"))
    if not certs:
        raise ValueError(f"{ca_file} không chứa chứng chỉ PEM nào (cần khối BEGIN CERTIFICATE)")
    keytool = keytool or find_keytool()
    directory = directory or tempfile.mkdtemp(prefix="cassandra-truststore-")
    store = os.path.join(directory, "truststore.jks")
    for i, cert in enumerate(certs):
        pem = os.path.join(directory, f"ca-{i}.pem")
        Path(pem).write_text(cert + "\n", encoding="utf-8")
        result = subprocess.run([keytool, "-importcert", "-noprompt", "-alias", f"cassandra-ca-{i}", "-file", pem,
                                 "-keystore", store, "-storetype", "JKS", "-storepass", TRUSTSTORE_PASSWORD],
                                capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"keytool không nhập được chứng chỉ thứ {i + 1} của {ca_file}: "
                               f"{(result.stderr or result.stdout).strip()}")
    return store


def find_keytool() -> str:
    java_home = os.environ.get("JAVA_HOME")
    if java_home and os.access(os.path.join(java_home, "bin", "keytool"), os.X_OK):
        return os.path.join(java_home, "bin", "keytool")
    found = shutil.which("keytool")
    if found:
        return found
    raise RuntimeError("Không tìm thấy keytool (JAVA_HOME/bin hoặc PATH) để tạo truststore từ CASSANDRA_SSL_CA_FILE")
