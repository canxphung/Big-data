// src/pages/AI/AdvancedAnalytics.jsx
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Area,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ComposedChart,
  Line,
  ReferenceArea,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  Activity,
  AlertTriangle,
  BarChart3,
  Cpu,
  Droplet,
  Info,
  RefreshCw,
  ShieldAlert,
  TrendingUp,
} from "lucide-react";
import PageHeader from "../../components/PageHeader";
import Button from "../../components/ui/Button";
import { Card, StatCard } from "../../components/ui/Card";
import DataTable from "../../components/ui/DataTable";
import { Field, Input, Select } from "../../components/ui/Field";
import { EmptyState, ErrorState } from "../../components/ui/StateBlocks";
import Tabs from "../../components/ui/Tabs";
import {
  DEFAULT_GREENHOUSES,
  DEFAULT_GREENHOUSE_ID,
  DEFAULT_ZONE_ID,
  FALLBACK_SENSORS,
  buildSensorOptions,
} from "../../utils/aiChatService";
import aiAnalyticsService, { validateDateRange } from "../../utils/aiAnalyticsService";
import { CHART_SERIES, CHART_UI } from "../../utils/chartTheme";
import { formatRuleLabel } from "../Zones/zoneFormat";

function fmtVal(val, unit = "", digits = 2) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  const text = Number(val).toLocaleString("vi-VN", { maximumFractionDigits: digits });
  return unit ? `${text} ${unit}` : text;
}

function fmtSigned(val, unit = "", digits = 2) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  const num = Number(val);
  const prefix = num > 0 ? "+" : "";
  const text = num.toLocaleString("vi-VN", { maximumFractionDigits: digits });
  return `${prefix}${text}${unit ? ` ${unit}` : ""}`;
}

function fmtRatioPct(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  const num = Number(val);
  const pct = num <= 1 ? num * 100 : num;
  return `${pct.toLocaleString("vi-VN", { maximumFractionDigits: 1 })}%`;
}

function fmtHoursUntil(hours) {
  if (hours === null || hours === undefined || Number.isNaN(Number(hours))) {
    return "Chưa chạm ngưỡng";
  }
  const num = Number(hours);
  if (num <= 0) return "Đang chạm ngưỡng";
  return `${num.toLocaleString("vi-VN", { maximumFractionDigits: 1 })} giờ`;
}

function correlationStrengthLabel(r) {
  if (r === null || r === undefined || Number.isNaN(Number(r))) return "Chưa đủ dữ liệu";
  const abs = Math.abs(Number(r));
  const dir = Number(r) >= 0 ? "thuận" : "nghịch";
  if (abs >= 0.7) return `Tương quan ${dir} mạnh`;
  if (abs >= 0.4) return `Tương quan ${dir} trung bình`;
  if (abs >= 0.2) return `Tương quan ${dir} yếu`;
  return "Gần như không tương quan";
}

function buildForecastSeries(forecast) {
  if (!forecast) return [];
  const observed = Array.isArray(forecast.observed_points) ? forecast.observed_points : [];
  const predicted = Array.isArray(forecast.forecast_points) ? forecast.forecast_points : [];

  const rows = [];
  observed.forEach((pt, idx) => {
    const t = Date.parse(pt.timestamp);
    if (Number.isNaN(t)) return;
    const isLastObserved = idx === observed.length - 1;
    rows.push({
      t,
      timestamp: pt.timestamp,
      observed: pt.value,
      forecast: isLastObserved && predicted.length > 0 ? pt.value : null,
      band: null,
      lower: null,
      upper: null,
    });
  });

  predicted.forEach((pt) => {
    const t = Date.parse(pt.timestamp);
    if (Number.isNaN(t)) return;
    const hasBand = pt.lower !== null && pt.lower !== undefined && pt.upper !== null && pt.upper !== undefined;
    rows.push({
      t,
      timestamp: pt.timestamp,
      observed: null,
      forecast: pt.value,
      band: hasBand ? [pt.lower, pt.upper] : null,
      lower: pt.lower ?? null,
      upper: pt.upper ?? null,
    });
  });

  return rows.sort((a, b) => a.t - b.t);
}

