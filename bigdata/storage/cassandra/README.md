# Cassandra

Schema nằm ở [packages/contracts/cql/schema.cql](../../../packages/contracts/cql/schema.cql), là nguồn
chuẩn duy nhất (ADR-0002). `cassandra-init` copy file đó lúc build, giống cách các image khác lấy
`sensor_catalog.json`; không giữ bản chép tay ở đây. Migration sau này (ALTER TABLE theo phiên bản)
đặt trong thư mục này.
