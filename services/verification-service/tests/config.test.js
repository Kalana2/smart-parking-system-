const test = require('node:test');
const assert = require('node:assert/strict');
const { loadConfig } = require('../src/config');

test('defaults match the compose file', () => {
  const c = loadConfig({});
  assert.equal(c.port, 3001);
  assert.equal(c.rabbit.queue, 'verification-service');
  assert.equal(c.rabbit.consumeKey, 'plate.detected.v1');
  assert.equal(c.rabbit.publishKey, 'vehicle.verified.v1');
  assert.equal(c.postgres.database, 'smart_parking');
  assert.equal(c.resultTtlSec, 60);
  assert.ok(c.allowedHosts.includes('localhost') && c.allowedHosts.includes('verification-service'));
  assert.equal(c.rabbit.prefetch, 1); // one at a time: results for a vehicle must come out in order, once
});

test('values come from the environment', () => {
  const c = loadConfig({ PORT: '4000', POSTGRES_HOST: 'db', RESULT_TTL_SEC: '5' });
  assert.deepEqual([c.port, c.postgres.host, c.resultTtlSec], [4000, 'db', 5]);
});

test('nonsense is refused at start, not later', () => {
  for (const env of [{ PORT: 'abc' }, { PORT: '0' }, { PORT: '70000' }, { RESULT_TTL_SEC: '-1' }, { RABBITMQ_PREFETCH: '0' }]) {
    assert.throws(() => loadConfig(env), /must be/, JSON.stringify(env));
  }
});

test('the config cannot be changed afterwards', () => {
  const c = loadConfig({});
  assert.throws(() => { 'use strict'; c.port = 1; });
});
