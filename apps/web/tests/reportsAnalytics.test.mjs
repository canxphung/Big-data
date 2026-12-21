import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildMinuteTimeline,
  compareZonesCsv,
  dailyCsv,
  dayDelta,
  formatGapDuration,
  formatInZone,
  live24hCsv,
  periodSummary,
} from '../src/utils/analytics.js';

test('periodSummary keeps valid zero readings distinct from missing days', () => {
  const summary = periodSummary([
    { day: '2026-12-19', count: 1440, expected_count: 1440, avg: 0, min: 0, max: 0, p95: 0, pct_in_range: 1, completeness: 1 },
    { day: '2026-12-20', count: 0, expected_count: 1440, avg: null, min: null, max: null, p95: null, pct_in_range: null, completeness: 0 },
  ], { days: 7, fromDay: '2026-12-14', toDay: '2026-12-20', periodS: 60, sensorType: 'water_flow' });

  assert.equal(summary.isEmpty, false);
  assert.equal(summary.avg, 0);
  assert.equal(summary.min, 0);
  assert.equal(summary.max, 0);
  assert.equal(summary.waterLitres, 0);
  assert.equal(summary.waterDays, 1);
  assert.equal(summary.daysWithData, 1);
  assert.equal(summary.totalDays, 7);
  assert.equal(summary.isLowCoverage, true);
});

test('periodSummary reports empty period cleanly without inventing zeros', () => {
  const summary = periodSummary([], { days: 30, fromDay: '2026-11-21', toDay: '2026-12-20', periodS: 60, sensorType: 'soil_moisture' });
  assert.equal(summary.isEmpty, true);
  assert.equal(summary.avg, null);
  assert.equal(summary.min, null);
  assert.equal(summary.max, null);
  assert.equal(summary.daysWithData, 0);
  assert.equal(summary.periodCompleteness, 0);
  assert.equal(summary.isLowCoverage, true);
});

test('periodSummary exposes sparse 2/90 days coverage beside sample in-range ratio', () => {
  const summary = periodSummary([
    { day: '2026-12-19', count: 86, expected_count: 1440, avg: 52, min: 45, max: 60, p95: 59, pct_in_range: 0.9, completeness: 86 / 1440 },
    { day: '2026-12-20', count: 86, expected_count: 1440, avg: 54, min: 46, max: 62, p95: 61, pct_in_range: 0.94, completeness: 86 / 1440, is_partial: true, computed_at: '2026-12-20T09:00:00Z' },
  ], { days: 90, periodS: 60, sensorType: 'soil_moisture' });

  assert.equal(summary.daysWithData, 2);
  assert.equal(summary.totalDays, 90);
  assert.equal(summary.isLowCoverage, true);
  assert.equal(summary.hasPartialToday, true);
  assert.ok(Math.abs(summary.inRangeRatio - 0.92) < 1e-6);
  assert.ok(summary.periodCompleteness < 0.01);
  assert.equal(summary.avg, 53);
  assert.equal(summary.min, 45);
  assert.equal(summary.max, 62);
});

test('dayDelta pairs partial today with full yesterday across month boundary', () => {
  const { current, yesterday, delta } = dayDelta([
    { day: '2026-11-30', avg: 25 },
    { day: '2026-12-01', avg: 27.5, is_partial: true },
  ], '2026-12-01');
  assert.equal(current?.is_partial, true);
  assert.equal(yesterday?.day, '2026-11-30');
  assert.equal(delta, 2.5);
});

test('buildMinuteTimeline builds full 1440-minute grid, inserts nulls for gaps, keeps zeros, and locks greenhouse timezone across midnight', () => {
  // 2026-12-20 16:55 ICT = 09:55 UTC; 2026-12-21 04:52 ICT = 21:52 UTC (gap 16:56–04:51 = 716 phút).
  const to = '2026-12-21T00:00:00.000Z'; // 07:00 ICT
  const timeline = buildMinuteTimeline({
    temperature: {
      timestamps: [
        '2026-12-20T09:54:00.000Z',
        '2026-12-20T09:55:00.000Z',
        '2026-12-20T21:52:00.000Z',
        '2026-12-20T21:53:00.000Z',
      ],
      values: [0, 26.5, 22.1, 22.3],
    },
  }, {
    sensorTypes: ['temperature'],
    hours: 24,
    to,
    timeZone: 'Asia/Ho_Chi_Minh',
  });

  assert.equal(timeline.points.length, 1440);
  const stats = timeline.stats.temperature;
  assert.equal(stats.presentCount, 4);
  assert.equal(stats.min, 0);
  assert.equal(stats.max, 26.5);

  const pBefore = timeline.points.find((p) => p.iso === '2026-12-20T09:55:00.000Z');
  const pZero = timeline.points.find((p) => p.iso === '2026-12-20T09:54:00.000Z');
  const pGap = timeline.points.find((p) => p.iso === '2026-12-20T15:00:00.000Z');
  const pAfter = timeline.points.find((p) => p.iso === '2026-12-20T21:52:00.000Z');
  assert.equal(pZero.temperature, 0);
  assert.equal(pBefore.time, '16:55');
  assert.equal(pGap.temperature, null);
  assert.equal(pAfter.time, '04:52');

  const bigGap = stats.gaps.find((g) => g.minutes === 716);
  assert.ok(bigGap, 'expected 716-minute gap between 16:55 and 04:52 ICT');
  assert.equal(formatGapDuration(bigGap.minutes), '11 giờ 56 phút');
  assert.match(formatInZone('2026-12-20T21:52:00.000Z', 'Asia/Ho_Chi_Minh'), /04:52/);
});

test('CSV exporters preserve Vietnamese UTF-8 BOM, neutralize formulas, and distinguish missing vs zero', () => {
  const daily = dailyCsv({
    greenhouse_id: 'gh01',
    sensor_type: 'water_flow',
    unit: 'L/phút',
    period_s: 60,
    stats: [
      { day: '2026-12-20', zone_id: 'z1', min: 0, avg: 0, max: 0, p95: 0, stddev: 0, count: 60, expected_count: 1440, pct_in_range: null, completeness: 60 / 1440, is_partial: true, computed_at: '2026-12-20T01:00:00Z' },
    ],
  }, '=SUM(A1)');
  assert.ok(daily.startsWith('\uFEFF'));
  assert.match(daily, /"'=SUM\(A1\)"/);
  assert.match(daily, /"Lít ước tính"/);

  const compare = compareZonesCsv([
    {
      zoneId: 'z1',
      summary: { avg: 51.2, min: 40, max: 60, daysWithData: 2, totalDays: 30, periodCompleteness: 0.05, inRangeRatio: 0.9, waterLitres: null },
    },
  ], { gh: 'gh01', sensorLabel: 'Độ ẩm đất', unit: '%', fromDay: '2026-11-21', toDay: '2026-12-20' });
  assert.ok(compare.startsWith('\uFEFF'));
  assert.match(compare, /"Số ngày có dữ liệu"/);

  const live = live24hCsv([
    { iso: '2026-12-20T09:54:00.000Z', label: '16:54 20/12', soil_moisture: 0 },
    { iso: '2026-12-20T09:55:00.000Z', label: '16:55 20/12', soil_moisture: null },
  ], { gh: 'gh01', zone: 'z1', sensorType: 'soil_moisture', sensorLabel: 'Độ ẩm đất', unit: '%', timeZone: 'Asia/Ho_Chi_Minh' });
  assert.match(live, /"0","Có dữ liệu"/);
  assert.match(live, /"","Thiếu dữ liệu"/);
});
