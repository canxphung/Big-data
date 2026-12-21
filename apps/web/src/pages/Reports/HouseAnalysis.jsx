import { useMemo } from 'react';
import { Droplets } from 'lucide-react';
import { getDailyStats, errorMessage } from '../../utils/bigdataService';
import { number, stability, waterSummary } from '../../utils/analytics';
import { usePolling } from '../../hooks/usePolling';
import { ErrorState } from '../../components/ui/StateBlocks';

const climate = ['soil_moisture', 'temperature', 'humidity'];
const types = [...climate, 'water_flow'];

export default function HouseAnalysis({ gh, zones, zone, days, revision, sensors, onSelect }) {
  // Một truy vấn mỗi loại cho cả nhà kính, không tăng số request theo số zone.
  const { data, error, refresh } = usePolling(async signal => {
    const results = await Promise.allSettled(types.map(sensorType => getDailyStats({ gh, sensorType, days, signal })));
    if (results.every(r => r.status === 'rejected')) throw results[0].reason;
    return Object.fromEntries(results.map((result, i) => [types[i], result.value]));
  }, 300000, [gh, days, revision]);
  const rows = useMemo(() => zones.map(({ zone_id: id }) => {
    const stats = type => data?.[type]?.stats?.filter(s => s.zone_id === id) || [];
    const water = waterSummary(stats('water_flow'), data?.water_flow?.period_s);
    return { id, water, metrics: climate.map(type => {
      const samples = stats(type);
      return { ratio: stability(samples), measured: samples.filter(r => r.count > 0).length };
    }) };
  }), [data, zones]);

  return (
    <section className="rounded-xl border border-border bg-surface p-4 sm:p-5">
      <h2 className="text-lg font-bold">Độ ổn định và lượng nước · {gh}</h2>
      <p className="mt-1 text-xs leading-5 text-ink-muted">Tỷ lệ mẫu trong ngưỡng bình thường của từng cảm biến trong {days} ngày. Chọn zone để xem báo cáo chi tiết.</p>
      {error && <ErrorState message={errorMessage(error)} onRetry={refresh} />}
      {!data && !error && <p className="py-3 text-sm">Đang tổng hợp các zone…</p>}
      {data && <>
        {types.some(t => !data[t]) && <p className="py-2 text-xs text-status-warning-text">Thiếu dữ liệu từ một số cảm biến. <button type="button" className="underline" onClick={refresh}>Thử lại</button></p>}
        <div className="mt-3 overflow-x-auto">
          <table className="w-full whitespace-nowrap text-left text-sm tabular-nums">
            <thead className="bg-surface-muted text-xs text-ink-muted">
              <tr>
                <th className="p-3">Zone</th>
                {climate.map(type => <th className="p-3" key={type}>{sensors[type]?.label}</th>)}
                <th className="p-3"><span className="inline-flex items-center gap-1"><Droplets size={14} />Nước ước tính</span></th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {rows.map(({ id, metrics, water }) => (
                <tr key={id} className={zone === id ? 'bg-brand-50' : ''}>
                  <td className="p-3"><button type="button" onClick={() => onSelect(gh, id)}
                    aria-pressed={id === zone} className="font-bold text-accent-700 underline">{id}</button></td>
                  {metrics.map(({ ratio, measured }, i) => (
                    <td key={climate[i]} className="p-3">
                      {ratio === null ? '—' : <>
                        <div className="flex items-center gap-2">
                          <span className="h-2 w-16 overflow-hidden rounded-full bg-border">
                            <span className="block h-full bg-brand-700" style={{ width: ratio * 100 + '%' }} />
                          </span>
                          {number(ratio * 100)}%
                        </div>
                        {measured < days && <span className="text-xs text-ink-muted">{measured}/{days} ngày</span>}
                      </>}
                    </td>
                  ))}
                  <td className="p-3">{water.litres === null ? '—' : <>
                    <b className="text-accent-700">{number(water.litres)} L</b>
                    <div className="text-xs text-ink-muted">{water.days}/{days} ngày</div>
                  </>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mt-3 text-xs leading-5 text-ink-muted">Lượng nước chỉ tính trên các mẫu lưu lượng đã nhận, gồm cả số tạm hôm nay. Khi thiếu mẫu, tổng có thể thấp hơn thực tế. Chọn cảm biến lưu lượng để xem từng ngày.</p>
      </>}
    </section>
  );
}
