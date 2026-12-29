'use strict';

// One JSON line per message. Never pass owners or plates in: both are personal data.
function log(level, message, fields = {}) {
  process.stdout.write(`${JSON.stringify({ time: new Date().toISOString(), level, message, ...fields })}\n`);
}

module.exports = { log };
