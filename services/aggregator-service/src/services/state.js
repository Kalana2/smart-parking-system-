'use strict';

const crypto = require('node:crypto');

// The schema's date-time format accepts forms Date.parse does not: a leap second (23:59:60), an offset without
// minutes (+05), any whitespace between date and time. They are normalised first; a time that still cannot be read
// is NaN, and newer() lets such an event replace and be replaced, so it can never freeze a key.
const RFC3339 = /^(\d{4}-\d\d-\d\d)[Tt\s](\d\d:\d\d):(\d\d)(\.\d+)?([Zz]|[+-]\d\d(?::?\d\d)?)$/;
function at(e) {
  const m = RFC3339.exec(e.timestamp);
  if (!m) return NaN;
  const [, date, hm, sec, frac = '', zone] = m;
  let offset = zone.toUpperCase();
  if (offset !== 'Z') offset = `${offset.slice(0, 3)}:${offset.slice(3).replace(':', '') || '00'}`;
  const ms = Date.parse(`${date}T${hm}:${sec === '60' ? '59.999' : sec + frac}${offset}`);
  return ms;
}

// A later (or equally late) event wins. Exact repeats never get this far: apply() drops them first.
function newer(old, e) {
  if (!old) return true;
  const a = at(e);
  const b = at(old);
  return Number.isNaN(a) || Number.isNaN(b) || a >= b;
}
const byTime = (x, y) => (at(x) || 0) - (at(y) || 0);

// Drops entries older than ttlMs from a Map of { seenAt } values kept in insertion (= seen) order.
function prune(map, now, ttlMs, onDrop = () => {}) {
  for (const [k, v] of map) {
    if (now - v.seenAt <= ttlMs) break;
    map.delete(k);
    onDrop(k, v);
  }
}
// Re-inserts so the map stays ordered by when each key was last seen.
function put(map, k, value) {
  map.delete(k);
  map.set(k, value);
}

