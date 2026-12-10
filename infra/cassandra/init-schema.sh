#!/bin/sh
# Áp dụng packages/contracts/cql/schema.cql, nguồn chuẩn duy nhất (ADR-0002), vào Cassandra, rồi các migration
# packages/contracts/cql/migrations/*.cql theo thứ tự tên. Idempotent: schema dùng IF NOT EXISTS, migration dùng
# ADD IF NOT EXISTS. IF NOT EXISTS không thêm cột mới vào bảng đã có, nên keyspace cũ cần migration để có cùng
# trạng thái với schema.cql. Lỗi thì exit != 0 để compose báo rõ.
#
# Đăng nhập/TLS dùng cùng biến với core và Spark (để trống = Cassandra local, không auth, không TLS):
#   CASSANDRA_USERNAME / CASSANDRA_PASSWORD, CASSANDRA_SSL=true, CASSANDRA_SSL_CA_FILE (PEM; trống = kho CA hệ thống).
# cqlsh kiểm chứng chỉ do CA tin cậy ký nhưng không kiểm hostname.
set -eu

HOST="${CASSANDRA_HOST:-cassandra}"
PORT="${CASSANDRA_PORT:-9042}"
USERNAME="${CASSANDRA_USERNAME:-}"
PASSWORD="${CASSANDRA_PASSWORD:-}"
SSL="$(printf '%s' "${CASSANDRA_SSL:-}" | tr '[:upper:]' '[:lower:]')"
CA_FILE="${CASSANDRA_SSL_CA_FILE:-}"

# Tham số chung của mọi lệnh cqlsh, giữ trong "$@".
set --
if [ -n "$USERNAME" ] || [ -n "$PASSWORD" ]; then
  if [ -z "$USERNAME" ] || [ -z "$PASSWORD" ]; then
    echo "Cần đặt cả CASSANDRA_USERNAME lẫn CASSANDRA_PASSWORD, hoặc bỏ trống cả hai" >&2
    exit 1
  fi
  # File credentials tạm (chỉ chủ đọc được) thay cho `-p`: mật khẩu không hiện trong danh sách tiến trình.
  CREDENTIALS="$(umask 077 && mktemp)"
  trap 'rm -f "$CREDENTIALS"' EXIT
  printf '[plain_text_auth]\nusername = %s\npassword = %s\n' "$USERNAME" "$PASSWORD" > "$CREDENTIALS"
  set -- "$@" --credentials "$CREDENTIALS"
fi
case "$SSL" in
  1|true|yes|on)
    [ -n "$CA_FILE" ] || CA_FILE=/etc/ssl/certs/ca-certificates.crt
    if [ ! -f "$CA_FILE" ]; then
      echo "CASSANDRA_SSL_CA_FILE=$CA_FILE không tồn tại" >&2
      exit 1
    fi
    export SSL_CERTFILE="$CA_FILE" SSL_VALIDATE=true
    set -- "$@" --ssl
    ;;
  ""|0|false|no|off)
    if [ -n "$CA_FILE" ]; then
      echo "CASSANDRA_SSL_CA_FILE chỉ dùng được khi CASSANDRA_SSL=true" >&2
      exit 1
    fi
    ;;
  *)
    echo "CASSANDRA_SSL phải là true hoặc false, nhận '$SSL'" >&2
    exit 1
    ;;
esac

i=0
until out="$(cqlsh "$HOST" "$PORT" "$@" -e "SELECT release_version FROM system.local" 2>&1)"; do
  # Sai mật khẩu/chứng chỉ không tự hết khi chờ: dừng ngay thay vì đợi đủ 5 phút.
  case "$out" in
    *AuthenticationFailed*|*"Bad credentials"*|*"certificate verify failed"*|*CERTIFICATE_VERIFY_FAILED*)
      echo "Cassandra $HOST:$PORT từ chối kết nối (đăng nhập hoặc TLS):" >&2
      echo "$out" >&2
      exit 1
      ;;
  esac
  i=$((i + 1))
  if [ "$i" -ge 60 ]; then
    echo "Cassandra $HOST:$PORT không sẵn sàng sau 5 phút:" >&2
    echo "$out" >&2
    exit 1
  fi
  echo "Chờ Cassandra $HOST:$PORT ($i)..."
  sleep 5
done

cqlsh "$HOST" "$PORT" "$@" -f /schema/schema.cql
for migration in /schema/migrations/*.cql; do
  [ -e "$migration" ] || continue
  echo "Migration $(basename "$migration")"
  cqlsh "$HOST" "$PORT" "$@" -f "$migration"
done
echo "Keyspace iot:"
cqlsh "$HOST" "$PORT" "$@" -e "SELECT table_name FROM system_schema.tables WHERE keyspace_name = 'iot'"
