import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { MOISTURE_KEYS, parseMoistureThresholds, thresholdDraft } from '../src/utils/autoIrrigation.js';
import { CORE_WRITE_ROLES, canWriteCore } from '../src/utils/roles.js';

test('threshold draft keeps strings so an emptied field is not NaN', () => {
  assert.deepEqual(thresholdDraft({ critical: 20, low: 30.5, optimal: 50 }), { critical: '20', low: '30.5', optimal: '50' });
  assert.deepEqual(thresholdDraft(null), { critical: '', low: '', optimal: '' });
});

test('valid thresholds become numbers', () => {
  assert.deepEqual(parseMoistureThresholds({ critical: '20', low: ' 30.5 ', optimal: '50' }), { value: { critical: 20, low: 30.5, optimal: 50 } });
  assert.deepEqual(parseMoistureThresholds({ critical: 0, low: 50, optimal: 100 }), { value: { critical: 0, low: 50, optimal: 100 } });
});

test('invalid thresholds give a message naming the problem, like the backend', () => {
  const cases = [
    [{ critical: '', low: '30', optimal: '50' }, /Nguy cấp/],
    [{ critical: '20', low: 'abc', optimal: '50' }, /Thấp/],
    [{ critical: '20', low: '30', optimal: '101' }, /Tối ưu.*0 đến 100/],
    [{ critical: '-1', low: '30', optimal: '50' }, /0 đến 100/],
    [{ critical: '30', low: '30', optimal: '50' }, /Nguy cấp < Thấp < Tối ưu/],
    [{ critical: '20', low: '60', optimal: '50' }, /Nguy cấp < Thấp < Tối ưu/],
    [undefined, /Nguy cấp/],
  ];
  for (const [draft, message] of cases) {
    const result = parseMoistureThresholds(draft);
    assert.equal(result.value, undefined, JSON.stringify(draft));
    assert.match(result.error, message);
  }
});

test('the web shows the auto-irrigation controls to the roles the gateway lets write', () => {
  const roles = (...names) => (role) => names.includes(role);
  assert.equal(canWriteCore(roles('admin')), true);
  assert.equal(canWriteCore(roles('manager')), true);
  assert.equal(canWriteCore(roles('user')), false);
  assert.equal(canWriteCore(roles()), false);
  assert.equal(canWriteCore(undefined), false);

  const gatewayConfig = readFileSync(new URL('../../../services/api-gateway/internal/config/config.go', import.meta.url), 'utf8');
  const [, defaults] = gatewayConfig.match(/SetDefault\("auth\.coreWriteRoles", "([^"]+)"\)/);
  assert.deepEqual([...CORE_WRITE_ROLES].sort(), defaults.split(',').map((role) => role.trim()).sort());
});

test('the backend checks the same threshold keys', () => {
  const backend = readFileSync(new URL('../../../services/core-operations/src/core/control/irrigation/decision_maker.py', import.meta.url), 'utf8');
  const [, keys] = backend.match(/MOISTURE_KEYS = \(([^)]+)\)/);
  assert.deepEqual(keys.split(',').map((key) => key.trim().replace(/"/g, '')).filter(Boolean), MOISTURE_KEYS);
});
