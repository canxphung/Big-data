import React, { useState } from 'react';
import {
  AlertTriangle,
  CheckCircle,
  Clock,
  Droplets,
  Info,
  RefreshCw,
  ShieldAlert,
  SlidersHorizontal,
} from 'lucide-react';
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ReferenceArea,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { LOGO_SKETCHES } from './BrandSketches';

// Dữ liệu minh họa CỤC BỘ chỉ dùng cho trang /styleguide ở chế độ DEV; không export ra trang thật.
const THEME_TOKENS = [
  { group: 'Màu chính & nền', name: 'brand-700', hex: '#0f766e', role: 'Nút chính, mục đang chọn', check: 'Chữ trắng 5,47:1', darkText: true },
  { group: 'Màu chính & nền', name: 'brand-800', hex: '#115e59', role: 'Trạng thái hover chính', check: 'Chữ trắng 7,58:1', darkText: true },
  { group: 'Màu chính & nền', name: 'accent-700', hex: '#0369a1', role: 'Link, điểm nhấn nước', check: 'Trên trắng 5,93:1', darkText: true },
  { group: 'Màu chính & nền', name: 'danger-700', hex: '#b91c1c', role: 'Nút xóa, hành động nguy hiểm', check: 'Chữ trắng 6,47:1', darkText: true },
  { group: 'Trung tính & chữ', name: 'ink', hex: '#0f172a', role: 'Tiêu đề, số đo chính', check: 'Trên #f8fafc: 17,06:1', darkText: true },
  { group: 'Trung tính & chữ', name: 'ink-muted', hex: '#475569', role: 'Mô tả, nhãn phụ', check: 'Trên #f8fafc: 7,24:1', darkText: true },
  { group: 'Trung tính & chữ', name: 'ink-subtle', hex: '#64748b', role: 'Chú thích nhỏ, trục biểu đồ', check: 'Trên #f8fafc: 4,55:1', darkText: true },
  { group: 'Trung tính & chữ', name: 'canvas', hex: '#f8fafc', role: 'Nền toàn trang', check: 'Nền chính', darkText: false },
  { group: 'Trung tính & chữ', name: 'surface', hex: '#ffffff', role: 'Thẻ, bảng, thanh topbar', check: 'Nền thẻ', darkText: false },
  { group: 'Trung tính & chữ', name: 'surface-muted', hex: '#f1f5f9', role: 'Nền phụ, tiêu đề bảng', check: 'Tách lớp nhẹ', darkText: false },
  { group: 'Viền', name: 'border', hex: '#e2e8f0', role: 'Viền thẻ trang trí, đường chia', check: 'Khung mảnh', darkText: false },
  { group: 'Viền', name: 'border-control', hex: '#64748b', role: 'Viền ô nhập, select, textarea', check: 'Tương phản ≥ 3:1', darkText: true },
];

const STATUS_TOKENS = [
  { key: 'ok', label: 'Bình thường', fg: '#15803d', bg: '#f0fdf4', border: '#bbf7d0', ratio: '4,79:1', icon: CheckCircle },
  { key: 'warning', label: 'Cảnh báo', fg: '#c2410c', bg: '#fff7ed', border: '#fed7aa', ratio: '4,88:1', icon: AlertTriangle },
  { key: 'critical', label: 'Nguy hiểm', fg: '#991b1b', bg: '#fef2f2', border: '#fecaca', ratio: '7,60:1', icon: ShieldAlert },
  { key: 'stale', label: 'Dữ liệu cũ', fg: '#475569', bg: '#f1f5f9', border: '#cbd5e1', ratio: '6,92:1', icon: Clock },
];

const CHART_SERIES_TOKENS = [
  { label: 'Zone 1', hex: '#3730a3', role: 'Chàm (nét 2 px)', width: 2 },
  { label: 'Zone 2', hex: '#7c3aed', role: 'Tím (nét 2 px)', width: 2 },
  { label: 'Zone 3', hex: '#9d174d', role: 'Hồng đậm (nét 2 px)', width: 2 },
  { label: 'Zone 4', hex: '#0891b2', role: 'Cyan (nét 2 px)', width: 2 },
  { label: 'Zone ≥ 5', hex: '#94a3b8', role: 'Xám mảnh 1,5 px (không sinh thêm màu)', width: 1.5 },
];

const SAMPLE_SENSOR_CARDS = [
  { id: 'temp', label: 'Nhiệt độ không khí', value: '24,8', unit: '°C', age: '6 giây trước', status: 'ok', scope: null },
  { id: 'hum', label: 'Độ ẩm không khí', value: '83,6', unit: '%', age: '6 giây trước', status: 'warning', scope: null },
  { id: 'soil', label: 'Độ ẩm đất', value: '18,2', unit: '%', age: '11 giây trước', status: 'critical', scope: null },
  { id: 'tank', label: 'Mực nước bồn chứa', value: '92', unit: '%', age: '9 phút trước', status: 'stale', scope: 'Nhà kính' },
];

