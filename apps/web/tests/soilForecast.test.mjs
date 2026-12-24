import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { BIN_MS, buildInputs, forecastEnd, predictMoisture, zoneForecast } from '../src/utils/soilForecast.js';

const json = path => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
const catalog = json('../../../packages/contracts/sensor_catalog.json');
const model = json('../src/models/soilMoisture.json');
const end = Date.parse('2026-10-12T02:25:00Z');
const ctx = { gh: 'gh01', zone: 'z2', end, catalog, signal: new AbortController().signal };
const sensors = Object.fromEntries(catalog.sensors.map(s => [s.sensor_type, s]));

function readings({ gh, zone, sensorType: name, from, to, signal }) {
  assert.equal(gh, ctx.gh);
  assert.equal(zone, ctx.zone);
  assert.equal(signal, ctx.signal);
  assert.equal(+to, end);
  assert.equal(+from, end - BIN_MS * (model.context.includes(name) ? 1 : 7));
  const items = [];
  for (let t = +from; t < end; t += sensors[name].period_s * 1000) {
    const i = Math.floor((end - t - 1) / BIN_MS);
    const value = name === 'soil_moisture' ? 42 + i : name === 'water_flow' ? (i === 1 ? 8 : 0) :
      { temperature: 29, humidity: 70, soil_temperature: 25, soil_ec: 1.4, co2: 400, light: 3150 }[name];
    items.push({ event_time: new Date(t).toISOString(), message_id: String(t), value, source: 'simulator', quality: 'valid' });
  }
  return { items: items.reverse(), truncated: false };
}

test('Uses closed UTC intervals with ingestion delay, including midnight', () => {
  assert.equal(forecastEnd('2026-10-12T07:00:29.999+07:00'), Date.parse('2026-10-11T23:55Z'));
  assert.equal(forecastEnd('2026-10-12T07:00:30+07:00'), Date.parse('2026-10-12T00:00Z'));
});

test('The exported GBT reproduces a held-out Spark result at a JVM cosine split', () => {
  // gh01/z2, t = 09:25 local. Gold means and prediction from the 14-day simulator run.
  const bins = {
    soil_moisture: [50.576667, 50.75, 50.553333, 50.596667, 50.37, 50.29, 50.346667].map(mean => ({ mean })),
    water_flow: Array.from({ length: 7 }, () => ({ n: 150, on: 0 })),
  };
  [25.904667, 74.696667, 3068.366667, 550.466667, 25.723, 1.8706].forEach((mean, i) => {
    bins[model.context[i]] = [{ mean }];
  });
  const inputs = buildInputs(bins, model, end);
  assert.equal(inputs.soil_moisture_lag_15m, 50.596667);
  assert.equal(inputs.minutes_since_irrigation, 35);
  assert.ok(Math.abs(predictMoisture(model, inputs) - 50.02716722984249) < 1e-9);
});

test('Uses the exact per-zone windows and does not include duplicates or future readings', async () => {
  const clean = await zoneForecast(ctx, model, readings);
  assert.equal(clean.status, 'ok');
  assert.equal(clean.target, end + 1800000);
  assert.deepEqual(clean.history, [48, 47, 46, 45, 44, 43, 42]);
  assert.ok(Number.isFinite(clean.predicted));
  const dirty = await zoneForecast(ctx, model, p => {
    const r = readings(p);
    r.items.push({ ...r.items[0], value: 99 }, { ...r.items[0], message_id: 'future', event_time: new Date(end).toISOString(), value: 99 });
    return r;
  });
  assert.deepEqual(dirty, clean);
});

test('Refuses to predict from missing bins, replayed data, invalid rows or partial pages', async () => {
  for (const change of [
    r => r.items.splice(90, 30),
    r => { r.items[0].source = 'replay'; },
    r => r.items.slice(0, 10).forEach(row => { row.quality = 'invalid'; }),
    r => { r.truncated = true; },
  ]) {
    const result = await zoneForecast(ctx, model, p => {
      const r = readings(p);
      if (p.sensorType === 'soil_moisture') change(r);
      return r;
    });
    assert.deepEqual(result, { status: 'insufficient', missing: [sensors.soil_moisture.label] });
  }
});

test('Does not silently replace errors or incompatible data with persistence', async () => {
  assert.equal(predictMoisture(model, { soil_moisture: 45 }), null);
  assert.equal((await zoneForecast(ctx, { ...model, catalog: 'unknown' }, readings)).status, 'incompatible');
  await assert.rejects(zoneForecast(ctx, model, async () => { throw new Error('offline'); }), /offline/);
});

test('Flow features count samples, ignore the oldest bin for the fraction and use the latest irrigation', () => {
  const bins = {
    soil_moisture: Array(7).fill({ mean: 42 }),
    water_flow: [150, 0, 0, 0, 75, 74, 0].map(on => ({ on, n: 150 })),
  };
  for (const sensor of model.context) bins[sensor] = [{ mean: 1 }];
  const inputs = buildInputs(bins, model, end);
  assert.equal(inputs.pump_fraction_30m, 149 / 900);
  assert.equal(inputs.pump_fraction_5m, 0);
  assert.equal(inputs.minutes_since_irrigation, 10);
});
