"""Áp dụng packages/contracts/cql/schema.cql lên Azure Cosmos DB for Apache Cassandra (thay cassandra_init khi ở cloud).

    python apply_schema.py /schema/schema.cql

init-schema.sh không dùng được ở đây: cqlsh của Cassandra 4.x không nối được Cosmos DB. Script đọc cùng schema chuẩn bằng
driver Python và điều chỉnh theo `COSMOS_CAPACITY_MODE`:
- `provisioned` (mặc định): thay `replication` bằng `cosmosdb_provisioned_throughput` dùng chung cho mọi bảng. Đặt qua
  `COSMOS_KEYSPACE_RUS`; không đặt throughput chung thì mỗi bảng được cấp và tính tiền riêng.
- `serverless`: giữ câu CREATE KEYSPACE chuẩn (Cosmos bỏ qua replication), không gửi bất kỳ throughput nào và không đọc
  `COSMOS_KEYSPACE_RUS`. Serverless từ chối provisioned/shared throughput.
- `compaction` của bảng.
Khóa, thứ tự clustering và TTL giữ nguyên. Tài liệu Cosmos DB nói option lúc tạo bảng bị bỏ qua nhưng cũng nói TTL được hỗ
trợ, nên TTL của từng bảng được đặt lại bằng ALTER TABLE: mất TTL thì dữ liệu không tự hết hạn và chi phí tăng mãi.
Không chạy cql/migrations: keyspace mới tạo từ schema.cql đã có đủ cột.
Idempotent (IF NOT EXISTS); chạy lại không đổi throughput của keyspace đã có. Đăng nhập/TLS dùng cùng biến CASSANDRA_* với core.
"""
import os
import re
import sys
from pathlib import Path
from typing import List, Mapping, Optional

MIN_RUS = 400
_REPLICATION = re.compile(r"WITH\s+replication\s*=\s*\{[^}]*\}", re.I)
_TABLE = re.compile(r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+([\w.]+)", re.I)
_TTL = re.compile(r"default_time_to_live\s*=\s*(\d+)", re.I)
_COMPACTION = re.compile(r"(WITH|AND)\s+compaction\s*=\s*\{[^}]*\}", re.I)


def statements(cql: str) -> List[str]:
    """Các câu lệnh CQL, đã bỏ chú thích `--` (chú thích của schema có chứa dấu chấm phẩy)."""
    bare = re.sub(r"--[^\n]*", "", cql)
    return [part.strip() for part in bare.split(";") if part.strip()]


def for_cosmos(statement: str, keyspace_rus: Optional[int]) -> str:
    if re.match(r"CREATE\s+KEYSPACE", statement, re.I):
        if keyspace_rus is None:  # serverless: replication được Cosmos bỏ qua, không cấp throughput
            return statement
        adapted, count = _REPLICATION.subn(f"WITH cosmosdb_provisioned_throughput={keyspace_rus}", statement)
        if count != 1:
            raise ValueError("CREATE KEYSPACE không có replication như mong đợi")
        return adapted
    match = _COMPACTION.search(statement)
    if match and match.group(1).upper() == "WITH":
        raise ValueError("compaction đứng đầu WITH: cần sửa apply_schema.py cho schema mới")
    return _COMPACTION.sub("", statement).strip()


def ttl_statement(statement: str) -> Optional[str]:
    """ALTER TABLE đặt lại TTL của một câu CREATE TABLE; None với câu lệnh khác."""
    table = _TABLE.match(statement)
    if not table:
        return None
    ttl = _TTL.search(statement)
    if not ttl:
        raise ValueError(f"bảng {table.group(1)} không có default_time_to_live")
    return f"ALTER TABLE {table.group(1)} WITH default_time_to_live = {ttl.group(1)}"


def build_plan(cql: str, rus: Optional[int]) -> List[str]:
    plan = []
    for statement in statements(cql):
        plan.append(for_cosmos(statement, rus))
        plan += filter(None, [ttl_statement(statement)])
    return plan


def keyspace_rus(raw: str) -> int:
    if not raw.isdigit() or int(raw) < MIN_RUS or int(raw) % 100:
        raise ValueError(f"COSMOS_KEYSPACE_RUS phải là bội số của 100 và ≥ {MIN_RUS}, nhận {raw!r}")
    return int(raw)


def plan_from_env(cql: str, env: Mapping[str, str]) -> List[str]:
    mode = (env.get("COSMOS_CAPACITY_MODE") or "provisioned").strip().lower()
    if mode not in ("provisioned", "serverless"):
        raise ValueError(f"COSMOS_CAPACITY_MODE phải là provisioned hoặc serverless, nhận {mode!r}")
    rus = None if mode == "serverless" else keyspace_rus(env.get("COSMOS_KEYSPACE_RUS") or "1000")
    return build_plan(cql, rus)


def main(argv: List[str]) -> int:
    plan = plan_from_env(Path(argv[1]).read_text(encoding="utf-8"), os.environ)
    sys.path.insert(0, "/app")  # image của core
    from cassandra.cluster import Cluster
    from src.adapters.bigdata.cassandra_security import cluster_security_options, describe

    host, port = os.environ["CASSANDRA_HOST"], int(os.environ.get("CASSANDRA_PORT") or "10350")
    security = cluster_security_options()
    cluster = Cluster([host], port=port, connect_timeout=15, control_connection_timeout=15, **security)
    try:
        session = cluster.connect()
        session.default_timeout = 120  # tạo bảng trên Cosmos DB chậm hơn Cassandra nhiều
        for statement in plan:
            print(re.sub(r"\s+", " ", statement)[:90])
            session.execute(statement)
        tables = sorted(row.table_name for row in session.execute(
            "SELECT table_name FROM system_schema.tables WHERE keyspace_name = 'iot'"))
    except Exception as exc:  # noqa: BLE001 - NoHostAvailable, đăng nhập, CQL...
        print(f"Cassandra {host}:{port} ({describe(security)}): {exc}", file=sys.stderr)
        return 1
    finally:
        cluster.shutdown()
    print(f"Keyspace iot trên {host}: {', '.join(tables)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
