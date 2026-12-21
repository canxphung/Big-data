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
  if (!row || !Number.isFinite(row.avg) || row.avg < 0 || !(row.count > 0) || !(period > 0)) return null;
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

/**
 * Tổng hợp thống kê theo kỳ từ /bigdata/daily-stats.
 * Tách riêng: trung bình có trọng số theo số mẫu hợp lệ, min/max gốc,
 * độ đầy đủ trên toàn bộ kỳ đã chọn, số ngày có mẫu và tỷ lệ mẫu trong ngưỡng.
 * Không đổi ngày thiếu thành 0 và giữ nguyên giá trị 0 hợp lệ.
 */
export function periodSummary(rows = [], options = {}) {
  const { days, fromDay, toDay, periodS = 0, sensorType = '' } = options;
  const spanFromDates = fromDay && toDay && Number.isFinite(Date.parse(fromDay)) && Number.isFinite(Date.parse(toDay))
    ? Math.max(1, Math.round((Date.parse(toDay) - Date.parse(fromDay)) / 86400000) + 1)
    : null;
  const totalDays = Number.isFinite(days) && days > 0 ? Math.round(days) : (spanFromDates ?? rows.length);

  const validRows = rows.filter(r => r && r.count > 0 && Number.isFinite(r.avg));
  const distinctDays = new Set(validRows.map(r => r.day)).size;
  const totalSamples = validRows.reduce((sum, r) => sum + r.count, 0);
  const weightedAvg = totalSamples > 0
    ? validRows.reduce((sum, r) => sum + r.avg * r.count, 0) / totalSamples
    : null;

  const mins = rows.filter(r => r && r.count > 0 && Number.isFinite(r.min)).map(r => r.min);
  const maxs = rows.filter(r => r && r.count > 0 && Number.isFinite(r.max)).map(r => r.max);
  const p95s = rows.filter(r => r && r.count > 0 && Number.isFinite(r.p95)).map(r => r.p95);

  const expectedFromRows = rows.find(r => Number.isFinite(r?.expected_count) && r.expected_count > 0 && !r.is_partial)?.expected_count
    ?? rows.find(r => Number.isFinite(r?.expected_count) && r.expected_count > 0)?.expected_count
    ?? (periodS > 0 ? Math.round(86400 / periodS) : 0);

  // Độ đầy đủ toàn kỳ: nếu có expected_count cho mỗi ngày thì chia cho tổng kỳ vọng cả kỳ.
  // Tránh hiểu nhầm 2 ngày đủ 6% thành dữ liệu đầy đủ cho 90 ngày.
  const expectedByDay = new Map();
  for (const r of rows) {
    if (r && r.day && Number.isFinite(r.expected_count) && r.expected_count > 0) {
      expectedByDay.set(r.day, r.expected_count);
    }
  }
  let periodExpected = 0;
  if (totalDays > 0 && expectedFromRows > 0) {
    if (fromDay && toDay && spanFromDates) {
      const start = Date.parse(fromDay);
      for (let i = 0; i < spanFromDates; i += 1) {
        const dayKey = new Date(start + i * 86400000).toISOString().slice(0, 10);
        periodExpected += expectedByDay.get(dayKey) ?? expectedFromRows;
      }
    } else {
      const knownExpected = [...expectedByDay.values()].reduce((a, b) => a + b, 0);
      const missingDays = Math.max(0, totalDays - expectedByDay.size);
      periodExpected = knownExpected + missingDays * expectedFromRows;
    }
  }
  const periodCompleteness = periodExpected > 0 ? Math.min(1, totalSamples / periodExpected) : null;

  const partialRow = toDay ? rows.find(r => r?.day === toDay && r.is_partial) : rows.find(r => r?.is_partial);
  const inRangeRatio = stability(rows);
  const water = sensorType === 'water_flow' ? waterSummary(rows, periodS) : { litres: null, days: 0 };

  return {
    totalDays,
    daysWithData: distinctDays,
    totalSamples,
    periodExpected: periodExpected > 0 ? periodExpected : null,
    avg: weightedAvg,
    min: mins.length ? Math.min(...mins) : null,
    max: maxs.length ? Math.max(...maxs) : null,
    maxP95: p95s.length ? Math.max(...p95s) : null,
    periodCompleteness,
    inRangeRatio,
    waterLitres: water.litres,
    waterDays: water.days,
    hasPartialToday: Boolean(partialRow),
    partialComputedAt: partialRow?.computed_at || null,
    isLowCoverage: totalDays > 0 && (distinctDays < totalDays || (periodCompleteness !== null && periodCompleteness < 0.7)),
    isEmpty: validRows.length === 0,
  };
}

