'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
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
