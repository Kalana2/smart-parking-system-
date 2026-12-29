'use strict';

function whole(env, name, fallback, min, max) {
  const raw = env[name];
  if (raw === undefined || raw === '') return fallback;
  const value = Number(raw);
  if (!Number.isInteger(value) || value < min || value > max) {
    throw new Error(`${name} must be a whole number from ${min} to ${max}, got "${raw}"`);
  }
  return value;
}

function text(env, name, fallback) {
  const raw = env[name];
  return raw === undefined || raw === '' ? fallback : raw;
}

function deepFreeze(object) {
  for (const value of Object.values(object)) if (value && typeof value === 'object') deepFreeze(value);
  return Object.freeze(object);
}

// Reads the settings once at start. A bad value stops the service then, not at the first request.
function loadConfig(env = process.env) {
  return deepFreeze({
    port: whole(env, 'PORT', 3002, 1, 65535),
    rabbit: {
      host: text(env, 'RABBITMQ_HOST', 'rabbitmq'),
      port: whole(env, 'RABBITMQ_PORT', 5672, 1, 65535),
      user: text(env, 'RABBITMQ_USER', 'parking_admin'),
      password: text(env, 'RABBITMQ_PASSWORD', 'parking_password'),
      exchange: text(env, 'RABBITMQ_EXCHANGE', 'events'),
      queue: text(env, 'RABBITMQ_QUEUE', 'aggregator-service'),
      prefetch: whole(env, 'RABBITMQ_PREFETCH', 50, 1, 1000), // state updates are in memory and idempotent: no need to go one by one
    },
    schemaDir: text(env, 'EVENT_SCHEMA_DIR', '/app/shared/events'),
    // A free gap is only announced while it exists; nothing says it closed. So a gap not seen again is dropped.
    gapTtlSec: whole(env, 'GAP_TTL_SEC', 120, 1, 86400),
    maxAlerts: whole(env, 'MAX_ALERTS', 50, 1, 1000),
    maxVehicles: whole(env, 'MAX_VEHICLES', 5000, 1, 100000),
    allowedHosts: text(env, 'ALLOWED_HOSTS', 'localhost,127.0.0.1,[::1],aggregator-service').split(',').map((h) => h.trim().toLowerCase()).filter(Boolean),
  });
}

module.exports = { loadConfig };
