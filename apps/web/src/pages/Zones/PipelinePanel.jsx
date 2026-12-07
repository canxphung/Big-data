// src/pages/Zones/PipelinePanel.jsx
// Sức khỏe pipeline (/bigdata/pipeline/metrics): driver Spark ghi metrics cửa sổ 1 phút mỗi 10 s. Tốc độ vào và độ
// trễ lấy từ Q5 (không cộng các query cùng đọc một topic). Số liệu cũ (status = stale) được làm mờ và ghi rõ thời
// điểm, không hiển thị như số hiện tại.
import React, { useCallback, useMemo } from 'react';
import { Activity, AlertTriangle, Gauge } from 'lucide-react';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getPipelineMetrics } from '../../utils/bigdataService';
import { formatAge, timeFormatter } from './zoneFormat';

const REFRESH_MS = 10000;
const QUERY_LABEL = {
  q1_bronze: 'Q1 · thô → Bronze',
  q6_ground_truth: 'Q6 · nhãn lỗi → Bronze',
  q6_irrigation_events: 'Q6 · lịch sử tưới → Bronze',
  q5_serving: 'Q5 · mới nhất → Redis',
  q2_raw_cassandra: 'Q2 · điểm thô → Cassandra',
  q3_agg_1m: 'Q3 · tổng hợp 1 phút',
  q4_alerts: 'Q4 · cảnh báo',
};

const num = (value, digits = 0) => (value === null || value === undefined ? '—'
  : Number(value).toLocaleString('vi-VN', { maximumFractionDigits: digits, minimumFractionDigits: 0 }));
const seconds = (ms) => (ms === null || ms === undefined ? '—' : `${num(ms / 1000, 1)} s`);

const STATUS = {
  ok: { chip: 'bg-emerald-50 text-emerald-700 border-emerald-200', icon: Activity, label: 'Đang cập nhật' },
  stale: { chip: 'bg-amber-50 text-amber-700 border-amber-300', icon: AlertTriangle, label: 'Số liệu cũ' },
  unavailable: { chip: 'bg-gray-50 text-gray-600 border-gray-200', icon: AlertTriangle, label: 'Chưa có số liệu' },
};

