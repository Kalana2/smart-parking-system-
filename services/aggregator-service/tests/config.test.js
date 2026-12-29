'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const path = require('node:path');
const { loadConfig } = require('../src/config');

test('defaults are usable and frozen', () => {
  const c = loadConfig({});
  assert.equal(c.port, 3002);
  assert.equal(c.rabbit.queue, 'aggregator-service');
  assert.ok(Object.isFrozen(c.rabbit));
});

test('a bad number stops the start', () => {
  assert.throws(() => loadConfig({ GAP_TTL_SEC: '0' }), /GAP_TTL_SEC/);
  assert.throws(() => loadConfig({ PORT: 'x' }), /PORT/);
});

test('every number is held to its range', () => {
  const ranges = { PORT: [1, 65535], RABBITMQ_PORT: [1, 65535], RABBITMQ_PREFETCH: [1, 1000], GAP_TTL_SEC: [60, 604800], VEHICLE_TTL_SEC: [60, 604800], MAX_ALERTS: [1, 1000], MAX_VEHICLES: [1, 100000] };
  for (const [name, [min, max]] of Object.entries(ranges)) {
    for (const good of [min, max]) assert.doesNotThrow(() => loadConfig({ [name]: String(good) }), `${name}=${good}`);
    for (const bad of [min - 1, max + 1, '1.5', '-1', ' ', '5s', 'NaN', 'Infinity']) {
      assert.throws(() => loadConfig({ [name]: String(bad) }), new RegExp(name), `${name}=${bad}`);
    }
  }
});

test('the service exits at start on a bad number', () => {
  const run = spawnSync(process.execPath, [path.join(__dirname, '../src/index.js')], { env: { MAX_ALERTS: '0' }, encoding: 'utf8', timeout: 10000 });
  assert.equal(run.status, 1);
  assert.match(run.stdout, /MAX_ALERTS/);
});
