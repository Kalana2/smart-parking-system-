const test = require('node:test');
const assert = require('node:assert/strict');
const { createApp } = require('../src/app');
const { createVehicleService } = require('../src/services/vehicleService');
const { fakeRepository, listen } = require('./helpers');

async function start(initial = [], ready = async () => ({ ok: true })) {
  const repo = fakeRepository(initial);
  const app = createApp({ vehicles: createVehicleService(repo), ready, log: () => {} });
  return { repo, ...(await listen(app)) };
}

test('register, read, list, change and delete a vehicle', async (t) => {
  const { call, close } = await start();
  t.after(close);
  const created = await call('POST', '/vehicles', { plate_number: 'abc-1234', owner_name: 'John Silva', vehicle_type: 'car' });
  assert.equal(created.status, 201);
  assert.equal(created.body.plate_number, 'ABC1234');
  assert.equal((await call('GET', '/vehicles/ABC1234')).body.owner_name, 'John Silva');
  assert.equal((await call('GET', '/vehicles/abc-1234')).status, 200); // the plate in the URL is cleaned the same way
  const listed = await call('GET', '/vehicles');
  assert.deepEqual([listed.body.items.length, listed.body.total, listed.body.limit, listed.body.offset], [1, 1, 50, 0]);
  const changed = await call('PUT', '/vehicles/ABC1234', { vehicle_type: 'van' });
  assert.deepEqual([changed.status, changed.body.vehicle_type, changed.body.owner_name], [200, 'van', 'John Silva']);
  assert.equal((await call('DELETE', '/vehicles/ABC1234')).status, 204);
  assert.equal((await call('GET', '/vehicles/ABC1234')).status, 404);
});

test('a duplicate plate is a 409, a missing one a 404', async (t) => {
  const { call, close } = await start([{ plate_number: 'ABC1234' }]);
  t.after(close);
  assert.equal((await call('POST', '/vehicles', { plate_number: 'ABC 1234' })).status, 409);
  for (const [method, body] of [['GET'], ['PUT', { owner_name: 'x' }], ['DELETE']]) {
    assert.equal((await call(method, '/vehicles/ZZZ9999', body)).status, 404, method);
  }
  assert.equal((await call('GET', '/vehicles/---')).status, 404); // cannot be a plate, so cannot be registered
});

test('bad input is a 422 that says why, and changes nothing', async (t) => {
  const { call, close, repo } = await start();
  t.after(close);
  const bad = await call('POST', '/vehicles', { plate_number: '-', vehicle_type: 'tank', colour: 'red' });
  assert.equal(bad.status, 422);
  assert.equal(bad.body.details.length, 3);
  assert.equal((await call('PUT', '/vehicles/ABC1234', { plate_number: 'XYZ9999' })).status, 422);
  assert.equal(repo.rows.size, 0);
});

test('malformed or oversized bodies and bad paging never reach the database', async (t) => {
  const { call, close, repo } = await start();
  t.after(close);
  assert.equal((await call('POST', '/vehicles', '{not json')).status, 400);
  assert.equal((await call('POST', '/vehicles', { plate_number: 'ABC1234', owner_name: 'x'.repeat(20000) })).status, 413);
  assert.equal((await call('POST', '/vehicles', 'plate=ABC1234', { 'content-type': 'text/plain' })).status, 422);
  for (const q of ['limit=101', 'limit=0', 'limit=abc', 'offset=-1', 'limit=1&limit=2']) {
    assert.equal((await call('GET', `/vehicles?${q}`)).status, 422, q);
  }
  assert.equal(repo.calls.length, 0);
});

test('requests the client got wrong are 4xx, not server errors, and the log never holds a plate', async (t) => {
  const logs = [];
  const repo = fakeRepository();
  const app = createApp({ vehicles: createVehicleService(repo), ready: async () => ({ ok: true }), log: (...a) => logs.push(JSON.stringify(a)) });
  const { call, close } = await listen(app);
  t.after(close);
  assert.equal((await call('GET', '/vehicles/%')).status, 400);
  assert.equal((await call('GET', '/vehicles/%E0%A4%A')).status, 400);
  assert.equal((await call('POST', '/vehicles', { plate_number: 'ABC1234' }, { 'content-type': 'application/json; charset=latin1' })).status, 415);
  assert.equal((await call('POST', '/vehicles', { plate_number: 'ABC1234' }, { 'content-encoding': 'foo' })).status, 415);
  assert.equal(logs.length, 0, 'client mistakes are not errors worth logging');
  repo.findByPlate = async () => { throw new Error('database down'); };
  assert.equal((await call('GET', '/vehicles/ABC1234')).status, 500);
  assert.equal(logs.length, 1);
  assert.doesNotMatch(logs[0], /ABC1234/); // plates are personal data
});

