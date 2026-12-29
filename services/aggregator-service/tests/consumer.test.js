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

test('the size limit is exactly 64 KiB', () => {
  const padded = (size) => JSON.stringify(slot()).padEnd(size, ' '); // still valid JSON, so only the size can drop it
  assert.equal(run('slot.updated.v1', padded(64 * 1024)).result, 'applied');
  assert.equal(run('slot.updated.v1', padded(64 * 1024 + 1)).result, 'dropped');
});

test('each key is validated against its own schema, and a drop is logged without touching the state', () => {
  const events = { 'slot.updated.v1': slot(), 'dynamic.slot.detected.v1': gap(), 'vehicle.verified.v1': verified(), 'crash.detected.v1': crash() };
  for (const key of Object.keys(events)) {
    const others = Object.entries(events).filter(([other]) => other !== key).map(([, event]) => event);
    for (const body of [...others, 'null', '[]', '1', '""', '']) {
      const { result, logs, state } = run(key, body);
      assert.equal(result, 'dropped', `${key} ${JSON.stringify(body)}`);
      assert.equal(logs.length, 1);
      assert.equal(state.summary().updated_at, null);
    }
  }
});

test('a rejected event never puts its plate in the log', () => {
  const bodies = [
    verified({ plate_number: 'abc 1234' }), // breaks the pattern
    verified({ ABC1234: 1 }), // the plate as an unexpected property name
    verified({ timestamp: 'ABC1234' }),
    '{"plate_number":"ABC1234",', // not JSON: the parser's message quotes the input
    'ABC1234',
    JSON.stringify(verified()).padEnd(70000, ' '), // oversized
  ];
  for (const body of bodies) {
    const { result, logs } = run('vehicle.verified.v1', body);
    assert.equal(result, 'dropped');
    assert.doesNotMatch(JSON.stringify(logs), /abc ?1234/i);
  }
});
