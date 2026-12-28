const test = require('node:test');
const assert = require('node:assert/strict');
const net = require('node:net');
const { startHttp } = require('../src/app');
const { createPool } = require('../src/models/pool');
const { loadConfig } = require('../src/config');

test('a port that is already taken stops the service instead of running without its API', async (t) => {
  const taken = net.createServer();
  await new Promise((resolve) => taken.listen(0, '127.0.0.1', resolve));
  t.after(() => taken.close());
  const exits = [];
  const logs = [];
  const server = startHttp({ use() {}, listen: (port, host, cb) => { const s = net.createServer(); s.listen(port, host, () => cb()); s.on('error', cb); return s; } }, taken.address().port, (...a) => logs.push(a), (code) => exits.push(code), '127.0.0.1');
  await new Promise((r) => setTimeout(r, 100));
  server.close?.();
  assert.deepEqual(exits, [1]);
  assert.ok(logs.some((l) => l[0] === 'error'));
});

test('the registry and the verifier use separate pools, so a flood of list requests cannot starve plate verification', () => {
  const { createPools } = require('../src/models/pool');
  const pools = createPools(loadConfig({}).postgres);
  assert.notEqual(pools.http, pools.verifier);
  assert.ok(pools.http.options.max >= 1 && pools.verifier.options.max >= 1);
  return Promise.all([pools.http.end(), pools.verifier.end()]);
});

test('database queries have a time limit, so a frozen database cannot hang requests', async () => {
  const pool = createPool(loadConfig({}).postgres);
  assert.ok(pool.options.query_timeout > 0 && pool.options.query_timeout <= 30000);
  assert.ok(pool.options.statement_timeout > 0);
  assert.ok(pool.options.connectionTimeoutMillis > 0);
  await pool.end();
});
