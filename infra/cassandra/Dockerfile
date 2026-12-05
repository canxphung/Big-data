# Image chạy một lần để tạo keyspace/bảng từ contract. Build qua compose: context ./infra/cassandra,
# additional_contexts `contracts` (packages/contracts). Cần BuildKit.
FROM cassandra:4.1.9

COPY --from=contracts cql/schema.cql /schema/schema.cql
COPY --from=contracts cql/migrations /schema/migrations
COPY --chmod=0755 init-schema.sh /usr/local/bin/init-schema.sh

ENTRYPOINT ["/usr/local/bin/init-schema.sh"]
