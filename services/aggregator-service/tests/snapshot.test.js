'use strict';

// slot.snapshot.v1: the slot service's periodic list of every slot, so slots that never changed are still known.
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { processDelivery } = require('../src/messaging/consumer');
const { createValidators } = require('../src/messaging/schemas');
const { createState } = require('../src/services/state');
const { slot } = require('./helpers');

const validators = createValidators(path.join(__dirname, '../../../shared/events'));
const send = (state, routingKey, event) => processDelivery({
  content: Buffer.from(JSON.stringify(event)), routingKey, validators, state, log: () => {},
});
const NEVER = '1970-01-01T00:00:00Z';
const snapshot = (slots, timestamp = '2026-12-29T10:05:00Z') => ({ event_id: '00000000-0000-4000-8000-000000000099', timestamp, slots });
const entry = (slot_id, status = 'free', camera_id = null, updated = NEVER) => ({
  slot_id, status, camera_id, updated,
});

test('one snapshot gives an empty aggregator the whole lot', () => {
  const s = createState();
  assert.equal(send(s, 'slot.snapshot.v1', snapshot([entry('A1', 'occupied', 'cam1', '2026-12-29T09:00:00Z'), entry('A2'), entry('A3')])), 'applied');
  assert.deepEqual(s.summary().slots, { total: 3, occupied: 1, free: 2, by_camera: { cam1: 1 } });
  assert.deepEqual(s.slots().map((x) => [x.slot_id, x.status, x.camera_id]), [['A1', 'occupied', 'cam1'], ['A2', 'free', null], ['A3', 'free', null]]);
});

test('a change sent after the snapshot was taken still applies, whichever arrives first', () => {
  for (const order of ['change first', 'snapshot first']) {
    const s = createState();
    const snap = snapshot([entry('A1', 'free', null, '2026-12-29T09:00:00Z')], '2026-12-29T10:05:00Z');
    const change = slot({ status: 'occupied', timestamp: '2026-12-29T10:04:59Z' }); // newer than A1's last change
    if (order === 'change first') send(s, 'slot.updated.v1', change);
    send(s, 'slot.snapshot.v1', snap);
    if (order === 'snapshot first') send(s, 'slot.updated.v1', change);
    assert.equal(s.slots()[0].status, 'occupied', order);
  }
});

test('a slot removed from the map while free disappears', () => {
  const s = createState();
  send(s, 'slot.snapshot.v1', snapshot([entry('A1'), entry('A2')], '2026-12-29T10:00:00Z'));
  send(s, 'slot.snapshot.v1', snapshot([entry('A1')], '2026-12-29T10:01:00Z'));
  assert.deepEqual(s.slots().map((x) => x.slot_id), ['A1']);
});

test('an older snapshot does not remove a slot heard of after it was taken', () => {
  const s = createState();
  send(s, 'slot.updated.v1', slot({ slot_id: 'NEW', timestamp: '2026-12-29T10:02:00Z' }));
  send(s, 'slot.snapshot.v1', snapshot([entry('A1')], '2026-12-29T10:01:00Z'));
  assert.deepEqual(s.slots().map((x) => x.slot_id), ['A1', 'NEW']);
});

test('a snapshot that changes nothing does not move updated_at', () => {
  let clock = Date.parse('2026-12-29T10:00:00Z');
  const s = createState({ now: () => clock });
  send(s, 'slot.snapshot.v1', snapshot([entry('A1')], '2026-12-29T10:00:00Z'));
  const first = s.summary().updated_at;
  assert.equal(first, '2026-12-29T10:00:00.000Z');
  clock += 60000;
  send(s, 'slot.snapshot.v1', snapshot([entry('A1')], '2026-12-29T10:01:00Z'));
  assert.equal(s.summary().updated_at, first);
});

test('a full snapshot of 500 slots with the longest ids is accepted; a bigger body is not', () => {
  const s = createState();
  const big = snapshot(Array.from({ length: 500 }, (_, i) => entry(String(i).padEnd(50, 'x'), 'occupied', 'c'.repeat(50), '2026-12-29T09:00:00.123456+00:00')));
  assert.ok(Buffer.byteLength(JSON.stringify(big)) > 64 * 1024, 'the test must exceed the ordinary limit');
  assert.equal(send(s, 'slot.snapshot.v1', big), 'applied');
  assert.equal(s.summary().slots.total, 500);
  const content = Buffer.from(JSON.stringify(big).padEnd(256 * 1024 + 1, ' ')); // valid JSON: only the size can reject it
  assert.equal(processDelivery({ content, routingKey: 'slot.snapshot.v1', validators, state: s, log: () => {} }), 'dropped');
});

test('a snapshot that breaks its schema changes nothing', () => {
  const s = createState();
  assert.equal(send(s, 'slot.snapshot.v1', snapshot([{ slot_id: 'A1', status: 'free' }])), 'dropped');
  assert.equal(s.slots().length, 0);
});

test('the schema refuses a free slot with a camera, or an occupied one without', () => {
  const s = createState();
  assert.equal(send(s, 'slot.snapshot.v1', snapshot([entry('A1', 'free', 'cam1')])), 'dropped');
  assert.equal(send(s, 'slot.snapshot.v1', snapshot([entry('A1', 'occupied', null)])), 'dropped');
});
