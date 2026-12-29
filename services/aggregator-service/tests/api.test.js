'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const { createApp } = require('../src/app');
const { createState } = require('../src/services/state');
const { slot, verified } = require('./helpers');

async function serve(ready = true) {
  const state = createState();
  state.apply('slot.updated.v1', slot());
  state.apply('vehicle.verified.v1', verified());
  const app = createApp({ state, ready: () => ready, log: () => {} });
  const server = await new Promise((resolve) => { const s = app.listen(0, '127.0.0.1', () => resolve(s)); });
  const base = `http://127.0.0.1:${server.address().port}`;
  const get = async (p) => { const r = await fetch(base + p); return { status: r.status, body: await r.json() }; };
  // fetch drops a custom Host header, so the Host check needs a plain http request
  const withHost = (p, host) => new Promise((resolve, reject) => {
    http.get({ host: '127.0.0.1', port: server.address().port, path: p, headers: { Host: host } }, (res) => { res.resume(); resolve(res.statusCode); }).on('error', reject);
  });
  return { get, withHost, close: () => new Promise((r) => server.close(r)) };
}

test('the read endpoints return the state, without plates', async (t) => {
  const s = await serve();
  t.after(s.close);
  assert.equal((await s.get('/summary')).body.slots.occupied, 1);
  assert.equal((await s.get('/slots')).body.slots.length, 1);
  assert.deepEqual((await s.get('/gaps')).body, { gaps: [] });
  const alerts = await s.get('/alerts');
  assert.equal(alerts.body.unregistered_vehicles.length, 1);
  assert.ok(!JSON.stringify(alerts.body).includes('ABC1234'));
});

test('readiness follows the broker', async (t) => {
  const up = await serve(true);
  const down = await serve(false);
  t.after(up.close);
  t.after(down.close);
  assert.equal((await up.get('/readyz')).status, 200);
  assert.equal((await down.get('/readyz')).status, 503);
});

test('an unknown Host is refused, but /healthz always answers', async (t) => {
  const s = await serve();
  t.after(s.close);
  assert.equal(await s.withHost('/summary', 'evil.example'), 421);
  assert.equal(await s.withHost('/healthz', 'evil.example'), 200);
  assert.equal(await s.withHost('/summary', 'localhost:3002'), 200);
  assert.equal((await s.get('/nope')).status, 404);
});

test('no endpoint shows a plate', async (t) => {
  const s = await serve();
  t.after(s.close);
  for (const p of ['/summary', '/slots', '/gaps', '/alerts', '/healthz', '/readyz', '/ABC']) {
    assert.doesNotMatch(JSON.stringify((await s.get(p)).body), /ABC1234|plate/i, p);
  }
});

test('the Host check covers every endpoint and matches whole names only', async (t) => {
  const s = await serve();
  t.after(s.close);
  for (const p of ['/summary', '/slots', '/gaps', '/alerts', '/readyz', '/nope']) {
    assert.equal(await s.withHost(p, 'evil.example'), 421, p);
  }
  for (const host of ['localhost.evil.example', 'evil.example:80', 'localhost@evil.example', 'localhost.', '127.0.0.1.nip.io']) {
    assert.equal(await s.withHost('/slots', host), 421, `"${host}"`);
  }
  for (const host of ['LOCALHOST', '127.0.0.1:1', '[::1]:3002', 'aggregator-service:3002']) {
    assert.equal(await s.withHost('/slots', host), 200, host);
  }
});
