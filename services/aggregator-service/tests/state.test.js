'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { createState } = require('../src/services/state');

const { slot, gap, verified, crash, LATER } = require('./helpers');

test('a slot takes the latest status and the summary counts it', () => {
  const s = createState();
  s.apply('slot.updated.v1', slot());
  s.apply('slot.updated.v1', slot({ slot_id: 'A2', status: 'free' }));
  assert.deepEqual(s.summary().slots, { total: 2, occupied: 1, free: 1, by_camera: { cam1: 1 } });
});

test('an older slot event arriving late does not undo a newer one', () => {
  const s = createState();
  s.apply('slot.updated.v1', slot({ status: 'free', timestamp: '2026-12-29T10:00:05Z' }));
  s.apply('slot.updated.v1', slot({ status: 'occupied', timestamp: '2026-12-29T10:00:00Z' }));
  assert.equal(s.slots()[0].status, 'free');
});

// Slot ids are lot-wide in slot-service, which hands a slot to another camera without freeing it on the first one.
test('a slot handed to another camera is one slot, held by the new camera, then by none once free', () => {
  const s = createState();
  const id = (n) => `00000000-0000-4000-8000-00000000001${n}`;
  s.apply('slot.updated.v1', slot({ event_id: id(1) }));
  s.apply('slot.updated.v1', slot({ event_id: id(2), camera_id: 'cam2', timestamp: '2026-12-29T10:01:00Z' }));
  assert.deepEqual(s.summary().slots, { total: 1, occupied: 1, free: 0, by_camera: { cam2: 1 } });
  s.apply('slot.updated.v1', slot({ event_id: id(3), camera_id: 'cam2', status: 'free', timestamp: '2026-12-29T10:02:00Z' }));
  assert.deepEqual(s.summary().slots, { total: 1, occupied: 0, free: 1, by_camera: {} });
});

test('a free gap counts by fit, a taken one does not, and an unseen one expires', () => {
  let clock = 0;
  const s = createState({ now: () => LATER + clock, gapTtlMs: 1000 });
  s.apply('dynamic.slot.detected.v1', gap());
  s.apply('dynamic.slot.detected.v1', gap({ slot_id: 'g2', vehicle_fit: 'van' }));
  s.apply('dynamic.slot.detected.v1', gap({ slot_id: 'g3', status: 'taken' }));
  assert.deepEqual(s.summary().free_gaps, { total: 2, by_fit: { motorcycle: 0, car: 1, van: 1 } });
  clock = 1001;
  assert.equal(s.gaps().length, 0);
});

test('a repeated sighting keeps a gap alive', () => {
  let clock = 0;
  const s = createState({ now: () => LATER + clock, gapTtlMs: 1000 });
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

test('late gap and vehicle events do not undo newer ones, whatever their UTC offset', () => {
  const s = createState();
  const older = '2026-12-29T12:00:00+05:30'; // 06:30Z, although it reads later than 10:00Z
  s.apply('dynamic.slot.detected.v1', gap({ status: 'taken' }));
  s.apply('dynamic.slot.detected.v1', gap({ timestamp: older }));
  assert.equal(s.gaps().length, 0);
  s.apply('vehicle.verified.v1', verified({ registered: true, vehicle_type: 'car' }));
  s.apply('vehicle.verified.v1', verified({ timestamp: older }));
  assert.deepEqual(s.summary().vehicles, { registered: 1, unregistered: 0 });
});

test('the same gap id on two cameras is two gaps', () => {
  const s = createState();
  s.apply('dynamic.slot.detected.v1', gap());
  s.apply('dynamic.slot.detected.v1', gap({ camera_id: 'cam2' }));
  assert.equal(s.gaps().length, 2);
});

test('a gap lasts through its TTL and is gone one millisecond later', () => {
  let clock = 0;
  const s = createState({ now: () => LATER + clock, gapTtlMs: 1000 });
  s.apply('dynamic.slot.detected.v1', gap());
  clock = 1000;
  assert.equal(s.gaps().length, 1);
  clock = 1001;
  assert.equal(s.gaps().length, 0);
});

test('a crash resent with a new timestamp is still listed once', () => {
  const s = createState({ maxAlerts: 3 });
  s.apply('crash.detected.v1', crash());
  assert.equal(s.apply('crash.detected.v1', crash({ timestamp: '2026-12-29T10:00:01Z' })), false);
  assert.equal(s.crashes().length, 1);
});

test('a refreshed gap does not keep an older one behind it from expiring', () => {
  let clock = 0;
  const s = createState({ now: () => LATER + clock, gapTtlMs: 1000 });
  s.apply('dynamic.slot.detected.v1', gap());
  s.apply('dynamic.slot.detected.v1', gap({ slot_id: 'g2' }));
  clock = 900;
  s.apply('dynamic.slot.detected.v1', gap({ timestamp: '2026-12-29T10:00:01Z' })); // only g1, the first in
  clock = 1001;
  assert.deepEqual(s.gaps().map((g) => g.slot_id), ['g1']);
});
