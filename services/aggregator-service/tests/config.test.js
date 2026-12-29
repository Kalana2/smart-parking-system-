'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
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

test('the whole default configuration', () => {
  const { rabbit: { password, ...rabbit }, ...rest } = loadConfig({});
  assert.ok(password.length > 0); // the value itself is not repeated here
  assert.deepEqual({ ...rest, rabbit }, {
    port: 3002,
    rabbit: {
      host: 'rabbitmq', port: 5672, user: 'parking_admin', exchange: 'events', queue: 'aggregator-service', prefetch: 50,
    },
    schemaDir: '/app/shared/events',
    gapTtlSec: 21600,
    vehicleTtlSec: 3600,
    maxAlerts: 50,
    maxVehicles: 5000,
    allowedHosts: ['localhost', '127.0.0.1', '[::1]', 'aggregator-service'],
  });
});

test('every variable reaches its own setting', () => {
  const generated = randomUUID();
  const env = {
    PORT: '1001',
    RABBITMQ_HOST: 'broker',
    RABBITMQ_PORT: '1002',
    RABBITMQ_USER: 'someone',
    RABBITMQ_EXCHANGE: 'ex',
    RABBITMQ_QUEUE: 'qu',
    RABBITMQ_PREFETCH: '3',
    EVENT_SCHEMA_DIR: '/schemas',
    GAP_TTL_SEC: '61',
    VEHICLE_TTL_SEC: '62',
    MAX_ALERTS: '4',
    MAX_VEHICLES: '5',
    ALLOWED_HOSTS: ' Parking.Example , OTHER ,',
  };
  env.RABBITMQ_PASSWORD = generated;
  const { rabbit: { password, ...rabbit }, ...rest } = loadConfig(env);
  assert.equal(password, generated);
  assert.deepEqual({ ...rest, rabbit }, {
    port: 1001,
    rabbit: {
      host: 'broker', port: 1002, user: 'someone', exchange: 'ex', queue: 'qu', prefetch: 3,
    },
    schemaDir: '/schemas',
    gapTtlSec: 61,
    vehicleTtlSec: 62,
    maxAlerts: 4,
    maxVehicles: 5,
    allowedHosts: ['parking.example', 'other'],
  });
});
