'use strict';

// Defects found in testing, each stated as the wanted behaviour. Most are fixed and guard against regression; one that
// fails is still open in src/.
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { processDelivery } = require('../src/messaging/consumer');
const { createValidators } = require('../src/messaging/schemas');
const { createState } = require('../src/services/state');
const { slot, gap, verified, crash } = require('./helpers');

const validators = createValidators(path.join(__dirname, '../../../shared/events'));
const send = (state, routingKey, event, log = () => {}) =>
  processDelivery({ content: Buffer.from(JSON.stringify(event)), routingKey, validators, state, log });
const second = (n) => `2026-12-29T10:00:0${n}Z`;
const id = (n) => `00000000-0000-4000-8000-00000000000${n}`;

// All pass the schema's date-time format, but Date.parse cannot read them as they are.
// The last one: ajv-formats accepts any whitespace between date and time.
for (const timestamp of ['2026-12-31T23:59:60Z', '2026-12-29T10:00:00+05', '2026-12-29\t10:00:00Z']) {
  test(`an accepted timestamp ${JSON.stringify(timestamp)} does not freeze its slot for good`, () => {
    const state = createState();
    send(state, 'slot.updated.v1', slot({ timestamp }));
    send(state, 'slot.updated.v1', slot({ timestamp: '2027-06-01T00:00:00Z', status: 'free' }));
    assert.equal(state.slots()[0].status, 'free');
  });
}

for (const camera of ['__proto__', 'constructor', 'toString']) {
  test(`a camera named ${camera} is counted like any other`, () => {
    const state = createState();
    send(state, 'slot.updated.v1', slot({ camera_id: camera }));
    try {
      const { by_camera: byCamera } = JSON.parse(JSON.stringify(state.summary())).slots;
      assert.deepEqual(Object.entries(byCamera), [[camera, { occupied: 1, free: 0 }]]);
      assert.equal(Object.hasOwn(Object.prototype, 'occupied'), false, 'Object.prototype was written to');
    } finally {
      delete Object.prototype.occupied;
      delete Object.prototype.free;
    }
  });
}

test('a redelivered gap event does not extend the gap\'s life', () => {
  let clock = 0;
  const state = createState({ now: () => clock, gapTtlMs: 1000 });
  send(state, 'dynamic.slot.detected.v1', gap());
  clock = 900;
  send(state, 'dynamic.slot.detected.v1', gap());
  clock = 1500;
  assert.equal(state.gaps().length, 0);
});

test('a redelivered vehicle event does not change which vehicle is dropped at the cap', () => {
  const state = createState({ maxVehicles: 2 });
  for (const t of [1, 2, 1, 3]) send(state, 'vehicle.verified.v1', verified({ track_id: t, timestamp: second(t) }));
  assert.deepEqual(state.unregistered().map((v) => v.track_id), [2, 3]);
});

test('a crash that fell off the capped list does not come back as the newest when redelivered', () => {
  const state = createState({ maxAlerts: 2 });
  for (const n of [1, 2, 3, 1]) send(state, 'crash.detected.v1', crash({ event_id: id(n), timestamp: second(n) }));
  assert.deepEqual(state.crashes().map((c) => c.event_id), [id(3), id(2)]);
});

test('a full crash list keeps the newest alerts when they arrive out of order', () => {
  const state = createState({ maxAlerts: 2 });
  for (const n of [3, 1, 2]) send(state, 'crash.detected.v1', crash({ event_id: id(n), timestamp: second(n) }));
  assert.deepEqual(state.crashes().map((c) => c.event_id), [id(3), id(2)]);
});

// Redeliveries of an event that is no longer the one held.
test('a vehicle dropped at the cap does not come back when its event is redelivered', () => {
  const state = createState({ maxVehicles: 2 });
  for (const t of [1, 2, 3, 1]) send(state, 'vehicle.verified.v1', verified({ track_id: t, timestamp: second(t) }));
  assert.deepEqual(state.unregistered().map((v) => v.track_id), [2, 3]);
});

test('a vehicle that expired does not come back when its event is redelivered', () => {
  let clock = 0;
  const state = createState({ now: () => clock, vehicleTtlMs: 1000 });
  send(state, 'vehicle.verified.v1', verified());
  clock = 1001;
  state.unregistered(); // a read expires it
  send(state, 'vehicle.verified.v1', verified());
  assert.equal(state.unregistered().length, 0);
});

test('a redelivered slot event does not undo another with the same timestamp', () => {
  const state = createState();
  const first = slot();
  for (const e of [first, slot({ event_id: id(9), status: 'free' }), first]) send(state, 'slot.updated.v1', e);
  assert.equal(state.slots()[0].status, 'free');
});

test('a crash dropped at the cap does not come back when all share a timestamp', () => {
  const state = createState({ maxAlerts: 2 });
  for (const n of [1, 2, 3, 1]) send(state, 'crash.detected.v1', crash({ event_id: id(n) }));
  assert.deepEqual(state.crashes().map((c) => c.event_id), [id(3), id(2)]);
});

test('an older free gap does not return after the newer taken one has expired', () => {
  let clock = 0;
  const state = createState({ now: () => clock, gapTtlMs: 1000 });
  send(state, 'dynamic.slot.detected.v1', gap({ status: 'taken', timestamp: second(5) }));
  clock = 1001;
  state.gaps(); // a read expires it
  send(state, 'dynamic.slot.detected.v1', gap({ timestamp: second(0) }));
  assert.equal(state.gaps().length, 0);
});

// Not reachable through the four queue bindings; `validators` is a plain object.
for (const routingKey of ['constructor', 'hasOwnProperty', '__proto__']) {
  test(`routing key ${routingKey} is dropped as unexpected, without throwing or logging the body`, () => {
    const logs = [];
    assert.equal(send(createState(), routingKey, ['ABC1234'], (...a) => logs.push(a)), 'dropped');
    assert.ok(!JSON.stringify(logs).includes('ABC1234'));
  });
}
