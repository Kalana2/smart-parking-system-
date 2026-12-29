'use strict';

// How entries enter and leave the state, matched to what the producers really send.
const test = require('node:test');
const assert = require('node:assert/strict');
const { createState } = require('../src/services/state');
const { gap, verified } = require('./helpers');

const id = (n) => `00000000-0000-4000-8000-00000000002${n}`;

test('a free gap stays free until "taken" arrives, however long that takes', () => {
  let clock = 0;
  const s = createState({ now: () => clock, gapTtlMs: 6 * 3600 * 1000 });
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
  const set = Map.prototype.set;
  Map.prototype.set = function spy(k, v) { seen.push(v); return set.call(this, k, v); };
  try {
    s.apply('vehicle.verified.v1', verified());
  } finally {
    Map.prototype.set = set;
  }
  assert.ok(seen.length > 0);
  assert.ok(!JSON.stringify(seen).includes('ABC1234'));
});

test('a vehicle not seen for the vehicle TTL no longer counts or is listed', () => {
  let clock = 0;
  const s = createState({ now: () => clock, vehicleTtlMs: 1000 });
  s.apply('vehicle.verified.v1', verified());
  clock = 1000;
  assert.equal(s.summary().vehicles.unregistered, 1);
  clock = 1001;
  assert.equal(s.summary().vehicles.unregistered, 0);
  assert.deepEqual(s.unregistered(), []);
});

test('expired entries are dropped on writes too, with nobody reading', () => {
  let clock = 0;
  const s = createState({ now: () => clock, gapTtlMs: 1000, vehicleTtlMs: 1000 });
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
  let clock = Date.parse('2026-12-29T10:00:00Z');
  const s = createState({ now: () => clock });
  s.apply('vehicle.verified.v1', verified());
  const first = s.summary().updated_at;
  clock += 5000;
  s.apply('vehicle.verified.v1', verified()); // a redelivery
  assert.equal(s.summary().updated_at, first);
});