const PipelinePanel = ({ timeZone }) => {
  const fetcher = useCallback((signal) => getPipelineMetrics(signal), []);
  const { data, error, loading } = usePolling(fetcher, REFRESH_MS, []);
  const formatTime = useMemo(() => timeFormatter(timeZone), [timeZone]);
  const formatDateTime = useMemo(() => timeFormatter(timeZone, true), [timeZone]);
  const status = STATUS[data?.status] || STATUS.unavailable;
  const StatusIcon = status.icon;
  const current = data?.status === 'ok';
  const valueTone = current ? 'text-gray-800' : 'text-gray-400';

  const tiles = data ? [
    ['Tốc độ vào (1 phút)', `${num(data.ingest_rate_1m, 1)} bản/s`, 'Kafka → Q5'],
    ['Năng lực xử lý Q5', `${num(data.processing_rate_1m, 0)} bản/s`, 'bản / thời gian chạy batch'],
    ['Độ trễ đầu-cuối p95', seconds(data.p95_latency_ms), `p50 ${seconds(data.p50_latency_ms)}`],
    ['Thiết bị → Kafka p95', data.p95_ingest_latency_ms === null ? '—' : `${num(data.p95_ingest_latency_ms)} ms`,
      `${num(data.latency_samples)} mẫu`],
    ['Tồn Kafka', `${num(data.spark_lag_events)} bản`, 'query chậm nhất'],
    ['Đã nhận từ khi khởi động', num(data.total_ingested),
      `${num(data.total_invalid)} lỗi · từ ${formatDateTime(data.started_at)}`],
  ] : [];

  return (
    <section className="rounded-xl border border-gray-200 bg-white">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-gray-100 px-4 py-3">
        <h2 className="flex items-center gap-2 font-semibold text-gray-700">
          <Gauge size={18} className="text-indigo-500" /> Sức khỏe pipeline
          <span className="text-xs font-normal text-gray-400">Spark streaming, cửa sổ {data?.window_s ?? 60} giây</span>
        </h2>
        {data && (
          <span className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs ${status.chip}`}>
            <StatusIcon size={13} /> {status.label}
            {data.updated_at ? ` · ${formatAge(data.age_s)}` : ''}
          </span>
        )}
      </div>

      {error && !data ? (
        <div className="flex items-center gap-2 px-4 py-4 text-sm text-red-600"><AlertTriangle size={16} /> {errorMessage(error)}</div>
      ) : loading && !data ? (
        <div className="flex justify-center py-6">
          <div className="h-7 w-7 animate-spin rounded-full border-b-2 border-t-2 border-indigo-500" />
        </div>
      ) : data?.status === 'unavailable' ? (
        <p className="px-4 py-6 text-center text-sm text-gray-400">
          Chưa có metrics: Spark streaming chưa chạy hoặc chưa ghi lần nào (profile pipeline).
        </p>
      ) : data && (
        <div className="space-y-4 p-4">
          {data.status === 'stale' && (
            <div className="flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-700">
              <AlertTriangle size={16} />
              Metrics dừng cập nhật từ {formatTime(data.updated_at)} ({formatAge(data.age_s)}): Spark streaming có thể đã
              dừng. Các số dưới đây là của lần ghi cuối, không phải hiện tại.
            </div>
          )}
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
            {tiles.map(([label, value, note]) => (
              <div key={label} className="rounded-lg border border-gray-100 bg-gray-50 p-3">
                <div className="text-xs text-gray-500">{label}</div>
                <div className={`text-xl font-semibold ${valueTone}`}>{value}</div>
                <div className="truncate text-[11px] text-gray-400" title={note}>{note}</div>
              </div>
            ))}
          </div>
          <div className="overflow-x-auto">
            <table className="min-w-full text-sm">
              <thead className="text-left text-xs text-gray-500">
                <tr className="border-b border-gray-100">
                  <th className="py-2 pr-3 font-medium">Query</th>
                  <th className="px-2 py-2 text-right font-medium">Batch</th>
                  <th className="px-2 py-2 text-right font-medium">Vào (bản/s)</th>
                  <th className="px-2 py-2 text-right font-medium">Năng lực (bản/s)</th>
                  <th className="px-2 py-2 text-right font-medium">Thời gian batch</th>
                  <th className="px-2 py-2 text-right font-medium">Tồn Kafka</th>
                  <th className="px-2 py-2 font-medium">Watermark</th>
                  <th className="px-2 py-2 text-right font-medium">Dòng state</th>
                  <th className="py-2 pl-2 text-right font-medium">Bỏ vì trễ (1 phút)</th>
                </tr>
              </thead>
              <tbody className={`divide-y divide-gray-50 tabular-nums ${current ? 'text-gray-700' : 'text-gray-400'}`}>
                {data.queries.map((q) => (
                  <tr key={q.name}>
                    <td className="whitespace-nowrap py-2 pr-3">{QUERY_LABEL[q.name] || q.name}</td>
                    <td className="px-2 py-2 text-right">{num(q.batch_id)}</td>
                    <td className="px-2 py-2 text-right">{num(q.input_rate_1m, 1)}</td>
                    <td className="px-2 py-2 text-right">{num(q.processing_rate, 0)}</td>
                    <td className="px-2 py-2 text-right">{q.batch_duration_ms === null ? '—' : `${num(q.batch_duration_ms)} ms`}</td>
                    <td className="px-2 py-2 text-right">{num(q.offsets_behind)}</td>
                    <td className="whitespace-nowrap px-2 py-2">{q.watermark ? formatTime(q.watermark) : '—'}</td>
                    <td className="px-2 py-2 text-right">{num(q.state_rows)}</td>
                    <td className="py-2 pl-2 text-right">{num(q.dropped_late_1m)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="text-[11px] text-gray-400">
            Tốc độ vào và độ trễ đo trên Q5; các query khác cùng đọc topic iot.sensor.raw nên không cộng dồn. Độ trễ
            đầu-cuối = lúc ghi xong Redis − event_time của thiết bị, gồm thời gian chờ trigger 5 s. Bộ đếm về 0 khi Spark
            khởi động lại.
            {data && error ? ` Lần tải gần nhất lỗi: ${errorMessage(error)}` : ''}
          </p>
        </div>
      )}
    </section>
  );
};

export default PipelinePanel;
