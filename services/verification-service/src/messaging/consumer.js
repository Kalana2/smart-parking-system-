'use strict';

const { PermanentError } = require('../utils/errors');

// One plate.detected message: 'dropped' if it is not a valid event, otherwise whatever the verifier decided.
// Throws when the database or broker failed, so the message is tried again.
async function processDelivery({ content, validate, verifier, log }) {
  let event;
  try {
    event = JSON.parse(content.toString('utf8'));
  } catch {
    log('warn', 'dropped a message that is not JSON');
    return 'dropped';
  }
  const problems = validate(event);
  if (problems) {
    log('warn', 'dropped a message that does not match plate.detected.v1', { problems });
    return 'dropped';
  }
  return verifier.handle(event);
}

// Acknowledge only after the work is done, so a crash mid-way means the message comes back.
async function handleDelivery(channel, message, process, { log, sleep, retryDelayMs }) {
  try {
    await process(message.content);
    channel.ack(message);
  } catch (err) {
    if (err instanceof PermanentError) {
      log('error', 'dropped a message that can never be processed', { error: err.message });
      channel.ack(message);
      return;
    }
    log('error', 'processing failed, the message will be tried again', { error: err.message });
    await sleep(retryDelayMs); // a short pause, so a database that is down is not hammered in a tight loop
    channel.nack(message, false, true);
  }
}

module.exports = { processDelivery, handleDelivery };