const SAMPLE_ALERTS = [
  { id: 'a1', time: '00:54 08/12', place: 'gh01 / z1', sensor: 'Độ ẩm không khí', rule: 'Vượt ngưỡng', status: 'warning', value: '83,6 / 80 %' },
  { id: 'a2', time: '00:52 08/12', place: 'gh01 / z3', sensor: 'Độ ẩm đất', rule: 'Vượt ngưỡng', status: 'critical', value: '18,2 / 20 %' },
  { id: 'a3', time: '00:41 08/12', place: 'gh02 / z2', sensor: 'Nhiệt độ đất', rule: 'Cảm biến đứng giá trị', status: 'warning', value: '25,4 °C' },
];

const SAMPLE_STACKED_SERIES = [
  { time: '00:00', temp: 22.1, soil: 46.2 },
  { time: '00:10', temp: 22.4, soil: 45.8 },
  { time: '00:20', temp: 23.0, soil: 44.5 },
  { time: '00:30', temp: 24.2, soil: 42.1 },
  { time: '00:40', temp: 24.8, soil: 39.4 },
  { time: '00:50', temp: 24.5, soil: 48.0 },
];

const SAMPLE_ZONE_SERIES = [
  { time: '22:00', z1: 21.8, z2: 22.4, z3: 23.1, z4: 21.2, z5: 22.9 },
  { time: '22:30', z1: 21.6, z2: 22.2, z3: 23.4, z4: 21.0, z5: 22.7 },
  { time: '23:00', z1: 21.9, z2: 22.6, z3: 23.2, z4: 21.4, z5: 22.8 },
  { time: '23:30', z1: 22.2, z2: 22.9, z3: 23.6, z4: 21.7, z5: 23.1 },
  { time: '00:00', z1: 22.0, z2: 22.7, z3: 23.3, z4: 21.5, z5: 22.9 },
];

const DECISION_SUMMARY = [
  { code: 'D1', topic: 'Hướng thị giác', defaultOpt: 'A. "Lá và nước" (teal #0f766e, sky #0369a1, slate)' },
  { code: 'D2', topic: 'Tên sản phẩm', defaultOpt: 'Giữ SmartWater' },
  { code: 'D3', topic: 'Logo', defaultOpt: 'Chọn 1 trong 3 phác thảo SVG bên dưới' },
  { code: 'D4', topic: 'Font chữ', defaultOpt: 'Be Vietnam Pro tự host (@fontsource/be-vietnam-pro) + tabular-nums' },
  { code: 'D5', topic: 'Đăng nhập', defaultOpt: 'Gộp về 1 trang /login' },
  { code: 'D6', topic: 'Cấu trúc trang', defaultOpt: '/ Tổng quan + /zones/:gh/:zone' },
  { code: 'D7', topic: 'Chế độ tối', defaultOpt: 'Chưa làm; đặt token sẵn theo vai trò' },
  { code: 'D8', topic: 'Tài khoản test', defaultOpt: 'Cấp user / manager / admin qua env + xử lý 6 user ngày 08/12' },
];

function StatusBadgeSample({ statusKey }) {
  const meta = STATUS_TOKENS.find((s) => s.key === statusKey) || STATUS_TOKENS[3];
  const Icon = meta.icon;
  return (
    <span
      className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 py-0.5 text-xs font-medium"
      style={{ color: meta.fg, backgroundColor: meta.bg, borderColor: meta.border }}
    >
      <Icon size={13} aria-hidden="true" />
      <span>{meta.label}</span>
    </span>
  );
}

const fmtVi = (val, unit = '') => `${Number(val).toLocaleString('vi-VN', { maximumFractionDigits: 1 })}${unit ? ` ${unit}` : ''}`;

