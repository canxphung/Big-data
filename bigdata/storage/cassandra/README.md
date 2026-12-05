# Cassandra

Schema nằm ở [packages/contracts/cql/schema.cql](../../../packages/contracts/cql/schema.cql), là nguồn
chuẩn duy nhất (ADR-0002). Service `cassandra_init` ([infra/cassandra](../../../infra/cassandra/)) copy file đó
lúc build và chạy nó một lần khi Cassandra healthy, giống cách các image khác lấy `sensor_catalog.json`;
không giữ bản chép tay ở đây. Migration (ALTER TABLE theo phiên bản, idempotent) nằm cạnh schema ở
[packages/contracts/cql/migrations](../../../packages/contracts/cql/migrations/); `cassandra_init` chạy chúng theo thứ tự
tên sau `schema.cql`, nên keyspace cũ và keyspace mới có cùng trạng thái.