const ForecastTab = ({ data, loading, error, onRetry }) => {
  const chartRows = useMemo(() => buildForecastSeries(data), [data]);
  const timeFmt = useMemo(
    () =>
      new Intl.DateTimeFormat("vi-VN", {
        timeZone: "Asia/Ho_Chi_Minh",
        hour: "2-digit",
        minute: "2-digit",
        day: "2-digit",
        month: "2-digit",
      }),
    []
  );
  const shortTimeFmt = useMemo(
    () =>
      new Intl.DateTimeFormat("vi-VN", {
        timeZone: "Asia/Ho_Chi_Minh",
        hour: "2-digit",
        minute: "2-digit",
      }),
    []
  );

  if (loading) {
    return (
      <Card className="py-12 text-center text-sm text-ink-muted">
        Đang chạy mô hình dự báo xu hướng...
      </Card>
    );
  }

  if (error) {
    return <ErrorState message={error} onRetry={onRetry} />;
  }

  if (!data || !data.has_data || chartRows.length === 0) {
    return (
      <EmptyState
        icon={TrendingUp}
        title="Chưa đủ dữ liệu để dự báo xu hướng"
        description={data?.explanation || "Cần có dữ liệu đo gần đây từ pipeline để tính xu hướng và khoảng tin cậy."}
      />
    );
  }

  const unit = data.unit || "";
  const thresholds = data.thresholds || {};

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard
          label={`Giá trị hiện tại${data.scope === "greenhouse" ? " (Cả nhà kính)" : ""}`}
          value={fmtVal(data.current_value, unit, 2)}
          icon={Activity}
        />
        <StatCard
          label="Tốc độ biến thiên"
          value={fmtSigned(data.trend_per_hour, unit ? `${unit}/giờ` : "/giờ", 2)}
          icon={TrendingUp}
        />
        <StatCard
          label="Dự kiến chạm Cảnh báo"
          value={fmtHoursUntil(data.hours_until_warning)}
          icon={AlertTriangle}
          toneClass={
            data.hours_until_warning !== null && data.hours_until_warning <= 3
              ? "text-status-warning-text text-lg"
              : "text-ink text-lg"
          }
        />
        <StatCard
          label="Dự kiến chạm Nguy hiểm"
          value={fmtHoursUntil(data.hours_until_critical)}
          icon={ShieldAlert}
          toneClass={
            data.hours_until_critical !== null && data.hours_until_critical <= 3
              ? "text-status-critical-text text-lg"
              : "text-ink text-lg"
          }
        />
      </div>

      <Card className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-base font-bold text-ink">
              Dự báo 3 giờ tới: {data.label}{data.scope === "greenhouse" ? " (Cả nhà kính)" : ""}
            </h3>
            <p className="text-xs text-ink-subtle">
              Đường liền: dữ liệu thực tế · Đường nét đứt: giá trị dự báo · Vùng tô mờ: khoảng tin cậy dự báo
            </p>
          </div>
          <span className="rounded-md border border-border bg-surface-subtle px-2.5 py-1 text-xs font-semibold text-ink">
            {(data.greenhouse_id || "").toUpperCase()} / {(data.zone_id || "").toUpperCase()}
          </span>
        </div>

        <div className="h-80 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={chartRows} margin={{ top: 10, right: 16, bottom: 8, left: 4 }}>
              <CartesianGrid strokeDasharray="3 3" stroke={CHART_UI.grid} />
              <XAxis
                dataKey="t"
                type="number"
                scale="time"
                domain={["dataMin", "dataMax"]}
                tickFormatter={(v) => shortTimeFmt.format(new Date(v))}
                tick={{ fontSize: 11, fill: CHART_UI.axisText }}
                minTickGap={36}
              />
              <YAxis
                tick={{ fontSize: 11, fill: CHART_UI.axisText }}
                width={52}
                domain={["auto", "auto"]}
                tickFormatter={(v) => fmtVal(v, "", 1)}
              />
              {thresholds.normal_min !== null && thresholds.normal_max !== null && (
                <ReferenceArea
                  y1={thresholds.normal_min}
                  y2={thresholds.normal_max}
                  fill={CHART_SERIES.normalBand}
                  fillOpacity={0.85}
                  ifOverflow="hidden"
                />
              )}
              {thresholds.normal_min !== null && (
                <ReferenceLine
                  y={thresholds.normal_min}
                  stroke={CHART_SERIES.soil}
                  strokeDasharray="3 3"
                  label={{ value: `Ngưỡng min (${thresholds.normal_min})`, position: "insideBottomLeft", fontSize: 10, fill: CHART_UI.axisText }}
                />
              )}
              {thresholds.critical_below !== null && (
                <ReferenceLine
                  y={thresholds.critical_below}
                  stroke={CHART_SERIES.temperature}
                  strokeDasharray="4 2"
                  label={{ value: `Nguy hiểm (${thresholds.critical_below})`, position: "insideTopLeft", fontSize: 10, fill: CHART_SERIES.temperature }}
                />
              )}
              {thresholds.critical_above !== null && (
                <ReferenceLine
                  y={thresholds.critical_above}
                  stroke={CHART_SERIES.temperature}
                  strokeDasharray="4 2"
                  label={{ value: `Nguy hiểm (${thresholds.critical_above})`, position: "insideBottomLeft", fontSize: 10, fill: CHART_SERIES.temperature }}
                />
              )}
              <Tooltip
                cursor={{ stroke: CHART_UI.cursor, strokeDasharray: "3 3" }}
                labelFormatter={(t) => timeFmt.format(new Date(t))}
                formatter={(value, name) => {
                  if (name === "band" && Array.isArray(value)) {
                    return [`${fmtVal(value[0], unit, 2)} – ${fmtVal(value[1], unit, 2)}`, "Khoảng tin cậy"];
                  }
                  if (name === "observed") return [fmtVal(value, unit, 2), "Quan sát thực tế"];
                  if (name === "forecast") return [fmtVal(value, unit, 2), "Dự báo"];
                  return [value, name];
                }}
              />
              <Area
                dataKey="band"
                name="band"
                stroke="none"
                fill={CHART_SERIES.primaryBand}
                fillOpacity={0.18}
                isAnimationActive={false}
              />
              <Line
                type="monotone"
                dataKey="observed"
                name="observed"
                stroke={CHART_SERIES.primary}
                strokeWidth={2}
                dot={false}
                connectNulls={false}
                isAnimationActive={false}
              />
              <Line
                type="monotone"
                dataKey="forecast"
                name="forecast"
                stroke={CHART_SERIES.prediction}
                strokeWidth={2}
                strokeDasharray="5 5"
                dot={{ r: 2.5, fill: CHART_SERIES.prediction }}
                connectNulls={false}
                isAnimationActive={false}
              />
            </ComposedChart>
          </ResponsiveContainer>
        </div>

        <div className="rounded-lg border border-border bg-surface-subtle p-3 text-sm text-ink">
          <p className="mb-1 flex items-center gap-1.5 text-xs font-semibold text-ink-muted">
            <Info size={14} aria-hidden="true" />
            <span>Diễn giải dự báo</span>
          </p>
          <p className="whitespace-pre-wrap text-sm leading-relaxed">
            {data.explanation || "Không có ghi chú bổ sung."}
          </p>
        </div>
      </Card>
    </div>
  );
};

