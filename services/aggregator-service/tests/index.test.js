'use strict';

// src/index.js wiring, run as a real process with a fake broker.
const test = require('node:test');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const http = require('node:http');
const net = require('node:net');
const path = require('node:path');

const freePort = () => new Promise((resolve) => {
  const server = net.createServer().listen(0, () => { const { port } = server.address(); server.close(() => resolve(port)); });
});

test('the service consumes into the state it serves, applies ALLOWED_HOSTS and exits 0 on SIGTERM', { timeout: 20000 }, async (t) => {
  const port = await freePort();
  const child = spawn(process.execPath, ['-r', path.join(__dirname, 'fake-amqplib.js'), path.join(__dirname, '../src/index.js')], {
    env: { PORT: String(port), EVENT_SCHEMA_DIR: path.join(__dirname, '../../../shared/events'), ALLOWED_HOSTS: '127.0.0.1,parking.test' },
    stdio: 'ignore',
  });
  t.after(() => child.kill('SIGKILL'));
  const exited = new Promise((resolve) => child.once('exit', (code, signal) => resolve([code, signal])));
  // http.get, because fetch drops a custom Host header
  const get = (p, host = '127.0.0.1') => new Promise((resolve, reject) => {
    http.get({ host: '127.0.0.1', port, path: p, headers: { Host: host } }, (res) => {
      let body = '';
      res.on('data', (chunk) => { body += chunk; });
      res.on('end', () => resolve({ status: res.statusCode, body: JSON.parse(body) }));
    }).on('error', reject);
  });
  let summary;
  for (let i = 0; i < 100 && !summary?.body.slots.total; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 100));
    summary = await get('/summary').catch(() => undefined); // not listening yet
  }
  assert.equal(summary?.body.slots.total, 1);
  assert.equal((await get('/readyz')).status, 200);
  assert.equal((await get('/summary', 'parking.test')).status, 200);
  assert.equal((await get('/summary', 'aggregator-service')).status, 421); // a default name, not in this list
  assert.equal((await get('/summary', 'evil.example')).status, 421);
  child.kill('SIGTERM');
  assert.deepEqual(await exited, [0, null]);
});
