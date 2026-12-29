'use strict';

const { PermanentError } = require('../utils/errors');

// publish(payload): validated against vehicle.verified.v1, persistent, and resolved only once the broker confirmed it.
function createPublish({ getChannel, config, validate }) {
  return async (payload) => {
    const problems = validate(payload);
    if (problems) throw new PermanentError(`our own vehicle.verified event is invalid: ${problems.join('; ')}`);
    const channel = getChannel();
    if (!channel) throw new Error('broker not connected');
    channel.publish(config.exchange, config.publishKey, Buffer.from(JSON.stringify(payload)), {
      persistent: true,
      contentType: 'application/json',
    });
    await channel.waitForConfirms();
  };
}

module.exports = { createPublish };
