'use strict';

const { Pool } = require('pg');

// Every wait has a limit: a database that froze must not leave requests and queued plates hanging.
function createPool(postgres) {
  return new Pool({
    ...postgres,
    max: 10,
    connectionTimeoutMillis: 5000,
    query_timeout: 5000,
    statement_timeout: 5000,
  });
}

module.exports = { createPool };
