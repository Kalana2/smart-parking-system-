'use strict';

const MAX_MESSAGE_BYTES = 64 * 1024;
// A snapshot lists up to 500 slots (the slot service's limit) at up to about 150 bytes each.
const MAX_BYTES = { 'slot.snapshot.v1': 256 * 1024 };
// Ids are at most 50 characters everywhere they are stored (the database columns). Longer ones are refused here: as Map
// keys, very long strings (over 16 KB) all hash alike in V8, so a flood of them would stall the event loop.
const MAX_ID = 50;
const ids = (e) => [e.camera_id, e.slot_id, ...(e.slots || []).flatMap((s) => [s.slot_id, s.camera_id])];
// Times are kept as received, and the date-time format allows a fraction of any length: 40 characters is ample
// ("2026-12-29T09:00:00.123456+00:00" is 32).
const MAX_TIME = 40;
const times = (e) => [e.timestamp, e.stable_since, ...(e.slots || []).map((s) => s.updated)];

// One message: validate it against the schema of its routing key, then fold it into the state.
// Returns 'applied' or 'dropped'. Never throws: the work is in memory, so a retry could only repeat a bad message.
function processDelivery({ content, routingKey, validators, state, log }) {
  const validate = Object.hasOwn(validators, routingKey) ? validators[routingKey] : null; // not "constructor" from the prototype
  if (!validate) {
    log('warn', 'dropped a message with an unexpected routing key', { routingKey: String(routingKey).slice(0, 80) });
    return 'dropped';
  }
  if (content.length > (MAX_BYTES[routingKey] || MAX_MESSAGE_BYTES)) {
    log('warn', 'dropped an oversized message', { routingKey, bytes: content.length });
    return 'dropped';
  }
  let event;
  try {
    event = JSON.parse(content.toString('utf8'));
  } catch {
    log('warn', 'dropped a message that is not JSON', { routingKey });
    return 'dropped';
  }
  const problems = validate(event);
  if (problems) {
    log('warn', 'dropped a message that does not match its schema', { routingKey, problems: problems.slice(0, 3) });
    return 'dropped';
  }
  if (ids(event).some((v) => typeof v === 'string' && v.length > MAX_ID)) {
    log('warn', 'dropped a message with an id over 50 characters', { routingKey });
    return 'dropped';
  }
  if (times(event).some((v) => typeof v === 'string' && v.length > MAX_TIME)) {
    log('warn', 'dropped a message with a time over 40 characters', { routingKey });
    return 'dropped';
  }
  state.apply(routingKey, event);
  return 'applied';
}

module.exports = { processDelivery };