export function formatShortDate(isoDay) {
  if (typeof isoDay !== 'string' || !/^\d{4}-\d{2}-\d{2}/.test(isoDay)) return '—';
  const [y, m, d] = isoDay.slice(0, 10).split('-');
  return `${d}/${m}/${y}`;
}

export function formatDayMonth(isoDay) {
  if (typeof isoDay !== 'string' || !/^\d{4}-\d{2}-\d{2}/.test(isoDay)) return '—';
  const [, m, d] = isoDay.slice(0, 10).split('-');
  return `${d}/${m}`;
}

export function formatInZone(value, timeZone = 'Asia/Ho_Chi_Minh', options = {}) {
  if (value === null || value === undefined || value === '') return '—';
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  const { withDate = true, withSeconds = false } = options;
  const fmt = new Intl.DateTimeFormat('vi-VN', {
    timeZone,
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
    ...(withSeconds ? { second: '2-digit' } : {}),
    ...(withDate ? { day: '2-digit', month: '2-digit' } : {}),
  });
  return fmt.format(date);
}

export function formatGapDuration(minutes) {
  const total = Math.max(0, Math.round(Number(minutes) || 0));
  if (total < 60) return `${total} phút`;
  const h = Math.floor(total / 60);
  const m = total % 60;
  return m === 0 ? `${h} giờ` : `${h} giờ ${m} phút`;
}

/**
 * Dựng trục thời gian đầy đủ theo từng phút trong [to - hours, to], tra cứu UTC bằng Map O(N),
 * chèn null cho phút thiếu để biểu đồ ngắt đường tại khoảng mất tín hiệu và hiển thị đúng múi giờ nhà kính.
 */
