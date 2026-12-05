# ADR-0001: Layout đích và hợp đồng v1

- Trạng thái: chấp nhận (A00-02/03).
- Layout theo mục 4 của kế hoạch; compose đặt `name: da_cnpm_242` để giữ tên volume cũ.
- Catalog v1.0.0 là nguồn chuẩn; quy tắc trạng thái: critical (cận ngoài, loại trừ) → warning (ngoài khoảng normal, bao gồm biên) → normal.
- `water_level` scope `greenhouse`, `zone_id=null`, MQTT key `_greenhouse`.
- Sensor event v1 thêm `scope`, `boot_id`, `dataset_id`; `message_id` ổn định qua retry.
- Chưa chốt (chờ spike): execution plan Spark stateful (A03-01), phiên bản stack (A01-06), ACK MQTT↔Kafka (A02-04).
- Cập nhật 2026-12-05: ACK MQTT↔Kafka đã chốt ở [ADR-0002](0002-contract-v1.1.md), cùng envelope Kafka, phản hồi lệnh bơm và
  bảng biểu diễn `water_level` ở từng lớp (thay cho dòng `water_level` ở trên ở phần Cassandra/API).
- Cập nhật 2026-12-05: execution plan Spark stateful (A03-01) đã chốt ở [ADR-0004](0004-spark-stateful-execution-plan.md).
