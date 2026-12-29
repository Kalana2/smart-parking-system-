'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { createState } = require('../src/services/state');

const { slot, gap, verified, crash } = require('./helpers');

test('a slot takes the latest status and the summary counts it', () => {
  const s = createState();
  s.apply('slot.updated.v1', slot());
  s.apply('slot.updated.v1', slot({ slot_id: 'A2', status: 'free' }));
  assert.deepEqual(s.summary().slots, { total: 2, occupied: 1, free: 1, by_camera: { cam1: { occupied: 1, free: 1 } } });
});

test('an older slot event arriving late does not undo a newer one', () => {
  const s = createState();
  s.apply('slot.updated.v1', slot({ status: 'free', timestamp: '2026-12-29T10:00:05Z' }));
  s.apply('slot.updated.v1', slot({ status: 'occupied', timestamp: '2026-12-29T10:00:00Z' }));
  assert.equal(s.slots()[0].status, 'free');
});

test('the same slot id on two cameras is two slots', () => {
  const s = createState();
  s.apply('slot.updated.v1', slot());
  s.apply('slot.updated.v1', slot({ camera_id: 'cam2', status: 'free' }));
  assert.equal(s.slots().length, 2);
});

test('a free gap counts by fit, a taken one does not, and an unseen one expires', () => {
  let clock = 0;
  const s = createState({ now: () => clock, gapTtlMs: 1000 });
  s.apply('dynamic.slot.detected.v1', gap());
  s.apply('dynamic.slot.detected.v1', gap({ slot_id: 'g2', vehicle_fit: 'van' }));
  s.apply('dynamic.slot.detected.v1', gap({ slot_id: 'g3', status: 'taken' }));
  assert.deepEqual(s.summary().free_gaps, { total: 2, by_fit: { motorcycle: 0, car: 1, van: 1 } });
  clock = 1001;
  assert.equal(s.gaps().length, 0);
});

test('a repeated sighting keeps a gap alive', () => {
  let clock = 0;
  const s = createState({ now: () => clock, gapTtlMs: 1000 });
  s.apply('dynamic.slot.detected.v1', gap());
  clock = 900;
  s.apply('dynamic.slot.detected.v1', gap({ timestamp: '2026-12-29T10:00:01Z' }));
  clock = 1500;
  assert.equal(s.gaps().length, 1);
});

test('vehicles are counted per (camera, track) and their plates are never exposed', () => {
  const s = createState();
  s.apply('vehicle.verified.v1', verified());
  s.apply('vehicle.verified.v1', verified()); // a redelivery
  s.apply('vehicle.verified.v1', verified({ camera_id: 'cam2', registered: true, vehicle_type: 'car' }));
  assert.deepEqual(s.summary().vehicles, { registered: 1, unregistered: 1 });
  assert.deepEqual(s.unregistered(), [{ camera_id: 'cam1', track_id: 7, timestamp: '2026-12-29T10:00:00Z' }]);
  assert.ok(!JSON.stringify([s.summary(), s.unregistered()]).includes('ABC1234'));
});

test('the vehicle list is capped, dropping the oldest', () => {
  const s = createState({ maxVehicles: 2 });
  for (const t of [1, 2, 3]) s.apply('vehicle.verified.v1', verified({ track_id: t }));
  assert.deepEqual(s.unregistered().map((v) => v.track_id), [2, 3]);
});

test('crashes are listed newest first, once each, and capped', () => {
  const s = createState({ maxAlerts: 2 });
  const id = (n) => `00000000-0000-4000-8000-00000000000${n}`;
  s.apply('crash.detected.v1', crash({ event_id: id(1) }));
  s.apply('crash.detected.v1', crash({ event_id: id(1) }));
  s.apply('crash.detected.v1', crash({ event_id: id(2) }));
  s.apply('crash.detected.v1', crash({ event_id: id(3) }));
  assert.deepEqual(s.crashes().map((c) => c.event_id), [id(3), id(2)]);
});

test('an unknown routing key changes nothing', () => {
  const s = createState();
  assert.equal(s.apply('plate.detected.v1', {}), false);
  assert.equal(s.summary().updated_at, null);
});
