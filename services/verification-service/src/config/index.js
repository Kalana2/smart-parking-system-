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
    port: whole(env, 'PORT', 3001, 1, 65535),
    postgres: {
      host: text(env, 'POSTGRES_HOST', 'postgres'),
      port: whole(env, 'POSTGRES_PORT', 5432, 1, 65535),
      database: text(env, 'POSTGRES_DB', 'smart_parking'),
      user: text(env, 'POSTGRES_USER', 'parking_admin'),
      password: text(env, 'POSTGRES_PASSWORD', 'parking_password'),
    },
    rabbit: {
      host: text(env, 'RABBITMQ_HOST', 'rabbitmq'),
      port: whole(env, 'RABBITMQ_PORT', 5672, 1, 65535),
      user: text(env, 'RABBITMQ_USER', 'parking_admin'),
      password: text(env, 'RABBITMQ_PASSWORD', 'parking_password'),
      exchange: text(env, 'RABBITMQ_EXCHANGE', 'events'),
      queue: text(env, 'RABBITMQ_QUEUE', 'verification-service'),
      consumeKey: text(env, 'RABBITMQ_CONSUME_KEY', 'plate.detected.v1'),
      publishKey: text(env, 'RABBITMQ_PUBLISH_KEY', 'vehicle.verified.v1'),
      prefetch: whole(env, 'RABBITMQ_PREFETCH', 1, 1, 1000), // one at a time keeps a vehicle's results in order
    },
    schemaConsumePath: text(env, 'EVENT_SCHEMA_CONSUME_PATH', '/app/shared/events/plate.detected.v1.json'),
    schemaPublishPath: text(env, 'EVENT_SCHEMA_PUBLISH_PATH', '/app/shared/events/vehicle.verified.v1.json'),
    // The same vehicle is announced again after this long, or at once if its answer changed.
    // Only these Host names are served until the gateway adds login: a web page cannot then reach the registry
    // through a name it controls (DNS rebinding).
    allowedHosts: text(env, 'ALLOWED_HOSTS', 'localhost,127.0.0.1,[::1],verification-service').split(',').map((h) => h.trim().toLowerCase()).filter(Boolean),
    resultTtlSec: whole(env, 'RESULT_TTL_SEC', 60, 0, 86400),
  });
}

module.exports = { loadConfig };
