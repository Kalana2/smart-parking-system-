'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const { createApp, startHttp } = require('../src/app');
const { createState } = require('../src/services/state');
const { slot, gap, verified, crash } = require('./helpers');

async function serve(ready = true, extra = []) {
  const state = createState();
  state.apply('slot.updated.v1', slot());
  state.apply('vehicle.verified.v1', verified());
  for (const [key, event] of extra) state.apply(key, event);
  const app = createApp({ state, ready: () => ready, log: () => {} });
  const server = await new Promise((resolve) => { const s = app.listen(0, '127.0.0.1', () => resolve(s)); });
  const base = `http://127.0.0.1:${server.address().port}`;
  const get = async (p) => { const r = await fetch(base + p); return { status: r.status, body: await r.json() }; };
  // fetch drops a custom Host header, so the Host check needs a plain http request
  const withHost = (p, host) => new Promise((resolve, reject) => {
    http.get({ host: '127.0.0.1', port: server.address().port, path: p, headers: { Host: host } }, (res) => { res.resume(); resolve(res.statusCode); }).on('error', reject);
  });
  return { state, get, withHost, close: () => new Promise((r) => server.close(r)) };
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

test('free gaps and crashes are served', async (t) => {
  const s = await serve(true, [['dynamic.slot.detected.v1', gap()], ['crash.detected.v1', crash()]]);
  t.after(s.close);
  assert.deepEqual((await s.get('/gaps')).body.gaps.map((g) => g.slot_id), ['g1']);
  assert.deepEqual((await s.get('/alerts')).body.crashes.map((c) => c.event_id), [crash().event_id]);
  assert.equal((await s.get('/summary')).body.crashes.recent, 1);
});

test('a failing request answers 500 with no detail', async (t) => {
  const s = await serve();
  t.after(s.close);
  const { summary } = s.state;
  s.state.summary = () => { s.state.summary = summary; throw new Error('boom detail'); };
  assert.deepEqual(await s.get('/summary'), { status: 500, body: { error: 'internal error' } });
  assert.equal((await s.get('/summary')).status, 200);
});

test('a busy port is logged and exits 1', { timeout: 5000 }, async (t) => {
  const busy = await new Promise((resolve) => { const b = http.createServer().listen(0, '127.0.0.1', () => resolve(b)); });
  const logs = [];
  let server;
  t.after(() => { server.close(); busy.close(); });
  const code = await new Promise((resolve) => {
    server = startHttp(createApp({ state: createState(), ready: () => true }), busy.address().port, (...a) => logs.push(a), resolve, '127.0.0.1');
  });
  assert.equal(code, 1);
  assert.deepEqual(logs.map(([level, text]) => [level, text]), [['error', 'cannot listen']]);
});
