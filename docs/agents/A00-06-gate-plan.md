# A00-06 — Kế hoạch làm lại ma trận gate

Người làm: agent được giao (Gemini). Người ký: chủ repo (A00).
Base: `master` tại commit thêm file này. Kết quả: viết lại `docs/reports/gate-matrix.md`, cập nhật dòng A00-06.

## Vì sao phải làm lại

Bản hiện tại (`bdad8ca`) có số liệu tốt nhưng không dùng được để ký:

- **Phạm vi gate tự đặt, không theo bảng mục 9 của `docs/PROJECT_UPGRADE_PLAN.md`:**
  - G2 gốc là "pipeline bền", bản cũ đổi thành "Storage và Batch";
  - G3 gốc là "app local" (gateway/auth/API/web, 12 zone, command ACK, legacy), bản cũ đổi thành "doctor, tài nguyên,
    demo";
  - G4 gốc gồm batch/ML, data quality, E1–E5, CI, demo từ checkout sạch, bản cũ chỉ còn benchmark;
  - thiếu G5.
- **Trạng thái không hợp lệ:** dùng `IN_PROGRESS`, "PASS có điều kiện", "PASS (phạm vi Big Data local)". Mục 9 chỉ cho
  phép PASS, FAIL, NOT_RUN.
- **Xếp sai chỗ:** F5/F6 bị tính cho G1, trong khi phần lỗi là hành vi API của core (G3). `verify-archive` FAIL trên
  volume lịch sử bị tính là FAIL của code hiện tại mà chưa chứng minh nguyên nhân.
- **Bằng chứng lấy từ nhiều commit** mà không chứng minh code liên quan không đổi giữa các commit đó.

## Quy tắc bắt buộc

1. **Gate và tiêu chí:**
   - Lấy đúng bảng mục 9: G0a, G0b, G1, G2, G3, G4, G5. Không thêm, bớt hay đổi tên gate.
   - Mỗi cụm trong cột "Bằng chứng bắt buộc" thành một dòng tiêu chí, giữ nguyên chữ của plan.
   - Được tách một cụm thành nhiều dòng con (ví dụ "Gateway/auth/API/web" thành 4 dòng); không được bỏ cụm nào.
2. **Trạng thái:**
   - Mỗi dòng và mỗi gate chỉ được là `PASS`, `FAIL` hoặc `NOT_RUN`.
   - Gate `PASS` khi mọi dòng PASS. Có ít nhất một dòng FAIL thì gate `FAIL`. Không có FAIL nhưng có dòng NOT_RUN thì
     gate `NOT_RUN`.
   - Mục tiêu hiệu năng chưa đạt (5.000 msg/s) là `FAIL`, dù chức năng đã chạy (mục 9 và 10.2).
   - `SKIP` do thiếu dependency là `NOT_RUN`, không phải PASS.
3. **Mỗi dòng ghi đủ:**
   - tiêu chí;
   - cách chứng minh (lệnh, tên test cụ thể, hoặc artifact);
   - kết quả;
   - commit đã chạy;
   - đường dẫn evidence;
   - issue còn mở kèm task ID và owner (với FAIL), hoặc lý do và thứ cần có (với NOT_RUN).
4. **Một commit tích hợp:** chạy trên HEAD lúc bắt đầu, working tree sạch, ghi hash. Chỉ được dùng lại evidence của
   commit cũ khi chứng minh các file ảnh hưởng tới nó không đổi:
   - ghi lệnh `git diff --stat <commit_cũ>..HEAD -- <đường dẫn>` và kết quả rỗng vào cột cách chứng minh;
   - nếu có đổi thì chạy lại.
5. **Dữ liệu lịch sử tách khỏi code hiện tại:** kết quả trên volume `da_cnpm_242` có dữ liệu sinh trước một bản sửa
   (ví dụ `verify-archive`) thì:
   - chạy lại cùng lệnh trên project cô lập mới ở HEAD và lấy kết quả đó làm kết quả của dòng;
   - ghi kết quả trên volume chính ở mục riêng "Dữ liệu lịch sử", kèm bằng chứng nguyên nhân (thời điểm bản ghi so với
     commit sửa).

   Không chứng minh được nguyên nhân là dữ liệu cũ thì ghi FAIL.
6. **Không sửa code**, không sửa test để có PASS. Lỗi mới thì ghi FAIL kèm cách tái hiện và đề xuất owner.
7. **Stack và tài khoản:** giữ các quy tắc 2–5 và 9 của `docs/agents/A07-local-plan.md`:
   - project cô lập;
   - không `down -v`;
   - stack chính chỉ đọc;
   - dừng stack chính chỉ trong cửa sổ Q1 rồi chạy lại và kiểm doctor;
   - không để lộ secret.

   Tài khoản trong project cô lập theo Q2 ghi ở mục "Đã chốt" của plan đó. Mục đó trống thì hỏi chủ repo trước, không
   tự suy ra.
