import assert from 'node:assert/strict';
import test from 'node:test';
import {
  buildZoneOptions,
  connectionStatusMeta,
  formatGreenhouseHeading,
  formatZoneShortLabel,
  isStaleEdit,
  resolveConnectionStatus,
  withExpectedRevision,
} from '../src/utils/greenhouseHelpers.js';

test('resolveConnectionStatus distinguishes online, waiting, stale, and paused', () => {
  assert.equal(resolveConnectionStatus({ zone_id: 'z5', last_seen: null, is_stale: true, paused: false }), 'waiting');
  assert.equal(resolveConnectionStatus({ zone_id: 'z1', last_seen: '2026-12-23T15:00:00Z', is_stale: false, paused: false }), 'online');
  assert.equal(resolveConnectionStatus({ zone_id: 'z2', last_seen: '2026-12-23T14:00:00Z', is_stale: true, paused: false }), 'stale');
  assert.equal(resolveConnectionStatus({ zone_id: 'z3', last_seen: '2026-12-23T15:00:00Z', is_stale: false, paused: true }), 'paused');
  assert.equal(resolveConnectionStatus({ connection_status: 'waiting' }), 'waiting');

  assert.equal(connectionStatusMeta('waiting').label, 'Chờ kết nối');
  assert.equal(connectionStatusMeta('paused').label, 'Tạm ngừng');
  assert.equal(connectionStatusMeta('online').label, 'Trực tuyến');
  assert.equal(connectionStatusMeta('stale').label, 'Mất tín hiệu');
});

test('format labels and buildZoneOptions include newly registered and paused zones', () => {
  assert.equal(formatGreenhouseHeading({ greenhouse_id: 'gh01' }), 'Nhà kính gh01');
  assert.equal(formatGreenhouseHeading({ greenhouse_id: 'gh04', name: 'Dưa lưới' }), 'gh04 · Dưa lưới');
  assert.equal(formatZoneShortLabel({ zone_id: 'z5', name: 'Vườn cà chua' }), 'Zone z5 · Vườn cà chua');

  const options = buildZoneOptions([
    {
      greenhouse_id: 'gh01',
      zones: [
        { zone_id: 'z5', name: 'Vườn cà chua', crop_type: 'Cà chua', paused: false },
        { zone_id: 'z2', name: 'Dưa leo', paused: true },
      ],
    },
  ], { greenhouses: 3, zones_per_greenhouse: 4 });
  assert.equal(options.length, 2);
  assert.equal(options[0].label, 'gh01 / z5 — Vườn cà chua');
  assert.equal(options[1].label, 'gh01 / z2 — Dưa leo (tạm ngừng)');

  const fallback = buildZoneOptions([], { greenhouses: 1, zones_per_greenhouse: 2 });
  assert.deepEqual(fallback.map((o) => o.value), ['gh01/z1', 'gh01/z2']);
});

test('withExpectedRevision sends the revision seen when the form opened, only if the server gave one', () => {
  const payload = { name: 'Vườn mới' };
  assert.deepEqual(withExpectedRevision(payload, { zone_id: 'z5', revision: 3 }), { name: 'Vườn mới', expected_revision: 3 });
  assert.deepEqual(withExpectedRevision(payload, { zone_id: 'z1', revision: 0 }), { name: 'Vườn mới', expected_revision: 0 });
  assert.deepEqual(withExpectedRevision(payload, { zone_id: 'z1' }), { name: 'Vườn mới' });
  assert.deepEqual(withExpectedRevision(payload, null), { name: 'Vườn mới' });
  assert.deepEqual(payload, { name: 'Vườn mới' }, 'payload gốc không bị sửa');

  assert.equal(isStaleEdit({ response: { status: 409 } }), true);
  assert.equal(isStaleEdit({ response: { status: 400 } }), false);
  assert.equal(isStaleEdit(new Error('network')), false);
});
