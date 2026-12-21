import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { waterAdvice, dryZones, pumpModeText, usable } from '../src/utils/irrigation.js';
import { correlate, dailyCsv, dayDelta, number, observedLitres, stability, trend, waterSummary } from '../src/utils/analytics.js';

const catalog = JSON.parse(readFileSync(new URL('../../../packages/contracts/sensor_catalog.json', import.meta.url)));
const sensors = Object.fromEntries(catalog.sensors.map(s => [s.sensor_type, s]));
const point = value => ({ value, is_stale: false, quality: 'valid', source: 'simulator' });
const min = sensors.soil_moisture.status_rule.normal_min;
const low = sensors.water_level.status_rule.normal_min;
const readings = { soil_moisture: point(min - 2), water_level: point(low + 1), water_flow: point(0) };

test('pump mode text follows the API mode and its contract enum', () => {
  const api = readFileSync(new URL('../../../packages/contracts/openapi/bigdata-api.yaml', import.meta.url), 'utf8');
  const block = api.slice(api.indexOf('  /bigdata/zones/{gh}/{zone}/pump:\n'), api.indexOf('  /bigdata/zones/{gh}/{zone}/pump/{action}:\n'));
  const modes = block.match(/^ +mode:\n(?: +.*\n)*? +enum: \[([^\]]*)\]/m)[1].split(',').map(m => m.trim());
  assert.deepEqual(modes, ['core', 'local']);
  for (const mode of modes) assert.ok(pumpModeText({ mode, state: 'off', control: null }), mode);
  assert.match(pumpModeText({ mode: 'local' }), /^Tự tưới tại chỗ/);
  assert.match(pumpModeText({ mode: 'core' }), /^Do core điều khiển/);
  assert.equal(pumpModeText({ state: 'off' }), null); // API cũ chưa có mode: không đoán
  assert.equal(pumpModeText(undefined), null);
});

test('only fresh measurements enter the dry-zone ranking; thresholds come from catalog', () => {
  const sample = [point(min - 1), point(min), point(min - 3), { ...point(0), is_stale: true },
    { ...point(0), source: 'replay' }, null, point(NaN), { ...point(0), quality: 'invalid' }];
  const zones = sample.map((_, i) => ({ zone_id: 'z' + i }));
  const latest = Object.fromEntries(sample.map((s, i) => ['gh01/z' + i, { readings: { soil_moisture: s } }]));
  const rank = dryZones([{ greenhouse_id: 'gh01', zones }], latest, sensors);
  assert.deepEqual(rank.rows.map(r => r.zone), ['z2', 'z0']);
  assert.equal(rank.skipped, 5);
  assert.equal(usable(point(0)), true);
});

test('suggestions respect the pump, control ownership, tank, replay and incomplete alerts', () => {
  const off = { state: 'off' };
  assert.match(waterAdvice(readings, sensors, [], off), /Đề xuất tưới/);
  for (const [changes, alerts, pump] of [
    [{}, null, off], [{}, [{ rule: 'leak' }], off], [{}, [], null], [{}, [], { state: 'on' }],
    [{}, [], { ...off, control: { actor: 'user' } }], [{ water_level: point(low - 1) }, [], off],
    [{ soil_moisture: { ...point(0), source: 'replay' } }, [], off],
    [{ water_level: { ...point(95), source: 'replay' } }, [], off],
    [{ water_flow: { ...point(0), source: 'replay' } }, [], off],
    [{ soil_moisture: point(min) }, [], off], [{ water_flow: point(30) }, [], off],
    [{ water_flow: null }, [], off], [{ water_level: { ...point(96), is_stale: true } }, [], off],
  ]) assert.doesNotMatch(waterAdvice({ ...readings, ...changes }, sensors, alerts, pump), /Đề xuất tưới/);
});

test('correlation aligns by UTC window, ignoring missing, repeated constant and null data', () => {
  const samples = values => values.map((avg, i) => ({ window_start: new Date(60000 * i).toISOString(), avg }));
  const a = samples([10, null, 20, 30, 11]);
  assert.deepEqual(correlate(a, samples([3, 999, 2, 1]).reverse()), { r: -1, n: 3 });
  assert.equal(correlate(a, samples([42, 42, 42, 42])).r, null);
  assert.equal(correlate(a, samples([1, 2, 3])).r, null);
});

test('volume counts observed seconds only, distinguishing zero from unavailable', () => {
  assert.equal(number(-0.001), '-0,001');
  assert.equal(number(-0), '0');
  assert.equal(observedLitres({ count: 30, avg: 2.5 }, 2), 2.5);
  assert.deepEqual(waterSummary([{ count: 0, avg: null }], 2), { litres: null, days: 0 });
  assert.deepEqual(waterSummary([{ count: 4, avg: 0 }, { count: 3, avg: null }], 2), { litres: 0, days: 1 });
});

test('in-range score weights days by sample count and ignores unclassified readings', () => {
  assert.equal(stability([{ pct_in_range: 0, count: 30 }, { pct_in_range: 1, count: 10 },
    { pct_in_range: null, count: 800 }]), 0.25);
  assert.equal(stability([]), null);
});

test('day comparison requires the exact previous calendar date, including across a year boundary', () => {
  const rows = [{ day: '2026-01-01', avg: 0 }, { day: '2025-12-31', avg: 7 }];
  assert.equal(dayDelta(rows, '2026-01-01').delta, -7);
  assert.equal(dayDelta(rows, '2026-01-02').delta, null);
  assert.equal(dayDelta([rows[0], { day: '2025-12-30', avg: 15 }], '2026-01-01').delta, null);
});

test('trend uses newest-first raw and weighted aggregate series', () => {
  assert.equal(trend([{ value: 3 }, { value: 1 }], true), 2);
  assert.equal(trend([{ value: 100, quality: 'invalid' }, { value: 3 }, { value: 1 }], true), 2);
  assert.equal(trend([{ value: 1 }], true), null);
  const rows = Array.from({ length: 20 }, () => ({ avg: 0, count: 1 }));
  rows[0] = { avg: 20, count: 3 };
  assert.equal(trend(rows, false), 15);
});

test('CSV handles Excel encoding, quotes, formulas, null and numeric zero', () => {
  const csv = dailyCsv({ stats: [{ min: -1, avg: 0, count: 1, day: '2026-12-12' }] }, '=SUM(1,2)"');
  assert.ok(csv.startsWith('\uFEFF'));
  assert.ok(csv.includes(`"'=SUM(1,2)"""`));
  assert.ok(csv.includes('"-1","0",""'));
  assert.equal(csv.split('\r\n').length, 3);
});