// The live picture of the lot, rebuilt from events. Every apply is idempotent and ignores an event older than the one
// already held, so a redelivered or out-of-order message cannot move the state backwards.
// Plates are not kept at all: a vehicle is only (camera, track), registered or not, and its type.
function createState({
  now = Date.now, gapTtlMs = 6 * 3600 * 1000, vehicleTtlMs = 3600 * 1000, maxAlerts = 50, maxVehicles = 5000,
} = {}) {
  // Slot ids are unique across the lot (slot-service keeps one map for every camera), and a slot can move from one
  // camera to another without a "free" for the old one: so a slot is keyed by its id, and camera_id is its holder.
  const slots = new Map(); // slot_id -> latest slot.updated
  // dynamic-slot-service sends "free" once when a gap settles and "taken" when it goes. A gap is kept until "taken"
  // (held, so a late older "free" cannot revive it) or, in case that was lost, until gapTtlMs after its last event.
  const gaps = new Map(); // (camera, gap) -> { event, seenAt }
  const expired = new Map(); // (camera, gap) -> the last event of a gap that timed out, so a late older one cannot revive it
  const vehicles = new Map(); // (camera, track) -> { camera_id, track_id, timestamp, registered, vehicle_type, event_id, seenAt }
  const crashes = []; // ordered by event time, newest last
  // Hashes of recent events. A redelivery is byte-for-byte the same event: it must change nothing even after the
  // entry it set was evicted or expired, when nothing else would recognise it.
  const seen = new Set();
  let updatedAt = null;

  const handlers = {
    'slot.updated.v1'(e) {
      if (!newer(slots.get(e.slot_id), e)) return false;
      slots.set(e.slot_id, e);
      return true;
    },
    'dynamic.slot.detected.v1'(e) {
      const k = `${e.camera_id}\u0000${e.slot_id}`;
      const old = gaps.get(k);
      if (!newer(old ? old.event : expired.get(k), e)) return false;
      expired.delete(k);
      put(gaps, k, { event: e, seenAt: now() });
      return true;
    },
    'vehicle.verified.v1'(e) {
      const k = `${e.camera_id}\u0000${e.track_id}`; // track ids repeat across cameras and restarts
      if (!newer(vehicles.get(k), e)) return false;
      const {
        event_id, timestamp, camera_id, track_id, registered, vehicle_type,
      } = e; // everything but the plate
      put(vehicles, k, {
        event_id, timestamp, camera_id, track_id, registered, vehicle_type, seenAt: now(),
      });
      if (vehicles.size > maxVehicles) vehicles.delete(vehicles.keys().next().value);
      return true;
    },
    'crash.detected.v1'(e) {
      if (crashes.some((c) => c.event_id === e.event_id)) return false;
      // Once the list is full, an alert older than all it holds was already dropped (or would be at once): keep it out.
      if (crashes.length >= maxAlerts && crashes.every((c) => byTime(e, c) < 0)) return false;
      crashes.push(e);
      crashes.sort(byTime); // alerts from several cameras, or a redelivery, can arrive out of order
      if (crashes.length > maxAlerts) crashes.shift();
      return true;
    },
  };

  const expire = () => {
    const t = now();
    prune(gaps, t, gapTtlMs, (k, g) => {
      expired.set(k, g.event);
      // shortcut: remembers the newest 10000 timed-out gaps; an older event arriving after that many may revive one.
      if (expired.size > 10000) expired.delete(expired.keys().next().value);
    });
    prune(vehicles, t, vehicleTtlMs);
  };
  const freeGaps = () => {
    expire();
    return [...gaps.values()].map((g) => g.event).filter((g) => g.status === 'free');
  };
  const liveVehicles = () => {
    expire();
    return [...vehicles.values()];
  };

  return {
    // Returns true when the event changed the state.
    apply(routingKey, event) {
      if (!Object.hasOwn(handlers, routingKey)) return false;
      const hash = crypto.createHash('sha1').update(routingKey).update(JSON.stringify(event)).digest('base64');
      if (seen.has(hash)) return false;
      seen.add(hash);
      // shortcut: remembers the last 20000 events; a redelivery arriving after that many newer ones is applied again.
      if (seen.size > 20000) seen.delete(seen.values().next().value);
      expire(); // on every write too, so memory stays bounded when nobody reads
      const changed = handlers[routingKey](event);
      if (changed) updatedAt = new Date(now()).toISOString();
      return changed;
    },
    slots: () => [...slots.values()].sort((a, b) => a.slot_id.localeCompare(b.slot_id)),
    gaps: freeGaps,
    crashes: () => [...crashes].reverse(),
    unregistered: () => liveVehicles().filter((v) => !v.registered)
      .map(({ camera_id, track_id, timestamp }) => ({ camera_id, track_id, timestamp })),
    summary() {
      const s = [...slots.values()];
      const occupied = s.filter((x) => x.status === 'occupied').length;
      // A Map, then fromEntries: camera ids are outside input, and "__proto__" must stay an ordinary key.
      const byCamera = new Map();
      for (const x of s) {
        if (!byCamera.has(x.camera_id)) byCamera.set(x.camera_id, { occupied: 0, free: 0 });
        byCamera.get(x.camera_id)[x.status] += 1;
      }
      const free = freeGaps();
      const fit = { motorcycle: 0, car: 0, van: 0 };
      for (const g of free) fit[g.vehicle_fit] += 1;
      const v = liveVehicles();
      return {
        updated_at: updatedAt,
        slots: { total: s.length, occupied, free: s.length - occupied, by_camera: Object.fromEntries(byCamera) },
        free_gaps: { total: free.length, by_fit: fit },
        vehicles: { registered: v.filter((x) => x.registered).length, unregistered: v.filter((x) => !x.registered).length },
        crashes: { recent: crashes.length },
      };
    },
  };
}

module.exports = { createState };
