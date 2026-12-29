'use strict';

const MAX_MESSAGE_BYTES = 64 * 1024;
// A snapshot lists up to 500 slots (the slot service's limit) at up to about 150 bytes each.
const MAX_BYTES = { 'slot.snapshot.v1': 256 * 1024 };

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
  state.apply(routingKey, event);
  return 'applied';
}

module.exports = { processDelivery };
