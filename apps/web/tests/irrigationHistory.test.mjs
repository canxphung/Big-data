import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  MAX_SCHEDULE_MINUTES, durationText, historyParams, splitZone, waterText, zoneLabel, zoneOptions, zoneValue,
} from '../src/utils/irrigationHistory.js';

const catalog = JSON.parse(readFileSync(new URL('../../../packages/contracts/sensor_catalog.json', import.meta.url)));

test('zone choices cover every greenhouse and zone of the catalog topology', () => {
  const { greenhouses, zones_per_greenhouse: perGreenhouse } = catalog.topology;
  const options = zoneOptions(catalog.topology);
  assert.equal(options.length, greenhouses * perGreenhouse);
  assert.deepEqual(options[0], { value: 'gh01/z1', gh: 'gh01', zone: 'z1', label: 'gh01 / z1' });
  assert.equal(options.at(-1).value, `gh${String(greenhouses).padStart(2, '0')}/z${perGreenhouse}`);
  assert.deepEqual(zoneOptions(undefined), []);
});

test('zone value round-trips into the schedule payload fields', () => {
  assert.deepEqual(splitZone(zoneValue('gh02', 'z3')), { greenhouse_id: 'gh02', zone_id: 'z3' });
  assert.deepEqual(splitZone(''), { greenhouse_id: '', zone_id: '' });
  assert.equal(zoneLabel('gh02', 'z3'), 'gh02 / z3');
  assert.equal(zoneLabel(undefined, 'z3'), '—');
});

test('schedule duration limit matches the pump command contract', () => {
  const core = readFileSync(new URL('../../../services/core-operations/src/adapters/bigdata/pump_commands.py', import.meta.url), 'utf8');
  const maxSeconds = Number(core.match(/^MAX_DURATION_S = (\d+)/m)[1]);
  assert.equal(MAX_SCHEDULE_MINUTES * 60, maxSeconds);
});

test('history query only sends a zone together with its greenhouse', () => {
  assert.deepEqual(historyParams({ gh: 'gh01', zone: 'z2', days: 3, limit: 1 }), { days: 3, limit: 1, gh: 'gh01', zone: 'z2' });
  assert.deepEqual(historyParams({ zone: 'z2' }), { days: 7, limit: 50 });
});

test('water shows the measured litres, a lower bound, or no number at all', () => {
  assert.deepEqual(waterText({ water_liters: 40, water_complete: true, flow_coverage: 1 }), { text: '40 L', note: null });
  const partial = waterText({ water_liters: 20, water_complete: false, flow_coverage: 0.5 });
  assert.equal(partial.text, '≥ 20 L');
  assert.match(partial.note, /50%/);
  assert.equal(waterText({ water_liters: null }).text, '—');
  assert.equal(durationText({ duration_s: 300 }), '5 phút');
  assert.equal(durationText({ duration_s: null }), '—');
});