8. **Link:** mọi link trong báo cáo là link tương đối trong repo (`../../...`), không dùng `file://` hay đường dẫn
   tuyệt đối.
9. **Commit:** commit nhỏ, message tiếng Anh (`docs(reports): ...`). Không chuyển A00-06 sang `DONE`; chỉ A00 ký.

## Phân loại bằng chứng có sẵn

Dùng bảng này để đặt kết quả đã có vào đúng gate. Dòng nào chưa có bằng chứng thì chạy thêm theo mục "Việc cần chạy".

| Gate | Tiêu chí (mục 9) | Bằng chứng gợi ý |
| --- | --- | --- |
| G0a | Baseline commit | Manifest không ghi hash: tìm commit trước commit đổi tên (`git log --oneline --grep "move directories to target layout"`) và commit baseline của A00-01 trong task board; ghi hash và lệnh. Không xác định được thì FAIL |
| G0a | Migration manifest | `docs/agents/migration-manifest.md`: mọi đường dẫn mới còn tồn tại, đường dẫn cũ không còn, khớp layout trong `AGENTS.md`; liệt kê đường dẫn lệch |
| G0a | UTF-8 ignore đúng | `file .gitignore` (UTF-8, không BOM, không NUL); `git check-ignore -v .env services/auth/.env artifacts/x apps/web/node_modules` (F01) |
| G0a | Contract fixtures + owner map | `make test-contracts`; owner map là các dòng "**Sở hữu:**" của từng agent ở mục A00–A08 trong `docs/PROJECT_UPGRADE_PLAN.md`: kiểm mọi thư mục trong layout của `AGENTS.md` đều có owner, liệt kê thư mục chưa có |
| G0b | Build/check đã chọn chạy được | `make config` (mọi mode), `make test-all`, `make test-gateway`, `make test-spark`, `cd apps/web && npm run lint && npm run build` |
| G0b | Regression test cho auth bypass / JWT / cache / ngưỡng | Tên test cụ thể cho F02, F03, F07/F09, F08 (`grep` trong `tests/`, `services/**/test*`). Thiếu test cho mục nào thì dòng đó FAIL |
| G0b | Lỗi nền còn lại có ID/owner | Bảng F01–F16 (mục 2 của plan): đã sửa ở commit/test nào, hoặc còn mở + owner + task ID |
| G1 | MQTT→Kafka fixture | `python -m mqtt_bridge.verify` trên project cô lập ở HEAD; test bridge trong `bigdata/tests` |
| G1 | Session recovery | Fault F1 (bridge restart), F2 (Kafka restart), F11 (crash sau PUBACK) |
| G1 | Init HDFS/CQL/Redis | Container init healthy trên volume mới: `make smoke` ở HEAD và một project cô lập có `PIPELINE` (HDFS/Cassandra init) |
| G1 | Persistence/connection smoke | `make smoke` (Redis AOF restart); phần dữ liệu của F5 (Cassandra 0 mất dòng) và F7 (HDFS) |
| G2 | Bronze full provenance | `make verify-bronze` ở HEAD (offset + so byte với Kafka) |
| G2 | Cassandra logical uniqueness | `verify_q2.py`; F3 |
| G2 | Monotonic latest | F3 và F6 (key Redis không lùi); unit test Lua latest (ghi tên test) |
| G2 | Watermark/restart tests | Test Spark có watermark (ghi tên test trong `make test-spark`); F3, F4, F7; E5 |
| G3 | Gateway/auth | `make smoke` (JWT, RBAC 401/403, rate limit), `make test-gateway` |
| G3 | API | Unit API trong `tests/unit`; F5/F6 phần API (xem ghi chú bên dưới); F8 (stale) |
| G3 | Web | lint/build; xem trang sau đăng nhập bằng browser thật. Không có browser hoặc Q2 không cho tạo tài khoản thì `NOT_RUN` |
| G3 | 12 zone / 111 streams | Chỉ đọc trên stack chính: `/api/bigdata/zones` đủ 12 zone; đếm 111 key latest trong Redis hoặc 111 luồng trong một cửa sổ bronze, ghi lệnh |
| G3 | 10 card đúng scope | API: `/zones/{gh}/{zone}/latest` đủ 10 sensor, `water_level` scope `greenhouse`. Phần hiển thị card trên web: browser, nếu không thì `NOT_RUN` |
| G3 | Command ACK | F9, F10, F11; bật/tắt bơm qua gateway trong checkout sạch (`202` rồi `state=on`) |
| G3 | Legacy regression | Test offline legacy (`tests/unit/test_core_ports.py`, `test_bigdata_mode_no_credentials.py`), `make config MODE=legacy` fail-fast. Chạy live legacy là dòng riêng `NOT_RUN` (không có credential) |
| G4 | Batch/ML artifacts | `make batch-status`; artifact B0–B3 (A06); chạy `b3` trên lake mới ở HEAD: lỗi `rc=1` thay vì `insufficient_data` thì FAIL, owner A06 |
| G4 | Data quality evaluation | Báo cáo B2 precision/recall (`make backfill-b2`); `make verify-archive` trên project cô lập ở HEAD |
| G4 | E1–E5 | `docs/reports/benchmark.md`: E1 5.000 msg/s chưa đạt thì FAIL; E2 browser và E3 3/12 partition `NOT_RUN` |
| G4 | CI | `NOT_RUN`: repo chưa có remote, workflow chưa chạy |
| G4 | Demo từ checkout sạch | `docs/reports/demo-script.md` (A07-07), kèm điều kiện dùng lại ở quy tắc 4 |
| G5 | Endpoint/profile cloud, fixture qua cloud, connectivity/teardown | `NOT_RUN` (A08 chờ provider/credential) |

