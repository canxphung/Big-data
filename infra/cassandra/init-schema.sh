#!/bin/sh
# Áp dụng packages/contracts/cql/schema.cql, nguồn chuẩn duy nhất (ADR-0002), vào Cassandra.
# Idempotent: schema dùng IF NOT EXISTS. Lưu ý IF NOT EXISTS không thêm cột mới vào bảng đã có:
# đổi cột sau này cần migration trong bigdata/storage/cassandra/. Lỗi thì exit != 0 để compose báo rõ.
set -eu

HOST="${CASSANDRA_HOST:-cassandra}"
PORT="${CASSANDRA_PORT:-9042}"

i=0
until cqlsh "$HOST" "$PORT" -e "SELECT release_version FROM system.local" >/dev/null 2>&1; do
  i=$((i + 1))
  if [ "$i" -ge 60 ]; then
    echo "Cassandra $HOST:$PORT không sẵn sàng sau 5 phút" >&2
    exit 1
  fi
  echo "Chờ Cassandra $HOST:$PORT ($i)..."
  sleep 5
done

cqlsh "$HOST" "$PORT" -f /schema/schema.cql
echo "Keyspace iot:"
cqlsh "$HOST" "$PORT" -e "SELECT table_name FROM system_schema.tables WHERE keyspace_name = 'iot'"
