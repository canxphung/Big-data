# A05 — Kế hoạch chỉnh giao diện web

Người làm: agent được giao (Gemini). Người duyệt: chủ repo (A00).
Base: `master` tại commit `f93203c`. Task liên quan: A05-07 (`IN_PROGRESS`, còn thiếu kiểm mobile/keyboard).

## Mục tiêu

Làm giao diện đồng bộ, gọn và dùng được trên mobile/bàn phím. **Không thiết kế lại từ đầu.** Mọi hành vi dữ liệu
đã nghiệm thu ở A05-02 → A05-06 phải giữ nguyên.

## Quy tắc bắt buộc

1. Chỉ sửa trong `apps/web/` và đúng dòng A05-07 của `docs/agents/task-board.md`. Không sửa backend, gateway, contract
   (`packages/contracts/`), compose, `.env`. Cần đổi API/contract thì dừng và viết đề xuất kèm ví dụ cho A00.
2. Không thêm dependency mới khi chưa được duyệt. Được phép gỡ dependency không còn dùng.
3. Không đưa lại dữ liệu giả: không `Math.random`, không mock trong đường chạy thật, không đổi `null` thành `0`,
   không bỏ các trạng thái loading/empty/error/stale/disconnected, giữ `event_time` gốc.
4. Màu/ngưỡng trạng thái cảm biến lấy từ catalog/backend qua `src/utils/sensorPresentation.js` và
   `src/pages/Zones/zoneFormat.js`. Không thêm bảng ngưỡng chỉnh tay mới. Trạng thái luôn có chữ hoặc icon, không chỉ
   dựa vào màu.
5. Không đổi luồng bơm (`src/pages/Zones/PumpControl.jsx`): pending → applied/rejected/expired/failed, timeout 90 s,
   `Idempotency-Key`, ẩn nút với role không có quyền. Chỉ được sửa trình bày.
6. Không tự tạo tài khoản admin/manager trên stack thật. Dùng tài khoản chủ repo cấp qua biến môi trường của phiên
   làm việc; không ghi mật khẩu/token vào repo, log hay ảnh chụp.
7. Không `docker compose down -v`. Rebuild web: `docker compose -f compose.yaml --profile bigdata up -d --build web`.
8. Xóa file chỉ sau khi `grep` chứng minh không còn ai import (kể cả `routers.jsx`). Ghi lệnh `grep` vào báo cáo.
9. Commit đổi tên tách riêng khỏi commit đổi nội dung. Mỗi giai đoạn dưới đây một hoặc vài commit nhỏ, message tiếng Anh
   kiểu `refactor(web): ...`, `fix(web): ...`. Commit xong mới sang giai đoạn sau; không để hàng chục file chưa commit.
10. Không đánh dấu PASS cho thứ chưa chạy. Không có browser thì ghi `NOT_RUN` và lý do.

## Mốc hiện tại (đo ngày 2026-12-07)

- `npm run lint`: 0 error, 13 warning (NotificationToast 1, AuthContext 5, ScheduleContext 2, Admin 1, SignUp 1,
  routers 3).
- `npm run build`: một chunk JS 1.139,67 kB (gzip 340,49 kB), CSS 55,38 kB; Vite cảnh báo chunk > 500 kB.
- Hai thư viện biểu đồ: `react-chartjs-2`/`chart.js` chỉ ở `src/components/SensorChart.jsx` (dùng bởi
  `pages/AI/AdvancedAnalytics.jsx`); `recharts` ở `components/Graph.jsx`, `pages/Zones/HistoryChart.jsx`,
  `pages/Zones/ZoneComparisonChart.jsx`.
- Hai bộ icon: `lucide-react` (25 file) và `react-icons` (Login, Footer, Header, Schedule, BubbleIcon).
- `framer-motion` có trong `package.json`, 0 file dùng.
- Có vẻ không còn ai dùng (phải kiểm lại): `components/BubbleIcon.jsx`, `components/sensorDashboard.jsx`,
  `components/DeviceStatusMonitor.jsx` (chỉ được nhắc trong comment).
- 29 mã màu hex viết cứng: LandingPage 9, Login 6, HistoryChart 6, Graph 6, DevicesCard 5, ZoneComparisonChart 3,
  SignUp 2, zoneFormat 1, AdvancedAnalytics 1. Màu chính đang dùng nhiều nhất là `blue-600/700`.
- Tailwind v4 qua `@tailwindcss/vite`, `src/index.css` mới có `@import "tailwindcss";`, chưa có `@theme`.
- Thư mục sai chính tả `src/pages/LangdingPage/`.

## Giai đoạn 0 — Chụp hiện trạng

1. Chạy `npm run lint` và `npm run build`, ghi lại số liệu.
2. Nếu có browser automation: chụp mỗi trang ở 375 px, 768 px và 1280 px trước khi sửa. Trang: `/login-as`,
   `/login/customer`, `/register`, `/`, `/bigdata` (cả chi tiết một zone), `/devices`, `/reports`, `/schedule`,
   `/config-device`, `/profile`, `/admin`. Lưu vào `artifacts/ui/<run-id>/before/` (thư mục `artifacts/` bị ignore).
   Không có browser thì ghi `NOT_RUN`. Không tự thêm Playwright/Puppeteer vào `package.json`.
