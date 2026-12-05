-- Cassandra CQL Schema for Greenhouse IoT & Big Data (v1.1.0)
-- Keyspace: iot. Nguồn chuẩn duy nhất; cassandra-init dùng file này (ADR-0002).
--
-- Cảm biến scope greenhouse (water_level) dùng zone_id = '_greenhouse' (catalog
-- topology.greenhouse_scope_key) ở MỌI bảng, vì zone_id nằm trong khóa và Cassandra không nhận null
-- ở khóa. API đổi lại thành zone_id = null khi trả ra ngoài; '_greenhouse' không lộ khỏi lớp lưu trữ.
CREATE KEYSPACE IF NOT EXISTS iot
  WITH replication = {'class': 'SimpleStrategy', 'replication_factor': 1};

-- 1. Raw Sensor Readings (Spark Q2, chỉ quality=valid)
-- Clustering by (event_time DESC, message_id ASC) guarantees idempotent upsert and millisecond collision handling.
CREATE TABLE IF NOT EXISTS iot.sensor_readings (
  greenhouse_id text,
  zone_id text,
  sensor_type text,
  day date,
  event_time timestamp,
  message_id text,
  device_id text,
  scope text,
  value double,
  unit text,
  status text,
  quality text,
  seq bigint,
  boot_id text,
  source text,                                -- simulator | replay | wokwi | device (payload)
  ingest_time timestamp,
  PRIMARY KEY ((greenhouse_id, zone_id, sensor_type, day), event_time, message_id)
) WITH CLUSTERING ORDER BY (event_time DESC, message_id ASC)
  AND default_time_to_live = 2592000          -- 30 ngày TTL
  AND compaction = {
    'class': 'TimeWindowCompactionStrategy',
    'compaction_window_unit': 'DAYS',
    'compaction_window_size': 1
  };

-- 2. 1-Minute Aggregations (from Spark Streaming Q3)
CREATE TABLE IF NOT EXISTS iot.sensor_agg_1m (
  greenhouse_id text,
  sensor_type text,
  day date,
  window_start timestamp,
  zone_id text,
  window_end timestamp,
  avg_value double,
  min_value double,
  max_value double,
  stddev_value double,
  count bigint,
  is_final boolean,
  PRIMARY KEY ((greenhouse_id, sensor_type, day), window_start, zone_id)
) WITH CLUSTERING ORDER BY (window_start DESC, zone_id ASC)
  AND default_time_to_live = 7776000;         -- 90 ngày TTL

-- 3. Alerts (from Spark Streaming Q4)
CREATE TABLE IF NOT EXISTS iot.alerts (
  greenhouse_id text,
  day date,
  event_time timestamp,
  alert_id text,
  zone_id text,
  device_id text,
  sensor_type text,
  rule text,
  severity text,
  value double,
  threshold double,
  message text,
  resolved boolean,
  resolved_at timestamp,
  PRIMARY KEY ((greenhouse_id, day), event_time, alert_id)
) WITH CLUSTERING ORDER BY (event_time DESC, alert_id ASC)
  AND default_time_to_live = 2592000;         -- 30 ngày TTL

-- 4. Daily Aggregated Statistics (from Batch B1)
CREATE TABLE IF NOT EXISTS iot.sensor_daily_stats (
  greenhouse_id text,
  sensor_type text,
  day date,
  zone_id text,
  avg_value double,
  min_value double,
  max_value double,
  p95_value double,
  stddev_value double,
  count bigint,
  expected_count bigint,
  pct_in_range double,
  completeness double,
  PRIMARY KEY ((greenhouse_id, sensor_type), day, zone_id)
) WITH CLUSTERING ORDER BY (day DESC, zone_id ASC);

-- 5. Soil Moisture Predictions / ML Forecast (from Batch B3)
CREATE TABLE IF NOT EXISTS iot.soil_moisture_forecast (
  greenhouse_id text,
  zone_id text,
  forecast_time timestamp,
  target_time timestamp,
  predicted double,
  model_version text,
  PRIMARY KEY ((greenhouse_id, zone_id), forecast_time)
) WITH CLUSTERING ORDER BY (forecast_time DESC)
  AND default_time_to_live = 604800;          -- 7 ngày TTL