export function buildMinuteTimeline(seriesByType = {}, options = {}) {
  const {
    sensorTypes = [],
    hours = 24,
    to = new Date(),
    timeZone = 'Asia/Ho_Chi_Minh',
  } = options;
  const totalMinutes = Math.max(1, Math.round(hours * 60));
  const rawEnd = to instanceof Date ? to.getTime() : Date.parse(to);
  const endMs = Number.isFinite(rawEnd) ? Math.floor(rawEnd / 60000) * 60000 : Math.floor(Date.now() / 60000) * 60000;
  const startMs = endMs - (totalMinutes - 1) * 60000;

  const axisFmt = new Intl.DateTimeFormat('vi-VN', {
    timeZone, hour12: false, hour: '2-digit', minute: '2-digit',
  });
  const fullFmt = new Intl.DateTimeFormat('vi-VN', {
    timeZone, hour12: false, day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit',
  });

  const valueMaps = {};
  const stats = {};
  for (const type of sensorTypes) {
    const map = new Map();
    const series = seriesByType?.[type];
    const timestamps = series?.timestamps || [];
    const values = series?.values || [];
    for (let i = 0; i < timestamps.length; i += 1) {
      const parsed = Date.parse(timestamps[i]);
      if (!Number.isFinite(parsed)) continue;
      const minuteMs = Math.floor(parsed / 60000) * 60000;
      if (minuteMs < startMs || minuteMs > endMs) continue;
      const rawVal = values[i];
      const numVal = rawVal === null || rawVal === undefined || rawVal === '' ? NaN : Number(rawVal);
      if (Number.isFinite(numVal)) {
        map.set(minuteMs, numVal);
      }
    }
    valueMaps[type] = map;
    stats[type] = {
      presentCount: 0,
      totalMinutes,
      coverageRatio: 0,
      min: null,
      max: null,
      avg: null,
      sum: 0,
      latestTimestamp: null,
      gaps: [],
    };
  }

  const openGapStart = Object.fromEntries(sensorTypes.map(type => [type, null]));
  const points = new Array(totalMinutes);

  for (let i = 0; i < totalMinutes; i += 1) {
    const minuteMs = startMs + i * 60000;
    const dateObj = new Date(minuteMs);
    const point = {
      ts: minuteMs,
      iso: dateObj.toISOString(),
      time: axisFmt.format(dateObj),
      label: fullFmt.format(dateObj),
    };
    for (const type of sensorTypes) {
      const val = valueMaps[type].has(minuteMs) ? valueMaps[type].get(minuteMs) : null;
      point[type] = val;
      const s = stats[type];
      if (val !== null) {
        s.presentCount += 1;
        s.sum += val;
        s.min = s.min === null ? val : Math.min(s.min, val);
        s.max = s.max === null ? val : Math.max(s.max, val);
        s.latestTimestamp = point.iso;
        if (openGapStart[type] !== null) {
          const fromTs = openGapStart[type];
          const toTs = minuteMs - 60000;
          const gapMinutes = Math.round((toTs - fromTs) / 60000) + 1;
          if (gapMinutes >= 2) {
            s.gaps.push({ fromTs, toTs, minutes: gapMinutes });
          }
          openGapStart[type] = null;
        }
      } else if (openGapStart[type] === null) {
        openGapStart[type] = minuteMs;
      }
    }
    points[i] = point;
  }

  for (const type of sensorTypes) {
    const s = stats[type];
    if (openGapStart[type] !== null && s.presentCount > 0) {
      const fromTs = openGapStart[type];
      const toTs = endMs;
      const gapMinutes = Math.round((toTs - fromTs) / 60000) + 1;
      if (gapMinutes >= 2) {
        s.gaps.push({ fromTs, toTs, minutes: gapMinutes });
      }
    }
    s.coverageRatio = s.presentCount / totalMinutes;
    s.avg = s.presentCount > 0 ? s.sum / s.presentCount : null;
    delete s.sum;
  }

  return {
    points,
    startMs,
    endMs,
    totalMinutes,
    timeZone,
    stats,
  };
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

export function compareZonesCsv(zoneRows, { gh, sensorLabel, unit, fromDay, toDay, flow = false }) {
  const header = [
    'Nhà kính', 'Zone', 'Từ ngày', 'Đến ngày', 'Cảm biến', 'Đơn vị',
    'Trung bình kỳ', 'Thấp nhất', 'Cao nhất', 'Số ngày có dữ liệu', 'Tổng ngày kỳ',
    'Đủ dữ liệu toàn kỳ (%)', 'Trong ngưỡng (%)',
    ...(flow ? ['Lít ước tính'] : []),
  ];
  const percent = v => Number.isFinite(v) ? +(v * 100).toFixed(2) : null;
  const rows = [header];
  for (const item of zoneRows) {
    const s = item.summary;
    rows.push([
      gh, item.zoneId, fromDay || '', toDay || '', sensorLabel, unit || '',
      Number.isFinite(s.avg) ? +s.avg.toFixed(4) : null,
      s.min, s.max, s.daysWithData, s.totalDays,
      percent(s.periodCompleteness), percent(s.inRangeRatio),
      ...(flow ? [Number.isFinite(s.waterLitres) ? +s.waterLitres.toFixed(2) : null] : []),
    ]);
  }
  return '\uFEFF' + rows.map(row => row.map(csvCell).join(',')).join('\r\n') + '\r\n';
}

export function live24hCsv(points, { gh, zone, sensorType, sensorLabel, unit, timeZone = 'Asia/Ho_Chi_Minh' }) {
  const header = [
    'Nhà kính', 'Zone', 'Cảm biến', 'Thời điểm địa phương (' + timeZone + ')',
    'Thời điểm (UTC)', 'Giá trị (' + (unit || '') + ')', 'Trạng thái',
  ];
  const rows = [header];
  for (const point of points) {
    const value = point?.[sensorType];
    const hasValue = value !== null && value !== undefined && Number.isFinite(value);
    rows.push([
      gh || '', zone || 'Cả nhà kính', sensorLabel,
      point.label || '', point.iso || '',
      hasValue ? value : null,
      hasValue ? 'Có dữ liệu' : 'Thiếu dữ liệu',
    ]);
  }
  return '\uFEFF' + rows.map(row => row.map(csvCell).join(',')).join('\r\n') + '\r\n';
}