const CorrelationTab = ({ data, loading, error, onRetry }) => {
  const chartData = useMemo(() => {
    if (!data?.correlations) return [];
    return data.correlations
      .filter((c) => c.r !== null && c.r !== undefined && !Number.isNaN(Number(c.r)))
      .map((c) => ({
        ...c,
        displayLabel: c.scope === "greenhouse" ? `${c.label} (Cả nhà kính)` : c.label,
      }))
      .sort((a, b) => Math.abs(b.r) - Math.abs(a.r));
  }, [data]);

  const columns = useMemo(
    () => [
      {
        key: "label",
        header: "Cảm biến đối chiếu",
        render: (row) => (
          <span className="font-medium text-ink">
            {row.label}
            {row.scope === "greenhouse" && (
              <span className="ml-1.5 rounded bg-accent-50 px-1.5 py-0.5 text-[10px] font-semibold text-accent-700">
                Cả nhà kính
              </span>
            )}
          </span>
        ),
      },
      {
        key: "r",
        header: "Hệ số Pearson (r)",
        align: "right",
        render: (row) =>
          row.r === null || row.r === undefined ? (
            <span className="text-ink-subtle">—</span>
          ) : (
            <span className={row.r >= 0 ? "font-semibold text-accent-700" : "font-semibold text-status-critical-text"}>
              {fmtSigned(row.r, "", 3)}
            </span>
          ),
      },
      {
        key: "n_pairs",
        header: "Số cặp mẫu",
        align: "right",
        render: (row) => fmtVal(row.n_pairs, "", 0),
      },
      {
        key: "strength",
        header: "Đánh giá",
        render: (row) => <span className="text-ink-muted">{correlationStrengthLabel(row.r)}</span>,
      },
    ],
    []
  );

  if (loading) {
    return (
      <Card className="py-12 text-center text-sm text-ink-muted">
        Đang tính hệ số tương quan giữa 10 cảm biến...
      </Card>
    );
  }

  if (error) {
    return <ErrorState message={error} onRetry={onRetry} />;
  }

  if (!data || !data.has_data || !data.correlations?.length) {
    return (
      <EmptyState
        icon={BarChart3}
        title="Chưa đủ cặp dữ liệu để tính tương quan"
        description={data?.explanation || "Hãy thử mở rộng khoảng ngày hoặc chọn zone có dữ liệu đầy đủ hơn."}
      />
    );
  }

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-5">
        <Card className="lg:col-span-3 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-base font-bold text-ink">
                Tương quan Pearson với {data.target_label || data.target_sensor}
              </h3>
              <p className="text-xs text-ink-subtle">
                Số cửa sổ mẫu hợp lệ: <strong className="text-ink tabular-nums">{fmtVal(data.sample_buckets, "", 0)}</strong>
                {data.period ? ` · Giai đoạn: ${data.period}` : ""}
              </p>
            </div>
          </div>

          {chartData.length === 0 ? (
            <EmptyState
              icon={BarChart3}
              title="Không có cặp cảm biến nào đủ biến thiên để tính Pearson r"
              description="Các cảm biến còn lại có thể thiếu dữ liệu đồng thời hoặc đứng giá trị."
            />
          ) : (
            <div className="h-80 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart
                  data={chartData}
                  layout="vertical"
                  margin={{ top: 8, right: 20, bottom: 8, left: 10 }}
                >
                  <CartesianGrid strokeDasharray="3 3" stroke={CHART_UI.grid} horizontal={false} />
                  <XAxis
                    type="number"
                    domain={[-1, 1]}
                    ticks={[-1, -0.5, 0, 0.5, 1]}
                    tick={{ fontSize: 11, fill: CHART_UI.axisText }}
                  />
                  <YAxis
                    type="category"
                    dataKey="displayLabel"
                    width={150}
                    tick={{ fontSize: 11, fill: CHART_UI.axisText }}
                  />
                  <ReferenceLine x={0} stroke={CHART_UI.axisText} />
                  <Tooltip
                    formatter={(value, _name, props) => [
                      `${fmtSigned(value, "", 3)} (${props?.payload?.n_pairs ?? "—"} cặp)`,
                      "Hệ số r",
                    ]}
                  />
                  <Bar dataKey="r" radius={[4, 4, 4, 4]} isAnimationActive={false}>
                    {chartData.map((entry) => (
                      <Cell
                        key={entry.sensor_type}
                        fill={entry.r >= 0 ? CHART_SERIES.correlation : CHART_SERIES.temperature}
                      />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </Card>

        <Card className="lg:col-span-2 flex flex-col justify-between gap-4">
          <div>
            <h3 className="mb-2 text-base font-bold text-ink">Diễn giải tương quan</h3>
            <p className="whitespace-pre-wrap text-sm leading-relaxed text-ink-muted">
              {data.explanation || "Hệ số r gần +1 cho thấy hai đại lượng cùng tăng/giảm; gần -1 cho thấy biến thiên ngược chiều."}
            </p>
          </div>
          <div className="rounded-lg border border-border bg-surface-subtle p-3 text-xs text-ink-muted space-y-1">
            <p className="font-semibold text-ink">Lưu ý đọc chỉ số:</p>
            <p>• Chỉ số r được tính theo cửa sổ thời gian đồng bộ giữa hai cảm biến.</p>
            <p>• Cảm biến Mực nước bồn thuộc phạm vi Cả nhà kính nên dùng chung cho cả 4 zone.</p>
          </div>
        </Card>
      </div>

      <Card className="p-0 overflow-hidden">
        <div className="border-b border-border px-4 py-3">
          <h3 className="text-sm font-bold text-ink">Bảng chi tiết hệ số tương quan</h3>
        </div>
        <DataTable
          columns={columns}
          rows={data.correlations}
          rowKey={(r) => r.sensor_type}
          emptyMessage="Chưa có dữ liệu tương quan."
        />
      </Card>
    </div>
  );
};

const OverviewTab = ({ historyData, modelPerf, loading, error, onRetry }) => {
  const sensorRows = useMemo(() => {
    const stats = historyData?.sensor_stats || {};
    const order = FALLBACK_SENSORS.map((s) => s.sensor_type);
    const keys = Array.from(new Set([...order, ...Object.keys(stats)]));
    return keys
      .filter((k) => stats[k] || order.includes(k))
      .map((k) => {
        const s = stats[k];
        const fallback = FALLBACK_SENSORS.find((f) => f.sensor_type === k);
        return {
          sensor_type: k,
          label: s?.label || fallback?.label || k,
          unit: s?.unit ?? fallback?.unit ?? "",
          scope: s?.scope || fallback?.scope || "zone",
          min: s?.min ?? null,
          avg: s?.avg ?? null,
          max: s?.max ?? null,
          p95: s?.p95 ?? null,
          pct_in_range: s?.pct_in_range ?? null,
          completeness: s?.completeness ?? null,
          count: s?.count ?? null,
        };
      });
  }, [historyData]);

  const sensorColumns = useMemo(
    () => [
      {
        key: "label",
        header: "Cảm biến",
        render: (r) => (
          <div>
            <span className="font-semibold text-ink">{r.label}</span>
            {r.unit && <span className="ml-1 text-xs text-ink-subtle">({r.unit})</span>}
          </div>
        ),
      },
      {
        key: "scope",
        header: "Phạm vi",
        render: (r) => (
          <span
            className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
              r.scope === "greenhouse"
                ? "bg-accent-50 text-accent-700"
                : "bg-surface-muted text-ink-muted"
            }`}
          >
            {r.scope === "greenhouse" ? "Cả nhà kính" : "Theo zone"}
          </span>
        ),
      },
      { key: "min", header: "Min", align: "right", render: (r) => fmtVal(r.min, "", 2) },
      { key: "avg", header: "TB", align: "right", render: (r) => fmtVal(r.avg, "", 2) },
      { key: "max", header: "Max", align: "right", render: (r) => fmtVal(r.max, "", 2) },
      { key: "p95", header: "P95", align: "right", render: (r) => fmtVal(r.p95, "", 2) },
      { key: "pct_in_range", header: "% Trong ngưỡng", align: "right", render: (r) => fmtRatioPct(r.pct_in_range) },
      { key: "completeness", header: "Độ đầy đủ", align: "right", render: (r) => fmtRatioPct(r.completeness) },
      { key: "count", header: "Số mẫu", align: "right", render: (r) => fmtVal(r.count, "", 0) },
    ],
    []
  );

  if (loading) {
    return (
      <Card className="py-12 text-center text-sm text-ink-muted">
        Đang tải tổng hợp 10 cảm biến và thông số mô hình AI...
      </Card>
    );
  }

  if (error) {
    return <ErrorState message={error} onRetry={onRetry} />;
  }

  const alerts = historyData?.alerts_summary;
  const featureImportance = modelPerf?.irrigation?.feature_importance || [];
  const sensorNameMap = Object.fromEntries(FALLBACK_SENSORS.map((s) => [s.sensor_type, s.label]));

  return (
    <div className="space-y-4">
      {!historyData || !historyData.has_data ? (
        <EmptyState
          icon={Activity}
          title="Chưa có dữ liệu thống kê lịch sử trong khoảng thời gian đã chọn"
          description={historyData?.message || "Hãy thử chọn khoảng thời gian khác hoặc kiểm tra pipeline dữ liệu."}
        />
      ) : (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <StatCard
              label="Số lần tưới"
              value={fmtVal(historyData.irrigation_events, "", 0)}
              icon={Droplet}
            />
            <StatCard
              label="Tổng thời gian tưới"
              value={fmtVal(historyData.total_irrigation_minutes, "phút", 1)}
            />
            <StatCard
              label="Lượng nước ước tính"
              value={fmtVal(historyData.estimated_water_liters, "L", 1)}
            />
            <StatCard
              label="Cải thiện độ ẩm đất TB"
              value={fmtSigned(historyData.soil_moisture_improvement, "điểm %", 1)}
            />
          </div>

          <Card className="p-0 overflow-hidden">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3">
              <div>
                <h3 className="text-sm font-bold text-ink">Bảng thống kê 10 cảm biến</h3>
                {historyData.from_day && historyData.to_day && (
                  <p className="text-xs text-ink-subtle">
                    Từ {historyData.from_day} đến {historyData.to_day}
                  </p>
                )}
              </div>
              <span className="text-xs text-ink-subtle">
                {(historyData.greenhouse_id || "").toUpperCase()} / {(historyData.zone_id || "").toUpperCase()}
              </span>
            </div>
            <DataTable
              columns={sensorColumns}
              rows={sensorRows}
              rowKey={(r) => r.sensor_type}
            />
          </Card>

          {alerts && (
            <Card className="space-y-3">
              <h3 className="text-sm font-bold text-ink">Tóm tắt cảnh báo Q4 của nhà kính</h3>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div className="rounded-lg border border-border bg-surface-subtle p-3">
                  <p className="text-xs text-ink-muted">Tổng cảnh báo</p>
                  <p className="mt-0.5 text-xl font-bold tabular-nums text-ink">{fmtVal(alerts.total, "", 0)}</p>
                </div>
                <div className="rounded-lg border border-border bg-surface-subtle p-3">
                  <p className="text-xs text-ink-muted">Đang mở</p>
                  <p className="mt-0.5 text-xl font-bold tabular-nums text-status-warning-text">{fmtVal(alerts.active, "", 0)}</p>
                </div>
                <div className="rounded-lg border border-status-critical-border bg-status-critical-bg p-3">
                  <p className="text-xs text-status-critical-text">Mức Nguy hiểm</p>
                  <p className="mt-0.5 text-xl font-bold tabular-nums text-status-critical-text">{fmtVal(alerts.critical, "", 0)}</p>
                </div>
                <div className="rounded-lg border border-status-warning-border bg-status-warning-bg p-3">
                  <p className="text-xs text-status-warning-text">Mức Cảnh báo</p>
                  <p className="mt-0.5 text-xl font-bold tabular-nums text-status-warning-text">{fmtVal(alerts.warning, "", 0)}</p>
                </div>
              </div>
              {alerts.by_rule && Object.keys(alerts.by_rule).length > 0 && (
                <div className="flex flex-wrap gap-2 pt-1">
                  {Object.entries(alerts.by_rule).map(([rule, count]) => (
                    <span
                      key={rule}
                      className="rounded-full border border-border bg-surface-subtle px-3 py-1 text-xs text-ink"
                    >
                      {formatRuleLabel(rule)}: <strong className="tabular-nums">{fmtVal(count, "", 0)}</strong>
                    </span>
                  ))}
                </div>
              )}
            </Card>
          )}
        </>
      )}

      {modelPerf && (
        <Card className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="flex items-center gap-2 text-sm font-bold text-ink">
              <Cpu size={16} className="text-brand-700" aria-hidden="true" />
              <span>Thông tin mô hình AI & Độ quan trọng đặc trưng</span>
            </h3>
            <div className="flex flex-wrap items-center gap-2 text-xs">
              {modelPerf.catalog_version && (
                <span className="rounded-md border border-border bg-surface-subtle px-2 py-0.5 text-ink-muted">
                  Catalog v{modelPerf.catalog_version}
                </span>
              )}
              <span
                className={`rounded-md border px-2 py-0.5 font-semibold ${
                  modelPerf.llm_enabled
                    ? "border-accent-100 bg-accent-50 text-accent-700"
                    : "border-border bg-surface-muted text-ink-muted"
                }`}
              >
                {modelPerf.llm_enabled ? "Gemini LLM: Bật" : "Gemini LLM: Tắt (Cục bộ)"}
              </span>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div className="rounded-lg border border-border bg-surface-subtle p-3 text-xs">
              <p className="text-ink-muted">Mô hình tưới thông minh</p>
              <p className="mt-1 text-sm font-bold text-ink">
                Phiên bản {modelPerf.irrigation?.version || "—"}
              </p>
              <p className="mt-0.5 text-ink-muted">
                Độ chính xác: <strong className="text-ink tabular-nums">{fmtRatioPct(modelPerf.irrigation?.accuracy)}</strong>
              </p>
            </div>
            <div className="rounded-lg border border-border bg-surface-subtle p-3 text-xs">
              <p className="text-ink-muted">Trợ lý hội thoại</p>
              <p className="mt-1 text-sm font-bold text-ink">
                Phiên bản {modelPerf.chatbot?.version || "—"}
              </p>
              <p className="mt-0.5 text-ink-muted">
                Số nhóm ý định: <strong className="text-ink tabular-nums">{modelPerf.chatbot?.intents?.length ?? "—"}</strong>
              </p>
            </div>
            <div className="rounded-lg border border-border bg-surface-subtle p-3 text-xs">
              <p className="text-ink-muted">Độ bao phủ đặc trưng</p>
              <p className="mt-1 text-sm font-bold text-ink tabular-nums">
                {featureImportance.length} đặc trưng đầu vào
              </p>
              <p className="mt-0.5 text-ink-subtle">Đồng bộ 10 cảm biến Big Data</p>
            </div>
          </div>

          {featureImportance.length > 0 && (
            <div className="space-y-2">
              <p className="text-xs font-semibold text-ink-muted">Trọng số ảnh hưởng của các đặc trưng (Feature Importance)</p>
              <div className="space-y-2">
                {featureImportance.map((item) => {
                  const pct = Math.max(0, Math.min(100, Number(item.importance) <= 1 ? Number(item.importance) * 100 : Number(item.importance)));
                  const label = sensorNameMap[item.feature] || item.feature;
                  return (
                    <div key={item.feature} className="space-y-1 text-xs">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium text-ink">{label}</span>
                        <span className="font-semibold tabular-nums text-ink-muted">{fmtRatioPct(item.importance)}</span>
                      </div>
                      <div className="h-2 w-full overflow-hidden rounded-full bg-surface-muted">
                        <div
                          className="h-full rounded-full bg-brand-700"
                          style={{ width: `${pct}%` }}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </Card>
      )}
    </div>
  );
};

const AdvancedAnalytics = () => {
  const [catalog, setCatalog] = useState(null);
  const [zonesData, setZonesData] = useState({ greenhouses: DEFAULT_GREENHOUSES });

  const [selectedGh, setSelectedGh] = useState(DEFAULT_GREENHOUSE_ID);
  const [selectedZone, setSelectedZone] = useState(DEFAULT_ZONE_ID);
  const [selectedSensor, setSelectedSensor] = useState("soil_moisture");
  const [timeMode, setTimeMode] = useState("14"); // "7" | "14" | "30" | "custom"
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [dateError, setDateError] = useState("");

  const [activeTab, setActiveTab] = useState("forecast");

  const [forecastData, setForecastData] = useState(null);
  const [correlationData, setCorrelationData] = useState(null);
  const [historyData, setHistoryData] = useState(null);
  const [modelPerf, setModelPerf] = useState(null);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const abortRef = useRef(null);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      aiAnalyticsService.getCatalog({ signal: controller.signal }),
      aiAnalyticsService.getZones({ signal: controller.signal }),
    ]).then(([catRes, zonesRes]) => {
      if (catRes?.data) setCatalog(catRes.data);
      if (zonesRes?.data?.greenhouses?.length) {
        setZonesData(zonesRes.data);
      }
    });
    return () => controller.abort();
  }, []);

  const greenhouses = useMemo(
    () => (zonesData?.greenhouses?.length ? zonesData.greenhouses : DEFAULT_GREENHOUSES),
    [zonesData]
  );

  const availableZones = useMemo(() => {
    const found = greenhouses.find((g) => g.greenhouse_id === selectedGh) || greenhouses[0];
    return found?.zones || [];
  }, [greenhouses, selectedGh]);

  useEffect(() => {
    if (availableZones.length > 0 && !availableZones.some((z) => z.zone_id === selectedZone)) {
      setSelectedZone(availableZones[0].zone_id);
    }
  }, [availableZones, selectedZone]);

  const sensorOptions = useMemo(() => buildSensorOptions(catalog), [catalog]);
  const selectedSensorMeta = useMemo(
    () => sensorOptions.find((s) => s.sensor_type === selectedSensor),
    [sensorOptions, selectedSensor]
  );

  const loadTabData = useCallback(async ({ forceRefresh = false } = {}) => {
    if (timeMode === "custom") {
      const validation = validateDateRange(startDate, endDate);
      if (!startDate || !endDate) {
        setDateError("Vui lòng chọn đầy đủ cả Từ ngày và Đến ngày.");
        return;
      }
      if (!validation.valid) {
        setDateError(validation.error);
        return;
      }
    }
    setDateError("");

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setLoading(true);
    setError("");

    const timeParams = timeMode === "custom"
      ? { startDate, endDate }
      : { days: Number(timeMode) || 14 };

    try {
      if (activeTab === "forecast") {
        const res = await aiAnalyticsService.getForecastAnalysis({
          gh: selectedGh,
          zone: selectedZone,
          sensorType: selectedSensor,
          horizonMinutes: 180,
          lookbackHours: 6,
          forceRefresh,
          signal: controller.signal,
        });
        if (res.canceled || controller.signal.aborted) return;
        if (res.success) {
          setForecastData(res.data);
          setError("");
        } else {
          setError(res.error || "Không tải được dữ liệu dự báo.");
        }
      } else if (activeTab === "correlation") {
        const res = await aiAnalyticsService.getCorrelationAnalysis({
          gh: selectedGh,
          zone: selectedZone,
          targetSensor: selectedSensor,
          ...timeParams,
          forceRefresh,
          signal: controller.signal,
        });
        if (res.canceled || controller.signal.aborted) return;
        if (res.success) {
          setCorrelationData(res.data);
          setError("");
        } else {
          setError(res.error || "Không tải được dữ liệu tương quan.");
        }
      } else {
        const [histRes, perfRes] = await Promise.all([
          aiAnalyticsService.getHistoricalAnalysis({
            gh: selectedGh,
            zone: selectedZone,
            ...timeParams,
            forceRefresh,
            signal: controller.signal,
          }),
          aiAnalyticsService.getModelPerformance({
            forceRefresh,
            signal: controller.signal,
          }),
        ]);
        if (histRes.canceled || perfRes.canceled || controller.signal.aborted) return;

        if (histRes.success) {
          setHistoryData(histRes.data);
        }
        if (perfRes.success) {
          setModelPerf(perfRes.data);
        }
        if (!histRes.success && !perfRes.success) {
          setError(histRes.error || perfRes.error || "Không tải được dữ liệu tổng hợp.");
        } else if (!histRes.success) {
          setError(histRes.error || "Không tải được thống kê lịch sử.");
        } else {
          setError("");
        }
      }
    } finally {
      if (!controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, [activeTab, selectedGh, selectedZone, selectedSensor, timeMode, startDate, endDate]);

  useEffect(() => {
    if (timeMode === "custom" && (!startDate || !endDate)) {
      return undefined;
    }
    loadTabData();
    return () => abortRef.current?.abort();
  }, [loadTabData, timeMode, startDate, endDate]);

  const handleApplyCustom = (e) => {
    e.preventDefault();
    loadTabData({ forceRefresh: true });
  };

  return (
    <div className="space-y-6">
      <PageHeader
        title="Phân tích nâng cao & dự báo AI"
        icon={TrendingUp}
        description="Dự báo xu hướng 3 giờ tới, tương quan Pearson 10 cảm biến và hiệu suất mô hình AI theo từng zone."
        actions={(
          <Button
            type="button"
            variant="secondary"
            onClick={() => loadTabData({ forceRefresh: true })}
            disabled={loading}
          >
            <RefreshCw size={15} className={loading ? "animate-spin" : ""} aria-hidden="true" />
            <span>Làm mới</span>
          </Button>
        )}
      />

      {/* Thanh bộ lọc thống nhất */}
      <Card>
        <form onSubmit={handleApplyCustom} className="space-y-3">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Field id="analytics-gh" label="Nhà kính">
              <Select
                id="analytics-gh"
                value={selectedGh}
                onChange={(e) => setSelectedGh(e.target.value)}
              >
                {greenhouses.map((g) => (
                  <option key={g.greenhouse_id} value={g.greenhouse_id}>
                    {g.greenhouse_id.toUpperCase()}
                  </option>
                ))}
              </Select>
            </Field>

            <Field id="analytics-zone" label="Zone">
              <Select
                id="analytics-zone"
                value={selectedZone}
                onChange={(e) => setSelectedZone(e.target.value)}
              >
                {availableZones.map((z) => (
                  <option key={z.zone_id} value={z.zone_id}>
                    {z.zone_id.toUpperCase()}
                  </option>
                ))}
              </Select>
            </Field>

            <Field
              id="analytics-sensor"
              label="Cảm biến (10 cảm biến)"
              hint={
                selectedSensorMeta?.scope === "greenhouse"
                  ? "Phạm vi: Cả nhà kính (dùng chung cho 4 zone)"
                  : null
              }
            >
              <Select
                id="analytics-sensor"
                value={selectedSensor}
                onChange={(e) => setSelectedSensor(e.target.value)}
              >
                {sensorOptions.map((s) => (
                  <option key={s.sensor_type} value={s.sensor_type}>
                    {s.optionLabel}
                  </option>
                ))}
              </Select>
            </Field>

            <Field id="analytics-period" label="Khoảng thời gian">
              <Select
                id="analytics-period"
                value={timeMode}
                onChange={(e) => {
                  setTimeMode(e.target.value);
                  setDateError("");
                }}
              >
                <option value="7">7 ngày gần đây</option>
                <option value="14">14 ngày gần đây</option>
                <option value="30">30 ngày gần đây</option>
                <option value="custom">Tùy chỉnh Từ ngày – Đến ngày</option>
              </Select>
            </Field>
          </div>

          {timeMode === "custom" && (
            <div className="flex flex-col gap-3 border-t border-border pt-3 sm:flex-row sm:items-end">
              <Field id="analytics-start-date" label="Từ ngày" className="sm:w-48">
                <Input
                  id="analytics-start-date"
                  type="date"
                  value={startDate}
                  onChange={(e) => setStartDate(e.target.value)}
                  error={Boolean(dateError)}
                />
              </Field>
              <Field id="analytics-end-date" label="Đến ngày" className="sm:w-48">
                <Input
                  id="analytics-end-date"
                  type="date"
                  value={endDate}
                  onChange={(e) => setEndDate(e.target.value)}
                  error={Boolean(dateError)}
                />
              </Field>
              <Button type="submit" variant="primary" disabled={loading}>
                Áp dụng khoảng ngày
              </Button>
            </div>
          )}

          {dateError && (
            <ErrorState message={dateError} />
          )}
        </form>
      </Card>

      <Tabs
        ariaLabel="Phân tích nâng cao AI"
        value={activeTab}
        onChange={setActiveTab}
        tabs={[
          { value: "forecast", label: "Dự báo xu hướng" },
          { value: "correlation", label: "Tương quan 10 cảm biến" },
          { value: "overview", label: "Tổng hợp 10 cảm biến & Mô hình AI" },
        ]}
      />

      {activeTab === "forecast" && (
        <ForecastTab
          data={forecastData}
          loading={loading}
          error={error}
          onRetry={() => loadTabData({ forceRefresh: true })}
        />
      )}

      {activeTab === "correlation" && (
        <CorrelationTab
          data={correlationData}
          loading={loading}
          error={error}
          onRetry={() => loadTabData({ forceRefresh: true })}
        />
      )}

      {activeTab === "overview" && (
        <OverviewTab
          historyData={historyData}
          modelPerf={modelPerf}
          loading={loading}
          error={error}
          onRetry={() => loadTabData({ forceRefresh: true })}
        />
      )}
    </div>
  );
};

export default AdvancedAnalytics;
