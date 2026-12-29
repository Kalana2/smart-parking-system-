'use strict';

// How entries enter and leave the state, matched to what the producers really send.
const test = require('node:test');
const assert = require('node:assert/strict');
const { createState } = require('../src/services/state');
const { gap, verified, LATER } = require('./helpers');

const id = (n) => `00000000-0000-4000-8000-00000000002${n}`;

test('a free gap stays free until "taken" arrives, however long that takes', () => {
  let clock = 0;
  const s = createState({ now: () => LATER + clock, gapTtlMs: 6 * 3600 * 1000 });
  s.apply('dynamic.slot.detected.v1', gap({ event_id: id(1) })); // dynamic-slot-service sends "free" only once
  clock = 3 * 3600 * 1000;
  assert.equal(s.gaps().length, 1);
  s.apply('dynamic.slot.detected.v1', gap({ event_id: id(2), status: 'taken', timestamp: '2026-12-29T13:00:00Z' }));
  assert.equal(s.gaps().length, 0);
});

test('a late "free" from before the "taken" does not bring the gap back', () => {
  const s = createState();
  s.apply('dynamic.slot.detected.v1', gap({ event_id: id(1), status: 'taken', timestamp: '2026-12-29T10:00:05Z' }));
  s.apply('dynamic.slot.detected.v1', gap({ event_id: id(2) }));
  assert.equal(s.gaps().length, 0);
});

test('a vehicle is kept without its plate', () => {
  const s = createState();
  const seen = [];
  const note = (values) => { for (const v of values) seen[seen.length] = v; }; // not push: push is spied on
  const spied = [[Map.prototype, 'set'], [Set.prototype, 'add'], [Array.prototype, 'push']]
    .map(([proto, name]) => [proto, name, proto[name]]);
  try {
    for (const [proto, name, original] of spied) {
      proto[name] = function spy(...args) { note(args); return original.apply(this, args); };
    }
    s.apply('vehicle.verified.v1', verified());
  } finally {
    for (const [proto, name, original] of spied) proto[name] = original;
  }
  assert.ok(seen.length > 0);
  assert.ok(!JSON.stringify(seen).includes('ABC1234'));
});

test('a vehicle not seen for the vehicle TTL no longer counts or is listed', () => {
  let clock = 0;
  const s = createState({ now: () => LATER + clock, vehicleTtlMs: 1000 });
  s.apply('vehicle.verified.v1', verified());
  clock = 1000;
  assert.equal(s.summary().vehicles.unregistered, 1);
  clock = 1001;
  assert.equal(s.summary().vehicles.unregistered, 0);
  assert.deepEqual(s.unregistered(), []);
});

test('expired entries are dropped on writes too, with nobody reading', () => {
  let clock = 0;
  const s = createState({ now: () => LATER + clock, gapTtlMs: 1000, vehicleTtlMs: 1000 });
  for (let n = 0; n < 5; n += 1) {
    s.apply('vehicle.verified.v1', verified({ track_id: n }));
    s.apply('dynamic.slot.detected.v1', gap({ slot_id: `g${n}` }));
  }
  clock = 5000;
  s.apply('vehicle.verified.v1', verified({ track_id: 99 }));
  // Only the newest write is left: read through a fresh clock that would not expire anything else.
  clock = 0; // without this the reads below expire the old entries themselves, and the test cannot fail
  assert.equal(s.unregistered().length, 1);
  assert.equal(s.gaps().length, 0);
});

test('updated_at moves only when an event changed something', () => {
  let clock = Date.parse('2026-12-29T11:00:00Z'); // not the event's time, so the two cannot be confused
  const s = createState({ now: () => clock });
  s.apply('vehicle.verified.v1', verified());
  const first = s.summary().updated_at;
  assert.equal(first, '2026-12-29T11:00:00.000Z');
  clock += 5000;
  s.apply('vehicle.verified.v1', verified()); // a redelivery
  assert.equal(s.summary().updated_at, first);
  assert.equal(s.apply('vehicle.verified.v1', verified({ timestamp: '2026-12-29T09:00:00Z', registered: true })), false); // older
  assert.equal(s.summary().updated_at, first);
});
