-- Schema 1.1.0 → 1.2.0: cột mô tả lần tính của B1 và TTL cho iot.sensor_daily_stats (ADR-0005).
-- Idempotent (Cassandra ≥ 4.1 hỗ trợ ADD IF NOT EXISTS); keyspace mới đã có các cột này từ schema.cql.
ALTER TABLE iot.sensor_daily_stats ADD IF NOT EXISTS (
  first_event timestamp,
  last_event timestamp,
  is_partial boolean,
  computed_at timestamp
);
ALTER TABLE iot.sensor_daily_stats WITH default_time_to_live = 34560000;
