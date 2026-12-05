# ADR-0003: Quyền điều khiển bơm theo ưu tiên và idempotency của lệnh

- Trạng thái: chấp nhận (2026-12-05, triển khai A04-07). Cụ thể hóa kế hoạch mục 5.4: "mỗi zone có một
  chủ điều khiển tại một thời điểm; manual override, lịch và auto có ưu tiên và TTL".
- Contract: `redis_keys.json` 1.2.0 (key `gh:{gh}:z:{zone}:pump:control`), OpenAPI 1.2.0.

## Quyết định

1. **Ưu tiên** `user` (thủ công) > `schedule` > `auto`.
   - Lệnh qua API `/api/bigdata/.../pump/{action}` là `user`.
   - Bộ điều khiển cũ map `source` sang actor: `manual` và `system` (tắt khi dừng hệ thống) → `user`; `schedule` → `schedule`; `auto` → `auto`.
2. **Quyền điều khiển zone** nằm ở `gh:{gh}:z:{zone}:pump:control` (hash: actor, priority, command_id, action, until), tự hết hạn bằng `PEXPIREAT until`.
   - Lệnh của actor có ưu tiên **thấp hơn** chủ hiện tại bị từ chối: API trả 409 kèm `holder` và `until`. Lệnh của actor cùng hoặc cao hơn thì giành quyền.
   - **ON:** giữ quyền tới hạn nhận lệnh + `duration_s`.
   - **OFF thủ công:** luôn được chạy, giữ quyền thêm `PUMP_MANUAL_HOLD_S` (mặc định 900 s) để lịch/auto không bật lại ngay.
   - **OFF của lịch/auto:** trả quyền.
   - Kiểm tra quyền, nhận quyền và tạo `cmd:{id}` nằm trong một Lua script. Kafka không nhận lệnh thì hoàn tác: xóa lệnh, trả lại quyền cũ.
3. **Trả quyền khi lệnh không có tác dụng.** Kết quả `rejected`/`expired`/`failed`, hoặc `failed/no_result` khi quá hạn, xóa quyền nếu quyền vẫn thuộc lệnh đó. Nhờ vậy lệnh hỏng không chặn lịch/auto tới hết hạn.
4. **Idempotency.** Header `Idempotency-Key` (1–128 ký tự ASCII in được), phạm vi theo zone, hiệu lực 1 ngày (bằng TTL của `cmd:{id}`).
   - `command_id = uuid5(namespace, "{gh}/{zone}/{key}")`, nên không cần key Redis riêng.
   - Gửi lại cùng key thì trả lại lệnh cũ với trạng thái hiện tại (200, `replayed = true`). Cùng key mà action hoặc duration khác thì 409. Hai request cùng key đến đồng thời chỉ tạo một lệnh, vì Lua kiểm tra `cmd:{id}` đã tồn tại chưa.
5. **Tự dừng của bộ điều khiển cũ** (`scheduled_stop`) dùng lại actor của lần bật tương ứng, để lần tưới thủ công không bị tắt bằng quyền `schedule`. Ở Big Data, thiết bị tự tắt theo `duration_s`; lệnh OFF này chỉ để chắc chắn.

## Hệ quả

- Lệnh `applied` tới muộn sau khi đã ghi `failed/no_result` vẫn đổi lệnh thành `applied`, nhưng quyền đã bị trả. Trong khoảng đó, actor ưu tiên thấp hơn có thể gửi lệnh vào zone. Chấp nhận được vì thiết bị vẫn tự tắt theo `duration_s`.
- Không có hàng đợi lệnh theo ưu tiên: lệnh bị từ chối không được giữ để chạy sau. Bên gọi (lịch, auto) quyết định thử lại ở chu kỳ sau.
