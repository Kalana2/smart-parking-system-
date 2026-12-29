'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { processDelivery } = require('../src/messaging/consumer');
const { createValidators } = require('../src/messaging/schemas');
const { createState } = require('../src/services/state');
const { slot, gap, verified, crash } = require('./helpers');

const validators = createValidators(path.join(__dirname, '../../../shared/events'));
const run = (routingKey, body, state = createState()) => {
  const logs = [];
  const content = Buffer.isBuffer(body) ? body : Buffer.from(typeof body === 'string' ? body : JSON.stringify(body));
  const result = processDelivery({ content, routingKey, validators, state, log: (...a) => logs.push(a) });
  return { result, logs, state };
};

test('each shared schema accepts its sample event', () => {
  for (const [key, event] of [['slot.updated.v1', slot()], ['dynamic.slot.detected.v1', gap()], ['vehicle.verified.v1', verified()], ['crash.detected.v1', crash()]]) {
    assert.equal(run(key, event).result, 'applied', key);
  }
});

test('an event that breaks its schema is dropped and leaves the state alone', () => {
  const { result, logs, state } = run('slot.updated.v1', slot({ status: 'maybe' }));
  assert.equal(result, 'dropped');
  assert.equal(state.slots().length, 0);
  assert.equal(logs.length, 1);
});

test('not JSON, oversized, or an unexpected key is dropped', () => {
  assert.equal(run('slot.updated.v1', '{nope').result, 'dropped');
  assert.equal(run('slot.updated.v1', Buffer.alloc(70 * 1024, 32)).result, 'dropped');
  assert.equal(run('plate.detected.v1', slot()).result, 'dropped');
});
