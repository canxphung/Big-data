import { useState } from 'react';
import { ChartSpline, ChevronUp } from 'lucide-react';
import Button from '../../components/ui/Button';
import { ErrorState } from '../../components/ui/StateBlocks';
import { usePolling } from '../../hooks/usePolling';
import { errorMessage, getReadings } from '../../utils/bigdataService';
import { forecastEnd, zoneForecast } from '../../utils/soilForecast';
import { usable } from '../../utils/irrigation';
import { formatValue, timeFormatter } from './zoneFormat';

const moisture = n => formatValue('soil_moisture', n) + '%';
const rmse = n => n.toLocaleString('vi-VN', { minimumFractionDigits: 3, maximumFractionDigits: 3 });

function Trend({ history, predicted }) {
  // Seven observations at 5-minute intervals and a single, equally spaced +30 minute endpoint.
  const values = [...history, predicted];
  const high = Math.max(...values);
  const low = Math.min(...values);
  const y = value => 32 + 50 * ((high + low) / 2 - value) / Math.max(2, high - low);
  return (
    <svg viewBox="0 0 300 64" className="w-full max-w-sm" role="img"
      aria-label={`Độ ẩm 30 phút qua từ ${moisture(history[0])} đến ${moisture(history.at(-1))}. Dự báo ${moisture(predicted)}.`}>
      <path d="M150 2V62" className="stroke-border-control" strokeDasharray="2 3" />
      <polyline points={history.map((v, i) => `${6 + i * 24},${y(v)}`).join(' ')}
        className="fill-none stroke-accent-700" strokeWidth="2.5" strokeLinejoin="round" />
      <line x1="150" y1={y(history.at(-1))} x2="294" y2={y(predicted)}
        className="stroke-brand-700" strokeWidth="2.5" strokeDasharray="5 5" />
      <circle cx="150" cy={y(history.at(-1))} r="4" className="fill-accent-700" />
      <circle cx="294" cy={y(predicted)} r="4" className="fill-white stroke-brand-700" strokeWidth="3" />
    </svg>
  );
}

function Result({ gh, zone, end, catalog }) {
  const fetchForecast = async signal => {
    const { default: model } = await import('../../models/soilMoisture.json');
    return zoneForecast({ gh, zone, end, catalog, signal }, model, getReadings);
  };
  const { data, loading, error, refresh } = usePolling(fetchForecast, 0, [gh, zone, end, catalog]);
  if (loading) return <p role="status">Đang đọc lịch sử cảm biến…</p>;
  if (error) return <ErrorState message={errorMessage(error)} onRetry={refresh} />;
  if (data?.status !== 'ok') {
    const message = data?.status === 'insufficient'
      ? `Chưa đủ dữ liệu trong 35 phút qua cho ${data.missing.map(s => s.toLowerCase()).join(', ')}.`
      : 'Không thể dự báo với dữ liệu và phiên bản mô hình hiện tại.';
    return (
      <div className="flex flex-wrap items-center gap-2">
        <p role="status">{message}</p>
        <Button variant="secondary" size="sm" onClick={refresh}>Thử lại</Button>
      </div>
    );
  }

  const time = timeFormatter(catalog.topology.timezone, true);
  return (
    <>
      <div className="grid grid-cols-2 items-center gap-3 sm:grid-cols-[auto_minmax(0,1fr)_auto]">
        <div>
          <p>Trung bình 5 phút</p>
          <p className="my-1 text-2xl font-bold tabular-nums text-accent-700">{moisture(data.history.at(-1))}</p>
          <p>{time(end)}</p>
        </div>
        <div className="col-span-2 row-start-2 flex justify-center sm:col-span-1 sm:col-start-2 sm:row-start-1">
          <Trend {...data} />
        </div>
        <div className="text-right">
          <p>Dự báo sau 30 phút</p>
          <p className="my-1 text-2xl font-bold tabular-nums text-brand-700">{moisture(data.predicted)}</p>
          <p>{time(data.target)}</p>
        </div>
      </div>
      <p className="mt-2 text-center text-xs">Nét liền thể hiện 30 phút đã đo. Vòng tròn cuối là giá trị dự báo.</p>
      <details className="mt-3 border-t border-border pt-3 text-xs leading-relaxed">
        <summary className="cursor-pointer font-semibold text-ink">Mô hình và sai số kiểm thử</summary>
        <p className="mt-2">Trên {data.rows.toLocaleString('vi-VN')} mẫu kiểm thử, RMSE là {rmse(data.rmse.gbt)} điểm phần trăm
          so với {rmse(data.rmse.persistence)} nếu giữ nguyên độ ẩm hiện tại.</p>
        {data.pumpTest && <p>Riêng {data.pumpTest.rows} mẫu quanh lúc tưới, RMSE tăng lên {rmse(data.pumpTest.rmse)} điểm phần trăm.</p>}
        <p className="mt-1">Spark MLlib GBT {data.version} dùng {data.days} ngày mô phỏng. Dự báo không điều khiển bơm.</p>
      </details>
    </>
  );
}

export default function SoilForecast({ gh, zone, catalog, latest }) {
  const [open, setOpen] = useState(false);
  const end = forecastEnd(latest?.server_time);
  const soil = latest?.readings?.soil_moisture;
  const flow = latest?.readings?.water_flow;
  const ready = catalog && usable(soil) && usable(flow) && Number.isFinite(end);
  const simulated = soil?.source === 'simulator' && flow?.source === 'simulator';
  return (
    <section className="rounded-xl border border-border bg-surface p-4 sm:px-5" aria-label="Dự báo độ ẩm đất">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <ChartSpline size={22} className="shrink-0 text-brand-700" aria-hidden="true" />
          <div>
            <h2 className="text-sm font-bold text-ink">Dự báo độ ẩm đất sau 30 phút</h2>
            <p className="mt-1 text-xs text-ink-muted">
              {!ready ? 'Đang chờ số đo độ ẩm đất và lưu lượng mới, hợp lệ.'
                : !simulated ? 'Mô hình thử nghiệm chỉ áp dụng cho khu mô phỏng.'
                  : 'Dựa trên 35 phút dữ liệu cảm biến. Cập nhật theo từng khoảng 5 phút.'}
            </p>
          </div>
        </div>
        {ready && simulated && (
          <Button size="sm" variant="secondary" onClick={() => setOpen(!open)} aria-expanded={open}>
            {open && <ChevronUp size={14} aria-hidden="true" />}
            {open ? 'Thu gọn' : 'Xem dự báo'}
          </Button>
        )}
      </div>
      {ready && simulated && open && (
        <div className="mt-4 border-t border-border pt-4 text-sm text-ink-muted" aria-live="polite">
          <Result key={end} gh={gh} zone={zone} end={end} catalog={catalog} />
        </div>
      )}
    </section>
  );
}