const Styleguide = () => {
  const [selectedRange, setSelectedRange] = useState('6h');
  const [selectedTab, setSelectedTab] = useState('active');
  const [zoneInput, setZoneInput] = useState('gh01 / z1');
  const [thresholdInput, setThresholdInput] = useState('85');
  const [noteInput, setNoteInput] = useState('');

  return (
    <div
      className="min-h-screen antialiased"
      style={{
        backgroundColor: '#f8fafc',
        color: '#0f172a',
        fontFamily: 'system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
      }}
    >
      <header className="border-b bg-white" style={{ borderColor: '#e2e8f0' }}>
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3 px-4 py-4 sm:px-6">
          <div className="flex items-center gap-3">
            {LOGO_SKETCHES[0].renderMark({ size: 28, variant: 'color' })}
            <div>
              <p className="text-base font-bold tracking-tight" style={{ color: '#0f172a' }}>
                SmartWater · Styleguide G1
              </p>
              <p className="text-xs" style={{ color: '#475569' }}>
                Bảng phác thảo hệ thống thiết kế &amp; 3 phương án logo (chỉ DEV)
              </p>
            </div>
          </div>
          <span
            className="inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium"
            style={{ backgroundColor: '#fff7ed', color: '#c2410c', borderColor: '#fed7aa' }}
          >
            <Info size={14} aria-hidden="true" />
            <span>DEV ONLY · Dữ liệu mẫu minh họa</span>
          </span>
        </div>
      </header>

      <main className="mx-auto max-w-6xl space-y-10 px-4 py-6 sm:px-6 sm:py-8">
        <section
          role="note"
          className="rounded-xl border bg-white p-4 sm:p-5"
          style={{ borderColor: '#e2e8f0' }}
        >
          <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
            <div>
              <h1 className="text-2xl font-bold sm:text-3xl" style={{ color: '#0f172a' }}>
                Phác thảo hệ thống thiết kế &amp; Cổng duyệt G1
              </h1>
              <p className="mt-1 text-sm" style={{ color: '#475569' }}>
                Trang này chỉ tồn tại khi <code className="rounded bg-slate-100 px-1.5 py-0.5 text-xs">import.meta.env.DEV</code> bật;
                toàn bộ thẻ, bảng và biểu đồ bên dưới là dữ liệu mẫu DEV để duyệt D1–D8, không xuất hiện trong bản build production.
              </p>
            </div>
            <div className="flex shrink-0 flex-wrap gap-2">
              <a
                href="#logos"
                className="rounded-lg border px-3 py-1.5 text-xs font-medium hover:bg-slate-50"
                style={{ borderColor: '#64748b', color: '#0f172a' }}
              >
                3 Logo SVG
              </a>
              <a
                href="#tokens"
                className="rounded-lg border px-3 py-1.5 text-xs font-medium hover:bg-slate-50"
                style={{ borderColor: '#64748b', color: '#0f172a' }}
              >
                Bảng Token
              </a>
              <a
                href="#components"
                className="rounded-lg border px-3 py-1.5 text-xs font-medium hover:bg-slate-50"
                style={{ borderColor: '#64748b', color: '#0f172a' }}
              >
                Thành phần &amp; Biểu đồ
              </a>
            </div>
          </div>

          <div className="mt-4 overflow-x-auto rounded-lg border" style={{ borderColor: '#e2e8f0' }}>
            <table className="min-w-full text-left text-xs">
              <thead style={{ backgroundColor: '#f1f5f9', color: '#475569' }}>
                <tr>
                  <th className="px-3 py-2 font-semibold">Mục</th>
                  <th className="px-3 py-2 font-semibold">Câu hỏi chốt G1</th>
                  <th className="px-3 py-2 font-semibold">Đề xuất mặc định</th>
                </tr>
              </thead>
              <tbody className="divide-y" style={{ borderColor: '#e2e8f0' }}>
                {DECISION_SUMMARY.map((item) => (
                  <tr key={item.code}>
                    <td className="whitespace-nowrap px-3 py-1.5 font-semibold" style={{ color: '#0f766e' }}>{item.code}</td>
                    <td className="whitespace-nowrap px-3 py-1.5 font-medium">{item.topic}</td>
                    <td className="px-3 py-1.5" style={{ color: '#475569' }}>{item.defaultOpt}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        {/* 1. 3 LOGO SKETCHES */}
        <section id="logos" className="space-y-4">
          <div>
            <h2 className="text-xl font-bold" style={{ color: '#0f172a' }}>
              1. Ba phác thảo Logo SVG (Quyết định D3)
            </h2>
            <p className="mt-1 text-sm" style={{ color: '#475569' }}>
              SVG tự vẽ (<code className="text-xs">viewBox=&quot;0 0 32 32&quot;</code>), không dùng thư viện ngoài; kiểm đủ cỡ 24 / 32 / 48 px, bản màu, bản một màu <code className="text-xs">currentColor</code>, trên nền sáng và nền tối.
            </p>
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            {LOGO_SKETCHES.map((sketch) => (
              <article
                key={sketch.id}
                className="flex flex-col justify-between rounded-xl border bg-white p-5"
                style={{ borderColor: '#e2e8f0' }}
              >
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <span
                      className="rounded-md px-2 py-0.5 text-xs font-semibold"
                      style={{ backgroundColor: '#f1f5f9', color: '#0f766e' }}
                    >
                      {sketch.code}
                    </span>
                    <span className="text-xs" style={{ color: '#64748b' }}>SVG nguồn trong repo</span>
                  </div>
                  <h3 className="mt-2 text-lg font-semibold">{sketch.name}</h3>
                  <p className="mt-1 text-xs leading-relaxed" style={{ color: '#475569' }}>
                    {sketch.rationale}
                  </p>

                  {/* Square marks 24 / 32 / 48 color + mono */}
                  <div className="mt-4 rounded-lg border p-3" style={{ borderColor: '#e2e8f0', backgroundColor: '#f8fafc' }}>
                    <p className="mb-2 text-xs font-medium" style={{ color: '#475569' }}>
                      Mark vuông 24 · 32 · 48 px (Màu &amp; currentColor)
                    </p>
                    <div className="flex flex-wrap items-end justify-between gap-3">
                      <div className="flex items-end gap-3">
                        {[24, 32, 48].map((sz) => (
                          <div key={`c-${sz}`} className="flex flex-col items-center gap-1">
                            <div className="flex h-12 w-12 items-center justify-center rounded-lg border bg-white" style={{ borderColor: '#e2e8f0' }}>
                              {sketch.renderMark({ size: sz, variant: 'color' })}
                            </div>
                            <span className="text-[11px]" style={{ color: '#64748b', fontVariantNumeric: 'tabular-nums' }}>{sz}px</span>
                          </div>
                        ))}
                      </div>
                      <div className="flex items-end gap-3" style={{ color: '#0f172a' }}>
                        {[24, 32].map((sz) => (
                          <div key={`m-${sz}`} className="flex flex-col items-center gap-1">
                            <div className="flex h-12 w-12 items-center justify-center rounded-lg border bg-white" style={{ borderColor: '#e2e8f0' }}>
                              {sketch.renderMark({ size: sz, variant: 'mono' })}
                            </div>
                            <span className="text-[11px]" style={{ color: '#64748b', fontVariantNumeric: 'tabular-nums' }}>{sz}px mono</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>

                  {/* Horizontal lockups light vs dark */}
                  <div className="mt-3 space-y-2">
                    <div
                      className="flex items-center justify-between rounded-lg border bg-white px-3.5 py-2.5"
                      style={{ borderColor: '#e2e8f0' }}
                    >
                      <div className="flex items-center gap-2.5">
                        {sketch.renderMark({ size: 28, variant: 'color' })}
                        <span className="text-base font-bold tracking-tight" style={{ color: '#0f172a' }}>SmartWater</span>
                      </div>
                      <span className="text-[11px]" style={{ color: '#64748b' }}>Nền sáng · Bản màu</span>
                    </div>

                    <div
                      className="flex items-center justify-between rounded-lg px-3.5 py-2.5"
                      style={{ backgroundColor: '#0f172a', color: '#f8fafc' }}
                    >
                      <div className="flex items-center gap-2.5">
                        {sketch.renderMark({ size: 28, variant: 'mono' })}
                        <span className="text-base font-bold tracking-tight">SmartWater</span>
                      </div>
                      <span className="text-[11px] text-slate-300">Nền tối · currentColor</span>
                    </div>

                    <div
                      className="flex items-center justify-between rounded-lg border px-3.5 py-2.5"
                      style={{ backgroundColor: '#0f766e', borderColor: '#115e59', color: '#ffffff' }}
                    >
                      <div className="flex items-center gap-2.5">
                        {sketch.renderMark({ size: 28, variant: 'mono' })}
                        <span className="text-base font-bold tracking-tight">SmartWater</span>
                      </div>
                      <span className="text-[11px] text-teal-100">Nền Teal · currentColor</span>
                    </div>
                  </div>
                </div>
              </article>
            ))}
          </div>
        </section>

        {/* 2. COLOR & CONTRAST TOKENS */}
        <section id="tokens" className="space-y-4">
          <div>
            <h2 className="text-xl font-bold" style={{ color: '#0f172a' }}>
              2. Bảng token màu (Hướng A: &quot;Lá và nước&quot;)
            </h2>
            <p className="mt-1 text-sm" style={{ color: '#475569' }}>
              Mọi cặp chữ và viền ô nhập đều đạt chuẩn tương phản WCAG AA; màu trạng thái tách khỏi màu series biểu đồ.
            </p>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {THEME_TOKENS.map((t) => (
              <div
                key={t.name}
                className="overflow-hidden rounded-xl border bg-white"
                style={{ borderColor: '#e2e8f0' }}
              >
                <div
                  className="flex h-16 items-end justify-between px-3 py-2"
                  style={{
                    backgroundColor: t.hex,
                    color: t.darkText ? '#ffffff' : '#0f172a',
                    borderBottom: t.darkText ? 'none' : '1px solid #e2e8f0',
                  }}
                >
                  <span className="text-xs font-semibold">{t.name}</span>
                  <span className="font-mono text-xs">{t.hex}</span>
                </div>
                <div className="p-3">
                  <p className="text-xs font-medium" style={{ color: '#0f172a' }}>{t.role}</p>
                  <p className="mt-0.5 text-[11px]" style={{ color: '#64748b' }}>{t.check}</p>
                </div>
              </div>
            ))}
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="rounded-xl border bg-white p-4 sm:p-5" style={{ borderColor: '#e2e8f0' }}>
              <h3 className="text-base font-semibold">Màu trạng thái (luôn kèm icon + nhãn)</h3>
              <p className="mt-1 text-xs" style={{ color: '#64748b' }}>
                Ba mức ok / warning / critical cách nhau ΔE ≥ 7 ở cả 3 dạng mù màu; cặp ok–warning ở deutan là 7,0 nên bắt buộc có icon + chữ.
              </p>
              <div className="mt-4 grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                {STATUS_TOKENS.map((st) => {
                  const Icon = st.icon;
                  return (
                    <div
                      key={st.key}
                      className="flex items-center justify-between rounded-lg border px-3 py-2.5"
                      style={{ backgroundColor: st.bg, borderColor: st.border, color: st.fg }}
                    >
                      <span className="inline-flex items-center gap-2 text-sm font-semibold">
                        <Icon size={16} aria-hidden="true" />
                        <span>{st.label}</span>
                      </span>
                      <span className="text-[11px] font-mono">{st.fg} · {st.ratio}</span>
                    </div>
                  );
                })}
              </div>
            </div>

            <div className="rounded-xl border bg-white p-4 sm:p-5" style={{ borderColor: '#e2e8f0' }}>
              <h3 className="text-base font-semibold">Bảng màu series biểu đồ so sánh</h3>
              <p className="mt-1 text-xs" style={{ color: '#64748b' }}>
                Thứ tự cố định theo zone (ΔE ≥ 14 ở cả 4 chế độ thị lực, tương phản nền trắng ≥ 3,68:1). Vùng bình thường dùng nền #f0fdf4.
              </p>
              <div className="mt-4 space-y-2">
                {CHART_SERIES_TOKENS.map((series) => (
                  <div key={series.label} className="flex items-center justify-between gap-3 rounded-lg border px-3 py-2" style={{ borderColor: '#e2e8f0' }}>
                    <div className="flex items-center gap-2.5">
                      <span
                        className="inline-block w-8 rounded-full"
                        style={{ backgroundColor: series.hex, height: `${series.width * 2}px` }}
                        aria-hidden="true"
                      />
                      <span className="whitespace-nowrap text-sm font-medium">{series.label}</span>
                    </div>
                    <span className="text-xs" style={{ color: '#475569' }}>
                      <code className="mr-1.5 font-mono text-xs">{series.hex}</code>
                      · {series.role}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </section>

        {/* 3. TYPOGRAPHY & TABULAR-NUMS */}
        <section className="rounded-xl border bg-white p-4 sm:p-6" style={{ borderColor: '#e2e8f0' }}>
          <h2 className="text-xl font-bold">3. Thang chữ &amp; số đo tabular-nums (Quyết định D4)</h2>
          <p className="mt-1 text-sm" style={{ color: '#475569' }}>
            Font <strong>Be Vietnam Pro</strong> tự host (woff2 vietnamese + latin, ≤ 120 kB) với <code className="text-xs">tabular-nums</code> cho số đo. Cỡ chuẩn: 12 / 14 / 16 / 20 / 24 / 30 px.
          </p>
          <div className="mt-4 grid grid-cols-1 gap-6 lg:grid-cols-2">
            <div className="space-y-3">
              {[
                { size: '30px', weight: 700, sample: 'Tổng quan tưới tiêu 30 px / Bold' },
                { size: '24px', weight: 700, sample: 'Giám sát 12 zone 24 px / Bold' },
                { size: '20px', weight: 600, sample: 'Cảnh báo đang mở 20 px / Semibold' },
                { size: '16px', weight: 500, sample: 'Nhiệt độ không khí tại gh01 / z1 — 16 px / Medium' },
                { size: '14px', weight: 400, sample: 'Nội dung bảng, mô tả và nhãn form chuẩn — 14 px / Regular' },
                { size: '12px', weight: 400, sample: 'Chú thích nguồn dữ liệu, trục thời gian, tuổi dữ liệu — 12 px' },
              ].map((row) => (
                <div key={row.size} className="flex items-baseline justify-between gap-4 border-b pb-2" style={{ borderColor: '#f1f5f9' }}>
                  <span style={{ fontSize: row.size, fontWeight: row.weight }}>{row.sample}</span>
                  <span className="shrink-0 font-mono text-xs" style={{ color: '#64748b' }}>{row.size}</span>
                </div>
              ))}
            </div>

            <div className="rounded-lg border p-4" style={{ borderColor: '#e2e8f0', backgroundColor: '#f8fafc' }}>
              <p className="text-xs font-semibold" style={{ color: '#475569' }}>
                Số đo thẳng cột (font-variant-numeric: tabular-nums)
              </p>
              <div className="mt-3 space-y-2 text-xs sm:text-sm" style={{ fontVariantNumeric: 'tabular-nums' }}>
                {[
                  ['gh01 / z1', '21,6 °C', '86,5 %', '45,7 %'],
                  ['gh01 / z2', '28,0 °C', '80,0 %', '18,2 %'],
                  ['gh02 / z1', '19,4 °C', '74,3 %', '51,0 %'],
                  ['gh03 / z4', '23,8 °C', '88,9 %', '60,4 %'],
                ].map(([zone, t, h, s]) => (
                  <div key={zone} className="grid grid-cols-[1.35fr_1fr_1fr_1fr] gap-2 rounded border bg-white px-2.5 py-2 text-right sm:px-3" style={{ borderColor: '#e2e8f0' }}>
                    <span className="whitespace-nowrap text-left font-medium">{zone}</span>
                    <span className="whitespace-nowrap">{t}</span>
                    <span className="whitespace-nowrap">{h}</span>
                    <span className="whitespace-nowrap">{s}</span>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </section>

        {/* 4. CONTROLS, SENSOR CARDS, TABLE */}
        <section id="components" className="space-y-6">
          <h2 className="text-xl font-bold">4. Thành phần giao diện (Nút, Ô nhập, Thẻ cảm biến gọn, Bảng)</h2>

          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            {/* Buttons + SegmentedControl + Tabs */}
            <div className="space-y-5 rounded-xl border bg-white p-4 sm:p-5" style={{ borderColor: '#e2e8f0' }}>
              <div>
                <h3 className="text-base font-semibold">Nút bấm (Button)</h3>
                <div className="mt-3 flex flex-wrap items-center gap-2.5">
                  <button
                    type="button"
                    className="inline-flex items-center gap-2 rounded-lg px-4 py-2 text-sm font-medium text-white shadow-sm transition-colors hover:opacity-95"
                    style={{ backgroundColor: '#0f766e' }}
                  >
                    <Droplets size={16} aria-hidden="true" />
                    <span>Bật bơm tưới</span>
                  </button>
                  <button
                    type="button"
                    className="inline-flex items-center gap-2 rounded-lg border bg-white px-4 py-2 text-sm font-medium transition-colors hover:bg-slate-50"
                    style={{ borderColor: '#64748b', color: '#0f172a' }}
                  >
                    <RefreshCw size={16} aria-hidden="true" />
                    <span>Làm mới</span>
                  </button>
                  <button
                    type="button"
                    className="inline-flex items-center gap-2 rounded-lg px-3.5 py-2 text-sm font-medium transition-colors hover:bg-slate-100"
                    style={{ color: '#475569' }}
                  >
                    <SlidersHorizontal size={16} aria-hidden="true" />
                    <span>Cấu hình</span>
                  </button>
                  <button
                    type="button"
                    className="inline-flex items-center gap-2 rounded-lg px-4 py-2 text-sm font-medium text-white transition-colors hover:opacity-95"
                    style={{ backgroundColor: '#b91c1c' }}
                  >
                    <span>Xóa lịch</span>
                  </button>
                  <button
                    type="button"
                    disabled
                    className="rounded-lg px-4 py-2 text-sm font-medium text-white opacity-50"
                    style={{ backgroundColor: '#0f766e' }}
                  >
                    Đang tắt
                  </button>
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-4 border-t pt-4" style={{ borderColor: '#e2e8f0' }}>
                <div>
                  <p className="mb-1.5 text-xs font-medium" style={{ color: '#475569' }}>SegmentedControl (khoảng thời gian)</p>
                  <div className="inline-flex rounded-lg border p-1" style={{ borderColor: '#e2e8f0', backgroundColor: '#f1f5f9' }}>
                    {[['1h', '1 giờ'], ['6h', '6 giờ'], ['24h', '24 giờ'], ['7d', '7 ngày']].map(([id, text]) => (
                      <button
                        key={id}
                        type="button"
                        aria-pressed={selectedRange === id}
                        onClick={() => setSelectedRange(id)}
                        className="rounded-md px-3 py-1 text-xs font-medium transition-colors"
                        style={
                          selectedRange === id
                            ? { backgroundColor: '#0f766e', color: '#ffffff' }
                            : { color: '#475569' }
                        }
                      >
                        {text}
                      </button>
                    ))}
                  </div>
                </div>

                <div>
                  <p className="mb-1.5 text-xs font-medium" style={{ color: '#475569' }}>Tabs (bộ lọc cảnh báo)</p>
                  <div role="tablist" aria-label="Bộ lọc mẫu" className="inline-flex border-b" style={{ borderColor: '#e2e8f0' }}>
                    {[['active', 'Đang mở (2)'], ['recent', '24 giờ qua']].map(([id, text]) => (
                      <button
                        key={id}
                        type="button"
                        role="tab"
                        aria-selected={selectedTab === id}
                        onClick={() => setSelectedTab(id)}
                        className="border-b-2 px-3 py-1.5 text-xs font-semibold transition-colors"
                        style={
                          selectedTab === id
                            ? { borderColor: '#0f766e', color: '#0f766e' }
                            : { borderColor: 'transparent', color: '#64748b' }
                        }
                      >
                        {text}
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            </div>

            {/* Form Inputs */}
            <div className="space-y-4 rounded-xl border bg-white p-4 sm:p-5" style={{ borderColor: '#e2e8f0' }}>
              <h3 className="text-base font-semibold">Ô nhập &amp; trạng thái lỗi (viền #64748b đạt ≥ 3:1)</h3>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label htmlFor="sg-zone" className="mb-1 block text-xs font-medium" style={{ color: '#0f172a' }}>
                    Khu vực tưới
                  </label>
                  <select
                    id="sg-zone"
                    value={zoneInput}
                    onChange={(e) => setZoneInput(e.target.value)}
                    className="w-full rounded-lg border bg-white px-3 py-2 text-sm"
                    style={{ borderColor: '#64748b', color: '#0f172a' }}
                  >
                    <option value="gh01 / z1">gh01 / z1</option>
                    <option value="gh01 / z2">gh01 / z2</option>
                  </select>
                </div>

                <div>
                  <label htmlFor="sg-threshold" className="mb-1 block text-xs font-medium" style={{ color: '#0f172a' }}>
                    Ngưỡng cảnh báo (%) — minh họa lỗi
                  </label>
                  <input
                    id="sg-threshold"
                    type="number"
                    value={thresholdInput}
                    onChange={(e) => setThresholdInput(e.target.value)}
                    aria-invalid="true"
                    className="w-full rounded-lg border bg-white px-3 py-2 text-sm"
                    style={{ borderColor: '#991b1b', color: '#0f172a' }}
                  />
                  <p className="mt-1 flex items-center gap-1 text-xs" style={{ color: '#991b1b' }}>
                    <ShieldAlert size={13} aria-hidden="true" />
                    <span>Giá trị phải nằm trong khoảng 40–80 %.</span>
                  </p>
                </div>
              </div>

              <div>
                <label htmlFor="sg-note" className="mb-1 block text-xs font-medium" style={{ color: '#0f172a' }}>
                  Ghi chú vận hành
                </label>
                <textarea
                  id="sg-note"
                  rows={2}
                  value={noteInput}
                  onChange={(e) => setNoteInput(e.target.value)}
                  placeholder="Nhập ghi chú..."
                  className="w-full rounded-lg border bg-white px-3 py-2 text-sm"
                  style={{ borderColor: '#64748b', color: '#0f172a' }}
                />
              </div>
            </div>
          </div>

          {/* Sensor cards (compact design without colored outer borders) */}
          <div>
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-base font-semibold">Thẻ cảm biến gọn (mẫu DEV — không viền màu cả thẻ)</h3>
              <span className="text-xs" style={{ color: '#64748b' }}>Trạng thái nằm ở StatusBadge, số đo dùng tabular-nums</span>
            </div>
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
              {SAMPLE_SENSOR_CARDS.map((card) => (
                <div
                  key={card.id}
                  className="flex flex-col justify-between rounded-xl border bg-white p-4"
                  style={{ borderColor: '#e2e8f0' }}
                >
                  <div className="flex items-start justify-between gap-2">
                    <span className="text-sm font-medium" style={{ color: '#475569' }}>{card.label}</span>
                    {card.scope && (
                      <span
                        className="rounded px-1.5 py-0.5 text-[11px] font-medium"
                        style={{ backgroundColor: '#f1f5f9', color: '#0369a1' }}
                      >
                        {card.scope}
                      </span>
                    )}
                  </div>
                  <div className="my-3 flex items-baseline gap-1.5" style={{ fontVariantNumeric: 'tabular-nums' }}>
                    <span className="text-3xl font-bold tracking-tight" style={{ color: '#0f172a' }}>{card.value}</span>
                    <span className="text-sm font-medium" style={{ color: '#64748b' }}>{card.unit}</span>
                  </div>
                  <div className="flex items-center justify-between gap-2">
                    <StatusBadgeSample statusKey={card.status} />
                    <span className="text-xs" style={{ color: '#64748b' }}>{card.age}</span>
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* Sample DataTable */}
          <div className="rounded-xl border bg-white" style={{ borderColor: '#e2e8f0' }}>
            <div className="flex flex-wrap items-center justify-between gap-2 border-b px-4 py-3" style={{ borderColor: '#e2e8f0' }}>
              <h3 className="text-base font-semibold">Bảng cảnh báo mẫu (DataTable — cuộn ngang riêng trên mobile)</h3>
              <span className="text-xs" style={{ color: '#64748b' }}>Dữ liệu mẫu DEV · Định dạng số vi-VN</span>
            </div>
            <div className="overflow-x-auto">
              <table className="min-w-full text-left text-sm">
                <thead className="text-xs" style={{ backgroundColor: '#f1f5f9', color: '#475569' }}>
                  <tr>
                    <th className="whitespace-nowrap px-4 py-2.5 font-semibold">Bắt đầu</th>
                    <th className="whitespace-nowrap px-3 py-2.5 font-semibold">Vị trí</th>
                    <th className="whitespace-nowrap px-3 py-2.5 font-semibold">Cảm biến</th>
                    <th className="whitespace-nowrap px-3 py-2.5 font-semibold">Luật</th>
                    <th className="whitespace-nowrap px-3 py-2.5 font-semibold">Mức</th>
                    <th className="whitespace-nowrap px-4 py-2.5 text-right font-semibold">Giá trị / ngưỡng</th>
                  </tr>
                </thead>
                <tbody className="divide-y" style={{ borderColor: '#e2e8f0' }}>
                  {SAMPLE_ALERTS.map((row) => (
                    <tr key={row.id} className="hover:bg-slate-50">
                      <td className="whitespace-nowrap px-4 py-2.5 text-xs" style={{ color: '#475569', fontVariantNumeric: 'tabular-nums' }}>{row.time}</td>
                      <td className="whitespace-nowrap px-3 py-2.5 font-medium" style={{ color: '#0369a1' }}>{row.place}</td>
                      <td className="whitespace-nowrap px-3 py-2.5">{row.sensor}</td>
                      <td className="whitespace-nowrap px-3 py-2.5">{row.rule}</td>
                      <td className="whitespace-nowrap px-3 py-2.5"><StatusBadgeSample statusKey={row.status} /></td>
                      <td className="whitespace-nowrap px-4 py-2.5 text-right" style={{ fontVariantNumeric: 'tabular-nums' }}>{row.value}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </section>

        {/* 5. CHARTS: SINGLE Y-AXIS STACKED + 5-ZONE PALETTE */}
        <section className="space-y-4">
          <div>
            <h2 className="text-xl font-bold">5. Biểu đồ mẫu (Quy tắc 6: một trục Y mỗi biểu đồ)</h2>
            <p className="mt-1 text-sm" style={{ color: '#475569' }}>
              Dữ liệu mẫu DEV. Thay biểu đồ 3 trục Y bằng các biểu đồ xếp chồng cùng trục thời gian; biểu đồ so sánh giữ màu cố định theo zone và xám mảnh từ zone 5.
            </p>
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            {/* Stacked single-Y charts */}
            <div className="space-y-4 rounded-xl border bg-white p-4 sm:p-5" style={{ borderColor: '#e2e8f0' }}>
              <div className="flex items-center justify-between">
                <h3 className="text-base font-semibold">Xếp chồng cùng trục thời gian (mỗi chart 1 trục Y)</h3>
                <span className="text-xs" style={{ color: '#64748b' }}>Mẫu DEV</span>
              </div>

              <div>
                <p className="mb-1 text-xs font-medium" style={{ color: '#475569' }}>Nhiệt độ không khí (°C · vùng bình thường #f0fdf4)</p>
                <div className="h-44 w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <LineChart data={SAMPLE_STACKED_SERIES} margin={{ top: 8, right: 12, left: -12, bottom: 0 }}>
                      <CartesianGrid stroke="#e2e8f0" strokeDasharray="3 3" />
                      <ReferenceArea y1={18} y2={30} fill="#f0fdf4" fillOpacity={0.9} />
                      <XAxis dataKey="time" tick={{ fill: '#64748b', fontSize: 11 }} />
                      <YAxis domain={[16, 32]} tick={{ fill: '#64748b', fontSize: 11 }} tickFormatter={(v) => fmtVi(v)} />
                      <Tooltip
                        cursor={{ stroke: '#64748b', strokeDasharray: '3 3' }}
                        formatter={(value) => [fmtVi(value, '°C'), 'Nhiệt độ']}
                      />
                      <Line type="monotone" dataKey="temp" stroke="#3730a3" strokeWidth={2} dot={{ r: 4 }} activeDot={{ r: 6 }} />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              </div>

              <div className="border-t pt-3" style={{ borderColor: '#f1f5f9' }}>
                <p className="mb-1 text-xs font-medium" style={{ color: '#475569' }}>Độ ẩm đất (%)</p>
                <div className="h-44 w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <LineChart data={SAMPLE_STACKED_SERIES} margin={{ top: 8, right: 12, left: -12, bottom: 0 }}>
                      <CartesianGrid stroke="#e2e8f0" strokeDasharray="3 3" />
                      <ReferenceArea y1={35} y2={70} fill="#f0fdf4" fillOpacity={0.9} />
                      <XAxis dataKey="time" tick={{ fill: '#64748b', fontSize: 11 }} />
                      <YAxis domain={[30, 60]} tick={{ fill: '#64748b', fontSize: 11 }} tickFormatter={(v) => fmtVi(v)} />
                      <Tooltip
                        cursor={{ stroke: '#64748b', strokeDasharray: '3 3' }}
                        formatter={(value) => [fmtVi(value, '%'), 'Độ ẩm đất']}
                      />
                      <Line type="monotone" dataKey="soil" stroke="#0891b2" strokeWidth={2} dot={{ r: 4 }} activeDot={{ r: 6 }} />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              </div>
            </div>

            {/* Zone comparison 5 series */}
            <div className="rounded-xl border bg-white p-4 sm:p-5" style={{ borderColor: '#e2e8f0' }}>
              <div className="flex items-center justify-between">
                <h3 className="text-base font-semibold">So sánh 5 zone (4 màu chuẩn + zone 5 xám mảnh)</h3>
                <span className="text-xs" style={{ color: '#64748b' }}>Mẫu DEV</span>
              </div>
              <p className="mt-1 text-xs" style={{ color: '#475569' }}>
                Chú thích đầy đủ khi ≥ 2 series; thứ tự cố định #3730a3, #7c3aed, #9d174d, #0891b2, và #94a3b8 cho zone thứ 5 trở đi.
              </p>
              <div className="mt-4 h-80 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={SAMPLE_ZONE_SERIES} margin={{ top: 10, right: 12, left: -12, bottom: 0 }}>
                    <CartesianGrid stroke="#e2e8f0" strokeDasharray="3 3" />
                    <XAxis dataKey="time" tick={{ fill: '#64748b', fontSize: 11 }} />
                    <YAxis domain={[20, 25]} tick={{ fill: '#64748b', fontSize: 11 }} tickFormatter={(v) => fmtVi(v)} />
                    <Tooltip
                      cursor={{ stroke: '#64748b', strokeDasharray: '3 3' }}
                      formatter={(value, name) => [fmtVi(value, '°C'), name]}
                    />
                    <Legend />
                    <Line type="monotone" dataKey="z1" name="Zone z1" stroke="#3730a3" strokeWidth={2} dot={false} />
                    <Line type="monotone" dataKey="z2" name="Zone z2" stroke="#7c3aed" strokeWidth={2} dot={false} />
                    <Line type="monotone" dataKey="z3" name="Zone z3" stroke="#9d174d" strokeWidth={2} dot={false} />
                    <Line type="monotone" dataKey="z4" name="Zone z4" stroke="#0891b2" strokeWidth={2} dot={false} />
                    <Line type="monotone" dataKey="z5" name="Zone z5 (≥5)" stroke="#94a3b8" strokeWidth={1.5} dot={false} />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            </div>
          </div>
        </section>
      </main>
    </div>
  );
};

export default Styleguide;
