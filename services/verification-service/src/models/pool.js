'use strict';

const { Pool } = require('pg');

// Every wait has a limit: a database that froze must not leave requests and queued plates hanging.
function createPool(postgres, max = 10) {
  return new Pool({
    ...postgres,
    max,
    connectionTimeoutMillis: 5000,
    query_timeout: 5000,
    statement_timeout: 5000,
  });
}

// Separate pools: a flood of registry requests must not use up the connections plate verification needs.
function createPools(postgres) {
  return { http: createPool(postgres, 5), verifier: createPool(postgres, 3) };
}

module.exports = { createPool, createPools };
