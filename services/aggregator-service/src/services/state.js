'use strict';

const crypto = require('node:crypto');

// The schema's date-time format accepts forms Date.parse does not: a leap second (23:59:60) and an offset without
// minutes (+05). Each time is rebuilt in one form Date.parse reads (the separator, T or whitespace, becomes T); one that still cannot be read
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
  maxSlots = 1000, maxGaps = 5000, maxSkewMs = 5 * 60 * 1000,
} = {}) {
  // An event dated further ahead than clocks can drift would outrank every real event after it (and, for crashes,
  // fill the list) until a restart: so it is ignored.
  const future = (time) => at({ timestamp: time }) > now() + maxSkewMs;
  // Slot ids are unique across the lot (slot-service keeps one map for every camera), and a slot can move from one
  // camera to another without a "free" for the old one: so a slot is keyed by its id, and camera_id is its holder.
  // slot.snapshot.v1 (every slot, sent periodically) fills in slots that never changed while we listened, and removes
  // slots taken off the map.
  const slots = new Map(); // slot_id -> { slot_id, status, camera_id (the holder, null when free), timestamp }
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
      return setSlot({
        slot_id: e.slot_id, status: e.status, camera_id: e.status === 'occupied' ? e.camera_id : null, timestamp: e.timestamp,
      });
    },
    'slot.snapshot.v1'(e) {
      let changed = false;
      const listed = new Set();
      for (const s of e.slots) {
        listed.add(s.slot_id);
        if (future(s.updated)) continue;
        // past the cap too: the slot service's own list (at most 500) must not be kept out by slots nobody listed
        changed = setSlot({ slot_id: s.slot_id, status: s.status, camera_id: s.camera_id, timestamp: s.updated }, true) || changed;
      }
      // Not listed: removed from the map, unless we heard of it after this snapshot was taken.
      for (const [id, held] of slots) {
        if (!listed.has(id) && byTime(held, e) < 0) {
          slots.delete(id);
          changed = true;
        }
      }
      return changed;
    },
    'dynamic.slot.detected.v1'(e) {
      const k = `${e.camera_id}\u0000${e.slot_id}`;
      const old = gaps.get(k);
      if (!newer(old ? old.event : expired.get(k), e)) return false;
      expired.delete(k);
      put(gaps, k, { event: e, seenAt: now() });
      if (gaps.size > maxGaps) gaps.delete(gaps.keys().next().value); // the least recently seen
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

  // A later (or equally late) entry replaces the one held; true only if that changed anything.
  function setSlot(entry, listedInSnapshot = false) {
    const held = slots.get(entry.slot_id);
    if (!held && !listedInSnapshot && slots.size >= maxSlots) return false; // the map has at most 500
    if (!newer(held, entry)) return false;
    slots.set(entry.slot_id, entry);
    return !held || held.status !== entry.status || held.camera_id !== entry.camera_id;
  }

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
      if (!Object.hasOwn(handlers, routingKey) || future(event.timestamp)) return false;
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
      // Occupied slots per holding camera (a free slot has no camera). A Map, then fromEntries: camera ids are outside
      // input, and "__proto__" must stay an ordinary key.
      const byCamera = new Map();
      for (const x of s) if (x.camera_id) byCamera.set(x.camera_id, (byCamera.get(x.camera_id) || 0) + 1);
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