3. Liệt kê lỗi thấy được (tràn chữ, vỡ layout mobile, nút không bấm được bằng bàn phím, tương phản thấp) để làm
   giai đoạn 3.

## Giai đoạn 1 — Dọn code, không đổi giao diện

1. Viết lại `SensorChart.jsx` bằng `recharts`, giữ nguyên dữ liệu vào và hiển thị; gỡ `chart.js`, `react-chartjs-2`.
2. Đổi icon `react-icons` sang `lucide-react` (chọn icon tương đương); gỡ `react-icons`.
3. Gỡ `framer-motion`.
4. Xóa các component không còn ai dùng (theo quy tắc 8).
5. Đưa lint về 0 warning mà không đổi hành vi:
   - bỏ hai `eslint-disable` thừa (Admin, SignUp);
   - tách context/hằng số/helper ra file riêng để hết cảnh báo fast refresh (AuthContext, ScheduleContext,
     routers.jsx);
   - sửa dependency của `useEffect`/`useMemo` bằng `useCallback` đúng chỗ. Với `AuthContext`, kiểm lại: đăng nhập,
     reload trang vẫn đăng nhập, access token hết hạn tự refresh một lần, đăng xuất.
6. Tách chunk theo route bằng `React.lazy` + `Suspense` cho các trang nặng ít dùng (nhóm AI, Reports, Admin,
   ConfigDevice). Có fallback loading. Ghi cỡ bundle trước/sau.

## Giai đoạn 2 — Màu và token

1. Thêm `@theme` trong `src/index.css`: màu chính (giữ họ blue đang dùng), nền, chữ, viền, và nhóm trạng thái
   ok/warning/critical/stale. Không dùng màu trạng thái cho mục đích khác.
2. Thay hex viết cứng ở phần khung giao diện (LandingPage, Login, SignUp, DevicesCard) bằng token.
3. Gom màu series biểu đồ vào một file dùng chung (ví dụ `src/utils/chartTheme.js`) cho Graph, HistoryChart,
   ZoneComparisonChart, SensorChart. Dải "vùng bình thường" vẫn lấy từ catalog như hiện tại.
4. Màu trạng thái cảm biến tiếp tục đi qua `sensorPresentation.js`/`zoneFormat.js`; chỉ đổi giá trị màu sang token,
   không đổi logic chọn trạng thái.

## Giai đoạn 3 — Layout, mobile, bàn phím

1. Mọi trang trong danh sách ở giai đoạn 0 dùng được ở 375 px: không cuộn ngang (trừ bảng có vùng cuộn riêng), chữ
   không tràn, sidebar mở/đóng được.
2. Bàn phím: Tab tới được mọi nút/link/ô nhập, có viền focus nhìn thấy, nút là `<button>`, nút chỉ có icon có
   `aria-label`, modal đóng bằng Escape và giữ focus bên trong. Kiểm kỹ khối bơm và form lịch tưới.
3. Đầu trang thống nhất: tiêu đề, mô tả ngắn, thời điểm cập nhật cuối nếu trang có dữ liệu realtime. Chỉ tạo
   component dùng chung (ví dụ `PageHeader`, `StateMessage`) khi có từ 3 chỗ lặp trở lên.
4. Nhãn tiếng Việt thống nhất (sidebar, tiêu đề, nút); không đổi route.

## Giai đoạn 4 — Đổi tên thư mục (commit riêng)

`src/pages/LangdingPage/` → `src/pages/LandingPage/`, sửa import. Commit này chỉ đổi tên.

## Kiểm tra mỗi giai đoạn

- `cd apps/web && npm run lint && npm run build` — PASS, ghi số warning và cỡ bundle.
- Từ root: `make test-contracts` và `make test-unit` vẫn PASS (không được đổi gì ngoài web).
- Rebuild web, `curl -s -o /dev/null -w '%{http_code}' http://localhost:5173/` trả 200; `/api/v1/health` qua web trả
  healthy.
- Có browser: chụp lại cùng bộ trang/viewport vào `artifacts/ui/<run-id>/after/`, kiểm trên dữ liệu thật của stack
  `make up MODE=bigdata PIPELINE=1`: `/bigdata` đổi zone, thẻ stale, biểu đồ 1/6/24 giờ, cảnh báo, Reports.

## Tiêu chí xong

- Lint 0 error, 0 warning; build PASS; bundle ban đầu nhỏ hơn mốc 1.139,67 kB.
- Chỉ còn `recharts` và `lucide-react`; `chart.js`, `react-chartjs-2`, `react-icons`, `framer-motion` đã gỡ.
- Không còn hex viết cứng ngoài file token/chart theme (ảnh SVG trong `assets/` không tính).
- Các trạng thái dữ liệu, luồng bơm, phân quyền, refresh token hoạt động như trước.
- Ảnh chụp trước/sau ở 3 viewport cho các trang chính, hoặc ghi rõ `NOT_RUN`.

## Báo cáo khi xong

Cho mỗi giai đoạn: commit hash, file đổi, lệnh đã chạy kèm kết quả (PASS/FAIL/NOT_RUN), số liệu lint/bundle trước
và sau, đường dẫn ảnh chụp, việc chưa làm và lý do. Cập nhật dòng A05-07 trong task board bằng đúng các số liệu đó;
chỉ chuyển `DONE` khi đã kiểm mobile và bàn phím bằng browser thật.
