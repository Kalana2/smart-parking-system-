'use strict';

// Defences against a publisher that can write anything valid to the broker (security review, 2026-12-29).
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { processDelivery } = require('../src/messaging/consumer');
const { createValidators } = require('../src/messaging/schemas');
const { createState } = require('../src/services/state');
const { slot, gap, verified, crash } = require('./helpers');

const validators = createValidators(path.join(__dirname, '../../../shared/events'));
const NOW = Date.parse('2026-12-29T10:00:00Z');
const send = (state, routingKey, event) => processDelivery({
  content: Buffer.from(JSON.stringify(event)), routingKey, validators, state, log: () => {},
});
const id = (n) => `00000000-0000-4000-8000-0000000003${String(n).padStart(2, '0')}`;

test('ids longer than 50 characters (the database column width) are dropped, in every event', () => {
  const long = 'x'.repeat(51);
  const s = createState({ now: () => NOW });
  assert.equal(send(s, 'slot.updated.v1', slot({ slot_id: long })), 'dropped');
  assert.equal(send(s, 'slot.updated.v1', slot({ camera_id: long })), 'dropped');
  assert.equal(send(s, 'dynamic.slot.detected.v1', gap({ camera_id: long })), 'dropped');
  assert.equal(send(s, 'dynamic.slot.detected.v1', gap({ slot_id: long })), 'dropped');
  assert.equal(send(s, 'vehicle.verified.v1', verified({ camera_id: long })), 'dropped');
  assert.equal(send(s, 'crash.detected.v1', crash({ camera_id: long })), 'dropped');
  const snap = { event_id: id(1), timestamp: '2026-12-29T10:00:00Z', slots: [{ slot_id: 'A1', status: 'occupied', camera_id: long, updated: '2026-12-29T09:00:00Z' }] };
  assert.equal(send(s, 'slot.snapshot.v1', snap), 'dropped');
  assert.equal(send(s, 'slot.updated.v1', slot({ slot_id: 'x'.repeat(50) })), 'applied');
});

test('an event dated more than five minutes ahead is ignored and cannot freeze a slot', () => {
  const s = createState({ now: () => NOW });
  s.apply('slot.updated.v1', slot({ event_id: id(1), status: 'free', timestamp: '9999-12-31T23:59:59Z' }));
  s.apply('slot.updated.v1', slot({ event_id: id(2), status: 'occupied', timestamp: '2026-12-29T09:59:00Z' }));
  assert.equal(s.slots()[0].status, 'occupied');
  s.apply('slot.updated.v1', slot({ event_id: id(3), status: 'free', timestamp: '2026-12-29T10:04:59Z' })); // within the skew
  assert.equal(s.slots()[0].status, 'free');
});

test('future crashes cannot fill the list and hide a real one', () => {
  const s = createState({ now: () => NOW, maxAlerts: 3 });
  for (let n = 1; n <= 3; n += 1) s.apply('crash.detected.v1', crash({ event_id: id(n), timestamp: '9999-12-31T23:59:59Z' }));
  s.apply('crash.detected.v1', crash({ event_id: id(9) }));
  assert.deepEqual(s.crashes().map((c) => c.event_id), [id(9)]);
});

test('a future gap or future snapshot changes nothing', () => {
  const s = createState({ now: () => NOW });
  s.apply('slot.updated.v1', slot());
  s.apply('slot.snapshot.v1', { event_id: id(1), timestamp: '9999-12-31T23:59:59Z', slots: [] });
  assert.equal(s.slots().length, 1);
  s.apply('dynamic.slot.detected.v1', gap({ timestamp: '9999-12-31T23:59:59Z' }));
  assert.equal(s.gaps().length, 0);
});

test('a snapshot entry dated in the future is skipped, the rest applies', () => {
  const s = createState({ now: () => NOW });
  s.apply('slot.snapshot.v1', {
    event_id: id(1),
    timestamp: '2026-12-29T10:00:00Z',
    slots: [
      { slot_id: 'A1', status: 'occupied', camera_id: 'cam1', updated: '9999-12-31T23:59:59Z' },
      { slot_id: 'A2', status: 'free', camera_id: null, updated: '1970-01-01T00:00:00Z' },
    ],
  });
  assert.deepEqual(s.slots().map((x) => x.slot_id), ['A2']);
});

test('the number of slots and of gaps is capped', () => {
  const s = createState({ now: () => NOW, maxSlots: 3, maxGaps: 2 });
  for (let n = 0; n < 5; n += 1) {
    s.apply('slot.updated.v1', slot({ event_id: id(n), slot_id: `S${n}` }));
    s.apply('dynamic.slot.detected.v1', gap({ event_id: id(n + 10), slot_id: `g${n}` }));
  }
  assert.deepEqual(s.slots().map((x) => x.slot_id), ['S0', 'S1', 'S2']); // known slots keep updating; new ones wait for room
  assert.equal(s.gaps().length, 2);
});

test('a time longer than 40 characters is dropped (a fraction can be thousands of digits long)', () => {
  const s = createState({ now: () => NOW });
  const long = `2026-12-29T09:00:00.${'1'.repeat(30)}Z`;
  assert.equal(send(s, 'slot.updated.v1', slot({ timestamp: long })), 'dropped');
  assert.equal(send(s, 'dynamic.slot.detected.v1', gap({ stable_since: long })), 'dropped');
  const snap = { event_id: id(1), timestamp: '2026-12-29T10:00:00Z', slots: [{ slot_id: 'A1', status: 'free', camera_id: null, updated: long }] };
  assert.equal(send(s, 'slot.snapshot.v1', snap), 'dropped');
  assert.equal(send(s, 'slot.updated.v1', slot({ timestamp: '2026-12-29T09:00:00.123456+00:00' })), 'applied'); // what Python sends
});

test('ghost slots filling the cap cannot keep out the slots a snapshot lists', () => {
  const s = createState({ now: () => NOW, maxSlots: 3 });
  for (let n = 0; n < 3; n += 1) s.apply('slot.updated.v1', slot({ event_id: id(n), slot_id: `ghost${n}`, timestamp: '2026-12-29T10:04:59Z' }));
  s.apply('slot.snapshot.v1', {
    event_id: id(20),
    timestamp: '2026-12-29T10:00:00Z',
    slots: [{ slot_id: 'A1', status: 'free', camera_id: null, updated: '1970-01-01T00:00:00Z' }],
  });
  assert.ok(s.slots().some((x) => x.slot_id === 'A1'));
});
