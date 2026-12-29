'use strict';

const { PermanentError } = require('../utils/errors');

// One plate.detected message: 'dropped' if it is not a valid event, otherwise whatever the verifier decided.
// Throws when the database or broker failed, so the message is tried again.
const MAX_MESSAGE_BYTES = 64 * 1024; // a plate event is a few hundred bytes
const MAX_CAMERA_ID = 50; // the width of the database column

async function processDelivery({ content, validate, verifier, log }) {
  // Size first: decoding a huge or invalid-UTF-8 message costs memory, and republishing it could exceed the broker's limit.
  if (content.length > MAX_MESSAGE_BYTES) {
    log('warn', 'dropped an oversized message', { bytes: content.length });
    return 'dropped';
  }
  let event;
  try {
    event = JSON.parse(content.toString('utf8'));
  } catch {
    log('warn', 'dropped a message that is not JSON');
    return 'dropped';
  }
  const problems = validate(event);
  if (problems) {
    log('warn', 'dropped a message that does not match plate.detected.v1', { problems: problems.slice(0, 3) });
    return 'dropped';
  }
  if (event.camera_id.length > MAX_CAMERA_ID) {
    log('warn', 'dropped a message with an over-long camera_id');
    return 'dropped';
  }
  return verifier.handle(event);
}

// Acknowledge only after the work is done, so a crash mid-way means the message comes back.
async function handleDelivery(channel, message, process, { log, sleep, retryDelayMs }) {
  // If the channel closed meanwhile the ack or nack throws; the broker puts an unacknowledged message back by itself,
  // so that is only worth a log line. Letting it escape would end the whole process.
  const settle = (action) => {
    try {
      action();
    } catch (err) {
      log('warn', 'could not acknowledge, the channel is closed: the broker will redeliver the message', { error: err.message });
    }
  };
  try {
    await process(message.content);
    settle(() => channel.ack(message));
  } catch (err) {
    if (err instanceof PermanentError) {
      log('error', 'dropped a message that can never be processed', { error: err.message });
      settle(() => channel.ack(message));
      return;
    }
    log('error', 'processing failed, the message will be tried again', { error: err.message });
    await sleep(retryDelayMs); // a short pause, so a database that is down is not hammered in a tight loop
    settle(() => channel.nack(message, false, true));
  }
}

module.exports = { processDelivery, handleDelivery };
