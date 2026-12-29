'use strict';

const key = (e) => `${e.camera_id}\u0000${e.slot_id}`;
const at = (e) => Date.parse(e.timestamp);

// The live picture of the lot, rebuilt from events. Every apply is idempotent and ignores an event older than the one
// already held, so a redelivered or out-of-order message cannot move the state backwards.
// Plates are deliberately not kept: only whether a vehicle is registered, and its type.
function createState({ now = Date.now, gapTtlMs = 120000, maxAlerts = 50, maxVehicles = 5000 } = {}) {
  const slots = new Map(); // (camera, slot) -> latest slot.updated
  const gaps = new Map(); // (camera, gap) -> { event, seenAt }
  const vehicles = new Map(); // (camera, track) -> latest vehicle.verified, oldest first
  const crashes = []; // newest last
  let updatedAt = null;

  const newer = (old, e) => !old || at(e) >= at(old);
  const touch = () => { updatedAt = new Date(now()).toISOString(); };

  const handlers = {
    'slot.updated.v1'(e) {
      const k = key(e);
      if (newer(slots.get(k), e)) slots.set(k, e);
    },
    'dynamic.slot.detected.v1'(e) {
      const k = key(e);
      const old = gaps.get(k);
      if (newer(old && old.event, e)) gaps.set(k, { event: e, seenAt: now() });
    },
    'vehicle.verified.v1'(e) {
      const k = `${e.camera_id}\u0000${e.track_id}`; // track ids repeat across cameras and restarts
      if (!newer(vehicles.get(k), e)) return;
      vehicles.delete(k); // re-insert so the oldest is always first
      vehicles.set(k, e);
      if (vehicles.size > maxVehicles) vehicles.delete(vehicles.keys().next().value);
    },
    'crash.detected.v1'(e) {
      if (crashes.some((c) => c.event_id === e.event_id)) return;
      crashes.push(e);
      if (crashes.length > maxAlerts) crashes.shift();
    },
  };

  const liveGaps = () => {
    for (const [k, g] of gaps) if (now() - g.seenAt > gapTtlMs) gaps.delete(k);
    return [...gaps.values()].map((g) => g.event);
  };

  return {
    apply(routingKey, event) {
      const handler = handlers[routingKey];
      if (!handler) return false;
      handler(event);
      touch();
      return true;
    },
    slots: () => [...slots.values()].sort((a, b) => key(a).localeCompare(key(b))),
    gaps: () => liveGaps().filter((g) => g.status === 'free'),
    crashes: () => [...crashes].reverse(),
    unregistered: () => [...vehicles.values()].filter((v) => !v.registered)
      .map(({ camera_id, track_id, timestamp }) => ({ camera_id, track_id, timestamp })),
    summary() {
      const s = [...slots.values()];
      const occupied = s.filter((x) => x.status === 'occupied').length;
      const byCamera = {};
      for (const x of s) {
        const c = (byCamera[x.camera_id] ||= { occupied: 0, free: 0 });
        c[x.status] += 1;
      }
      const freeGaps = this.gaps();
      const fit = { motorcycle: 0, car: 0, van: 0 };
      for (const g of freeGaps) fit[g.vehicle_fit] += 1;
      const v = [...vehicles.values()];
      return {
        updated_at: updatedAt,
        slots: { total: s.length, occupied, free: s.length - occupied, by_camera: byCamera },
        free_gaps: { total: freeGaps.length, by_fit: fit },
        vehicles: { registered: v.filter((x) => x.registered).length, unregistered: v.filter((x) => !x.registered).length },
        crashes: { recent: crashes.length },
      };
    },
  };
}

module.exports = { createState };
