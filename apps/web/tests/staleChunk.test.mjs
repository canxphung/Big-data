import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  RELOAD_GUARD_MS, RELOAD_KEY, installStaleChunkReload, isChunkLoadError, reloadOnce,
} from '../src/utils/staleChunk.js';

function memoryStorage(initial = {}) {
  const data = { ...initial };
  return {
    data,
    getItem: (key) => (key in data ? data[key] : null),
    setItem: (key, value) => { data[key] = String(value); },
  };
}

test('dynamic import failures from each browser count as stale chunks', () => {
  const url = 'https://example.test/assets/IrrigationAnalytics-CJhEI3tg.js';
  assert.ok(isChunkLoadError(new TypeError(`Failed to fetch dynamically imported module: ${url}`)));
  assert.ok(isChunkLoadError(new TypeError(`error loading dynamically imported module: ${url}`)));
  assert.ok(isChunkLoadError(new TypeError('Importing a module script failed.')));
  assert.ok(isChunkLoadError(new Error('Unable to preload CSS for /assets/index-abc.css')));
  assert.ok(isChunkLoadError('Failed to fetch dynamically imported module: x'));
  assert.equal(isChunkLoadError(new Error('Cannot read properties of undefined')), false);
  assert.equal(isChunkLoadError({ status: 404, statusText: 'Not Found' }), false);
  assert.equal(isChunkLoadError(null), false);
});

test('reload happens once, then waits out the guard window', () => {
  const storage = memoryStorage();
  let reloads = 0;
  const reload = () => { reloads += 1; };

  assert.equal(reloadOnce({ storage, now: 100_000, reload }), true);
  assert.equal(storage.data[RELOAD_KEY], '100000');
  assert.equal(reloadOnce({ storage, now: 100_000 + RELOAD_GUARD_MS - 1, reload }), false);
  assert.equal(reloads, 1);
  // Lần deploy sau (hết khoảng chặn) vẫn được tự reload.
  assert.equal(reloadOnce({ storage, now: 100_000 + RELOAD_GUARD_MS, reload }), true);
  assert.equal(reloads, 2);
});

test('no reload when the guard cannot be stored', () => {
  let reloads = 0;
  const reload = () => { reloads += 1; };
  const broken = { getItem: () => { throw new Error('denied'); }, setItem: () => { throw new Error('denied'); } };

  assert.equal(reloadOnce({ storage: broken, now: 1, reload }), false);
  assert.equal(reloadOnce({ storage: null, now: 1, reload }), false);
  assert.equal(reloads, 0);
});

test('vite:preloadError triggers the guarded reload without swallowing the error', () => {
  const listeners = {};
  let reloads = 0;
  const win = {
    addEventListener: (name, fn) => { listeners[name] = fn; },
    sessionStorage: memoryStorage(),
    location: { reload: () => { reloads += 1; } },
  };
  installStaleChunkReload(win);

  let prevented = false;
  const event = { preventDefault: () => { prevented = true; } };
  listeners['vite:preloadError'](event);
  listeners['vite:preloadError'](event);
  assert.equal(reloads, 1);
  assert.equal(prevented, false);
});

test('nginx 404s missing build assets and never caches index.html', () => {
  const conf = readFileSync(new URL('../nginx.conf', import.meta.url), 'utf8');
  const block = (selector) => {
    const start = conf.indexOf(`location ${selector} {`);
    assert.notEqual(start, -1, `missing location ${selector}`);
    return conf.slice(start, conf.indexOf('}', start));
  };

  const assets = block('/assets/');
  assert.match(assets, /try_files \$uri =404;/);
  assert.doesNotMatch(assets, /index\.html/);
  assert.match(assets, /immutable/);
  assert.match(block('= /index.html'), /Cache-Control "no-cache"/);
});
