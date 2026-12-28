'use strict';

const crypto = require('node:crypto');
const { normalizePlate } = require('../utils/plate');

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

// Turns plate.detected events into vehicle.verified events. The owner is deliberately never part of the result.
function createVerifier({
  repository, publish, ttlSec, now = Date.now, uuid = crypto.randomUUID, clock = () => new Date(),
}) {
  const cache = new ResultCache({ ttlSec, now });

  return {
    cache,

    // Resolves 'published', 'duplicate' or 'ignored'. Throws when the database or the broker failed:
    // nothing is remembered then, so the retry is announced.
    async handle(event) {
      const plate = normalizePlate(event.plate_text);
      if (plate === null) return 'ignored';

      const vehicle = await repository.findByPlate(plate);
      const result = { plate, registered: Boolean(vehicle), type: vehicle ? vehicle.vehicle_type : null };
      const key = `${event.camera_id}:${event.track_id}`;
      if (cache.isRepeat(key, result)) return 'duplicate';

      await publish({
        event_id: uuid(),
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
