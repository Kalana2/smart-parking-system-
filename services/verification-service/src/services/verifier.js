'use strict';

const crypto = require('node:crypto');
const { normalizePlate } = require('../utils/plate');
const { VEHICLE_TYPES } = require('../utils/validate');

// What was last announced for each vehicle (camera + track), so repeats are not announced again.
class ResultCache {
  constructor({ ttlSec, maxSize = 10000, now = Date.now }) {
    this.ttlMs = ttlSec * 1000;
    this.maxSize = maxSize;
    this.now = now;
    this.entries = new Map(); // insertion order = age, so the oldest is the first key
  }

  size() { return this.entries.size; }

  isRepeat(key, result) {
    const seen = this.entries.get(key);
    return Boolean(seen) && seen.plate === result.plate && seen.registered === result.registered
      && seen.type === result.type && this.now() - seen.at < this.ttlMs;
  }

  remember(key, result) {
    this.entries.delete(key);
    this.entries.set(key, { ...result, at: this.now() });
    if (this.entries.size > this.maxSize) this.entries.delete(this.entries.keys().next().value);
  }
}

// The same plate event and result always give the same event_id, so a retry (or a copy after a lost confirm) can be
// recognised downstream as the same announcement. A name-based (version 5) UUID built from those.
function announcementId(plateEventId, result) {
  const hash = crypto.createHash('sha1').update(`vehicle.verified|${plateEventId}|${result.plate}|${result.registered}|${result.type}`).digest();
  hash[6] = (hash[6] & 0x0f) | 0x50;
  hash[8] = (hash[8] & 0x3f) | 0x80;
  const hex = hash.subarray(0, 16).toString('hex');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20, 32)}`;
}

// Turns plate.detected events into vehicle.verified events. The owner is deliberately never part of the result.
function createVerifier({
  repository, publish, ttlSec, now = Date.now, uuid = null, clock = () => new Date(),
}) {
  const cache = new ResultCache({ ttlSec, now });
  const inFlight = new Map(); // key -> the work on that vehicle's latest event

  return {
    cache,

    // Resolves 'published', 'duplicate' or 'ignored'. Throws when the database or the broker failed:
    // nothing is remembered then, so the retry is announced.
    // Events for one vehicle are handled one after the other, so a burst is announced once and in the order it was read.
    handle(event) {
      const key = `${event.camera_id}:${event.track_id}`;
      const run = (inFlight.get(key) || Promise.resolve()).catch(() => {}).then(() => this.process(event, key));
      inFlight.set(key, run);
      const done = () => { if (inFlight.get(key) === run) inFlight.delete(key); };
      run.then(done, done);
      return run;
    },

    async process(event, key) {
      const plate = normalizePlate(event.plate_text);
      if (plate === null) return 'ignored';

      const vehicle = await repository.findByPlate(plate);
      // A type written outside the API may not be one the event allows: announce it as unknown rather than lose the car.
      const type = vehicle && VEHICLE_TYPES.includes(vehicle.vehicle_type) ? vehicle.vehicle_type : null;
      const result = { plate, registered: Boolean(vehicle), type };
      if (cache.isRepeat(key, result)) return 'duplicate';

      await publish({
        event_id: uuid ? uuid() : announcementId(event.event_id, result),
        timestamp: clock().toISOString(),
        camera_id: event.camera_id,
        track_id: event.track_id,
        plate_number: plate,
        registered: result.registered,
        vehicle_type: result.type,
        plate_event_id: event.event_id,
      });
      cache.remember(key, result);
      return 'published';
    },
  };
}

module.exports = { createVerifier, ResultCache };