test('a database failure is a 500 that does not leak the reason', async (t) => {
  const { call, close, repo } = await start();
  t.after(close);
  repo.findByPlate = async () => { throw new Error('connect ECONNREFUSED 10.0.0.5:5432 password=hunter2'); };
  const res = await call('GET', '/vehicles/ABC1234');
  assert.equal(res.status, 500);
  assert.doesNotMatch(JSON.stringify(res.body), /hunter2|ECONNREFUSED/);
});

test('health is always up, readiness follows the dependencies', async (t) => {
  let state = { ok: true };
  const { call, close } = await start([], async () => state);
  t.after(close);
  assert.equal((await call('GET', '/healthz')).status, 200);
  assert.equal((await call('GET', '/readyz')).status, 200);
  state = { ok: false, reason: 'the vehicles table is missing' };
  const down = await call('GET', '/readyz');
  assert.deepEqual([down.status, down.body.reason], [503, 'the vehicles table is missing']);
});

test('a readiness check that throws is a 503 without the error text', async (t) => {
  const { call, close } = await start([], async () => { throw new Error('connect ECONNREFUSED 10.0.0.5:5432'); });
  t.after(close);
  const res = await call('GET', '/readyz');
  assert.equal(res.status, 503);
  assert.doesNotMatch(JSON.stringify(res.body), /ECONNREFUSED|10\.0\.0\.5/);
});

test('requests for some other host name are refused (DNS rebinding), the usual local names are fine', async (t) => {
  const repo = fakeRepository([{ plate_number: 'ABC1234', owner_name: 'John Silva' }]);
  const http = require('node:http');
  const app = createApp({ vehicles: createVehicleService(repo), ready: async () => ({ ok: true }), log: () => {}, allowedHosts: ['localhost', '127.0.0.1', 'verification-service'] });
  const server = await new Promise((resolve) => { const s = app.listen(0, '127.0.0.1', () => resolve(s)); });
  t.after(() => server.close());
  const withHost = (host) => new Promise((resolve, reject) => {
    http.get({ host: '127.0.0.1', port: server.address().port, path: '/vehicles', headers: { Host: host } }, (res) => { res.resume(); resolve(res.statusCode); }).on('error', reject);
  });
  assert.equal(await withHost('evil.example'), 421);
  assert.equal(await withHost('evil.example:3001'), 421);
  assert.equal(await withHost('localhost:3001'), 200);
  assert.equal(await withHost('127.0.0.1:8080'), 200);
  assert.equal(await withHost('verification-service:3001'), 200);
});

test('the health check answers whatever Host it is asked with, so the container health check cannot fail on it', async (t) => {
  const app = createApp({ vehicles: createVehicleService(fakeRepository()), ready: async () => ({ ok: true }), log: () => {}, allowedHosts: ['verification-service'] });
  const server = await new Promise((resolve) => { const s = app.listen(0, '127.0.0.1', () => resolve(s)); });
  t.after(() => server.close());
  const http = require('node:http');
  const get = (path) => new Promise((resolve, reject) => {
    http.get({ host: '127.0.0.1', port: server.address().port, path, headers: { Host: 'something-else' } }, (res) => { res.resume(); resolve(res.statusCode); }).on('error', reject);
  });
  assert.deepEqual([await get('/healthz'), await get('/vehicles')], [200, 421]);
});

test('every change to the registry is logged with its row number, never the plate or the owner', async (t) => {
  const logs = [];
  const repo = fakeRepository();
  const app = createApp({ vehicles: createVehicleService(repo), ready: async () => ({ ok: true }), log: (...a) => logs.push(a) });
  const { call, close } = await listen(app);
  t.after(close);
  await call('POST', '/vehicles', { plate_number: 'ABC1234', owner_name: 'John Silva' });
  await call('PUT', '/vehicles/ABC1234', { owner_name: 'Jane Perera' });
  await call('DELETE', '/vehicles/ABC1234');
  assert.deepEqual(logs.map((l) => [l[1], l[2].id]), [['vehicle registered', 1], ['vehicle changed', 1], ['vehicle removed', 1]]);
  assert.doesNotMatch(JSON.stringify(logs), /ABC1234|John|Jane/);
});

test('unknown routes are a JSON 404', async (t) => {
  const { call, close } = await start();
  t.after(close);
  const res = await call('GET', '/nothing-here');
  assert.deepEqual([res.status, res.body.error], [404, 'not found']);
});