**F5/F6:** core đã được sửa ở `cad92a4` (Redis timeout, `RedisError` → 503, kết nối lại Cassandra) và `0f3f3de`
(`/health` không còn khóa event loop), và F5/F6 đã được chạy lại sau bản sửa (kết quả ở mục chạy lại trong
`docs/reports/fault-matrix.md`). Dùng lượt chạy lại đó nếu đường dẫn `services/core-operations/` không đổi tới HEAD;
nếu có đổi thì chạy lại `make fault-matrix CASE=F5,F6`.

## Việc cần chạy

1. **Ghi môi trường:** HEAD, `git status` sạch, `make doctor`, `make manifest`.
2. **Offline trên HEAD:**
   - `make config` cho mọi mode (bigdata, pipeline, tools, backfill, DEV_SMALL, legacy);
   - `make test-all`, `make test-spark`;
   - web lint/build.
3. **Project cô lập trên HEAD:**
   - `make smoke`, `make fault-downlink`;
   - `mqtt_bridge.verify` (G1);
   - `verify-archive` và `b3` trên lake mới (G4);
   - F5/F6 nếu không dùng lại được.
4. **Stack chính, chỉ đọc:** `make verify-bronze`, `make batch-status`, đếm 12 zone / 111 streams, kiểm 10 sensor của
   `/latest`, ghi kết quả `verify-archive` trên volume chính vào mục "Dữ liệu lịch sử".
5. **Tìm tên test** cho G0b (F02, F03, F07/F09, F08) và G2 (watermark, Lua latest). Ghi đường dẫn file và tên hàm test,
   không ghi chung chung "có test".
6. **Đối chiếu evidence cũ:** với mỗi kết quả lấy từ báo cáo A07 (fault, benchmark, resources, demo), chạy
   `git diff --stat` theo quy tắc 4 rồi quyết định dùng lại hay chạy lại.

## Cấu trúc báo cáo `docs/reports/gate-matrix.md`

1. **Đầu báo cáo:** commit tích hợp, ngày chạy, máy, cửa sổ dừng stack chính (nếu có), quyết định Q1–Q3 đang áp dụng.
2. **Bảng tổng:** mỗi gate một dòng gồm trạng thái, số dòng PASS/FAIL/NOT_RUN, mốc R tương ứng theo mục 9 (G0b → R0,
   G2 → R1, G3 → R2, G4 → R3, G5 → R4). Mốc R chỉ đạt khi gate tương ứng PASS.
3. **Bảng chi tiết từng gate**, theo mẫu:

   ```markdown
   ### G2 — Pipeline bền — FAIL

   | Tiêu chí (mục 9) | Cách chứng minh | Kết quả | Commit | Evidence | Issue mở |
   | --- | --- | --- | --- | --- | --- |
   | Bronze full provenance | `make verify-bronze LAST=50000` trên `da_cnpm_242` | PASS | `<hash>` | `../../artifacts/a07/<run>/verify_q1.json` | — |
   | Watermark/restart tests | `test_spark_watermark.py::test_...` trong `make test-spark`; F3, F4, F7 | PASS | `<hash>` | ... | — |
   ```

4. **Dữ liệu lịch sử:** kết quả trên volume chính khác với project sạch, kèm nguyên nhân đã chứng minh.
5. **Issue mở:** danh sách FAIL và NOT_RUN gom theo owner (A00, A01, A02, A04, A05, A06, A08), mỗi dòng một task ID.
6. **Volume/project test tạo thêm** trong lượt này (theo Q3).

## Tiêu chí xong

- Đủ 7 gate, tiêu chí khớp từng cụm của bảng mục 9. Mọi trạng thái thuộc PASS/FAIL/NOT_RUN. Trạng thái gate suy ra
  đúng quy tắc 2.
- Mọi PASS có evidence trên HEAD, hoặc được dùng lại với `git diff` rỗng ghi kèm.
- Mọi FAIL có task ID và owner. Mọi NOT_RUN có lý do và thứ cần có để chạy.
- Không còn link `file://` hay đường dẫn tuyệt đối.
- Dòng A00-06 trong task board ghi commit tích hợp, trạng thái từng gate và đường dẫn báo cáo, giữ trạng thái chờ A00
  ký.
- Stack chính chạy lại bình thường nếu đã dừng: `make doctor` 0 FAIL, web 200.
