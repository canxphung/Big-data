export function number(value) {
  if (!Number.isFinite(value)) return '—';
  // Giữ chênh lệch nhỏ của lưu lượng, tránh hiển thị “-0 L/min”.
  if (Math.abs(value) < 0.000005) return '0';
  return value.toLocaleString('vi-VN', { maximumFractionDigits: Math.abs(value) < 1 ? 5 : 2 });
}

export function dayDelta(stats, today) {
  const day = Date.parse(today);
  if (!Number.isFinite(day)) return {};
  const previous = new Date(day - 86400000).toISOString().slice(0, 10);
  const current = stats.find(r => r.day === today);
  const yesterday = stats.find(r => r.day === previous);
  const delta = Number.isFinite(current?.avg) && Number.isFinite(yesterday?.avg)
    ? current.avg - yesterday.avg : null;
  return { current, yesterday, delta };
}

// Mỗi bản lưu lượng (L/phút) chỉ đại diện cho một chu kỳ đo. Không lấp khoảng trống.
export function observedLitres(row, period) {
  if (!Number.isFinite(row.avg) || row.avg < 0 || !(row.count > 0) || !(period > 0)) return null;
  return row.avg * row.count * period / 60;
}

export function waterSummary(rows, period) {
  const samples = rows.map(r => observedLitres(r, period)).filter(Number.isFinite);
  return { litres: samples.length ? samples.reduce((a, b) => a + b, 0) : null, days: samples.length };
}

export function stability(rows) {
  const measured = rows.filter(r => Number.isFinite(r.pct_in_range) && r.count > 0);
  const total = measured.reduce((sum, r) => sum + r.count, 0);
  if (!total) return null;
  return measured.reduce((sum, r) => sum + r.pct_in_range * r.count, 0) / total;
}

// Dùng cùng cửa sổ phút. Bỏ cặp thiếu và không suy diễn hệ số cho chuỗi hằng.
export function correlate(left, right) {
  const first = new Map(left.filter(r => Number.isFinite(r.avg)).map(r => [Date.parse(r.window_start), r.avg]));
  let n = 0, xMean = 0, yMean = 0, xx = 0, yy = 0, xy = 0;
  for (const { window_start, avg: y } of right) {
    const t = Date.parse(window_start);
    const x = first.get(t);
    if (!Number.isFinite(t) || !Number.isFinite(x) || !Number.isFinite(y)) continue;
    const dx = x - xMean, dy = y - yMean;
    n++;
    xMean += dx / n;
    yMean += dy / n;
    xx += dx * (x - xMean);
    yy += dy * (y - yMean);
    xy += dx * (y - yMean);
  }
  const r = n >= 3 && xx > 0 && yy > 0 ? Math.max(-1, Math.min(1, xy / Math.sqrt(xx * yy))) : null;
  return { n, r };
}

export function trend(items, raw) {
  const valid = items.filter(p => raw ? p.quality !== 'invalid' && Number.isFinite(p.value) : Number.isFinite(p.avg));
  if (valid.length < 2) return null;
  // API trả mới nhất trước. So trung bình hai nhóm đầu và cuối, mỗi nhóm ~10% số điểm.
  const size = Math.ceil(valid.length / 10);
  const mean = rows => {
    const count = p => raw ? 1 : p.count || 1;
    return rows.reduce((n, p) => n + (raw ? p.value : p.avg) * count(p), 0)
      / rows.reduce((n, p) => n + count(p), 0);
  };
  return mean(valid.slice(0, size)) - mean(valid.slice(-size));
}

function csvCell(value) {
  const s = String(value ?? '');
  const safe = typeof value === 'string' && /^\s*[=+@-]/.test(s) ? "'" + s : s;
  return '"' + safe.replaceAll('"', '""') + '"';
}

export function dailyCsv(data, label) {
  const flow = data.sensor_type === 'water_flow';
  const rows = [['Ngày', 'Nhà kính', 'Zone', 'Cảm biến', 'Đơn vị', 'Min', 'Trung bình', 'Max', 'P95',
    'Độ lệch chuẩn', 'Số mẫu', 'Số mẫu dự kiến', 'Trong ngưỡng (%)', 'Đủ dữ liệu (%)', 'Số tạm', 'Tính lúc (UTC)',
    ...(flow ? ['Lít ước tính'] : [])]];
  const percent = v => Number.isFinite(v) ? +(v * 100).toFixed(2) : null;
  for (const row of data.stats) {
    rows.push([row.day, data.greenhouse_id, row.zone_id || 'Cả nhà kính', label, data.unit,
      row.min, row.avg, row.max, row.p95, row.stddev, row.count, row.expected_count,
      percent(row.pct_in_range), percent(row.completeness), row.is_partial ? 'Có' : 'Không', row.computed_at,
      ...(flow ? [observedLitres(row, data.period_s)] : [])]);
  }
  return '\uFEFF' + rows.map(row => row.map(csvCell).join(',')).join('\r\n') + '\r\n';
}
