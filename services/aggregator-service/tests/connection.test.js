'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { startMessaging } = require('../src/messaging/connection');
const { KEYS } = require('../src/messaging/schemas');

const config = { host: 'h', port: 1, user: 'u', password: 'p', exchange: 'events', queue: 'q', prefetch: 7 };
const tick = () => new Promise((resolve) => setImmediate(resolve));

function fakeBroker() {
  const links = [];
  const calls = []; // every broker call with all its arguments
  const record = (...call) => { calls.push(call); };
  const connect = async (...args) => {
    record('connect', ...args);
    const connection = new EventEmitter();
    const channel = new EventEmitter();
    const link = { connection, channel, bindings: [], acks: [] };
    Object.assign(channel, {
      assertExchange: async (...args) => record('assertExchange', ...args),
      assertQueue: async (...args) => record('assertQueue', ...args),
      bindQueue: async (...args) => { record('bindQueue', ...args); link.bindings.push(args[2]); },
      prefetch: async (n) => { record('prefetch', n); link.prefetch = n; },
      consume: async (queue, handler, ...rest) => { record('consume', queue, ...rest); link.deliver = handler; },
      ack: (message) => { link.acks.push(message); },
    });
    connection.createChannel = async () => channel;
    connection.close = async () => { connection.emit('close'); };
    links.push(link);
    return connection;
  };
  return { links, calls, amqp: { connect } };
}

const message = (text, routingKey = 'slot.updated.v1') => ({ content: Buffer.from(text), fields: { routingKey } });

test('it binds the five keys, hands each message its routing key, and acks every message, even one that makes the handler throw', async (t) => {
  const broker = fakeBroker();
  const seen = [];
  const messaging = startMessaging({
    amqp: broker.amqp, config, log: () => {},
    onMessage: (content, key) => { seen.push([String(content), key]); if (String(content) === 'bad') throw new Error('boom'); },
  });
  t.after(() => messaging.close());
  await tick();
  const [link] = broker.links;
  assert.deepEqual(link.bindings, ['slot.updated.v1', 'slot.snapshot.v1', 'dynamic.slot.detected.v1', 'vehicle.verified.v1', 'crash.detected.v1']);
  assert.equal(link.prefetch, 7);
  link.deliver(message('good', 'crash.detected.v1'));
  link.deliver(message('bad'));
  assert.deepEqual(seen, [['good', 'crash.detected.v1'], ['bad', 'slot.updated.v1']]);
  assert.equal(link.acks.length, 2);
});

test('it is not ready while the broker is gone and reconnects after a cancel or a channel close', async (t) => {
  const broker = fakeBroker();
  let resume;
  const messaging = startMessaging({
    amqp: broker.amqp, config, log: () => {}, onMessage: () => {},
    sleep: () => new Promise((resolve) => { resume = resolve; }),
  });
  t.after(() => messaging.close());
  const losses = [(link) => link.deliver(null), (link) => link.channel.emit('close')];
  await tick();
  for (const lose of losses) {
    assert.equal(messaging.isConnected(), true);
    lose(broker.links.at(-1));
    await tick();
    assert.equal(messaging.isConnected(), false);
    resume();
    await tick();
  }
  assert.equal(broker.links.length, 3);
  assert.equal(messaging.isConnected(), true);
});

test('the wait doubles up to 30 seconds while the broker is down, and close() cuts it short', async () => {
  const waits = [];
  let resume;
  const messaging = startMessaging({
    amqp: { connect: async () => { throw new Error('refused'); } }, config, log: () => {}, onMessage: () => {},
    sleep: (ms) => new Promise((resolve) => { waits.push(ms); resume = resolve; }),
  });
  for (let i = 0; i < 7; i += 1) { await tick(); resume(); }
  await tick();
  await messaging.close(); // the last sleep never resolves
  assert.deepEqual(waits, [1000, 2000, 4000, 8000, 16000, 30000, 30000, 30000]);
});

test('the broker is asked for a durable topic exchange and queue, bound in the right order, with manual acks', async (t) => {
  const broker = fakeBroker();
  const messaging = startMessaging({ amqp: broker.amqp, config, log: () => {}, onMessage: () => {} });
  t.after(() => messaging.close());
  await tick();
  const [[, options, socket], ...rest] = broker.calls;
  assert.deepEqual(options, {
    protocol: 'amqp', hostname: config.host, port: config.port, username: config.user, password: config.password, heartbeat: 30,
  });
  assert.deepEqual(socket, { timeout: 10000 });
  assert.deepEqual(rest, [
    ['assertExchange', 'events', 'topic', { durable: true }],
    ['assertQueue', 'q', { durable: true }],
    ...KEYS.map((key) => ['bindQueue', 'q', 'events', key]),
    ['prefetch', 7],
    ['consume', 'q'], // no options, so no noAck: true
  ]);
});

test('an error event on the connection or the channel is logged, not thrown', async (t) => {
  const broker = fakeBroker();
  const logs = [];
  const messaging = startMessaging({ amqp: broker.amqp, config, log: (...a) => logs.push(a), onMessage: () => {} });
  t.after(() => messaging.close());
  await tick();
  const [link] = broker.links;
  link.connection.emit('error', new Error('connection broke')); // emit throws when nothing listens
  link.channel.emit('error', new Error('channel broke'));
  assert.deepEqual(logs.filter(([level]) => level === 'warn').map(([, , fields]) => fields.error), ['connection broke', 'channel broke']);
});

test('a failing ack is logged and does not escape the consumer', async (t) => {
  const broker = fakeBroker();
  const logs = [];
  const messaging = startMessaging({ amqp: broker.amqp, config, log: (...a) => logs.push(a), onMessage: () => {} });
  t.after(() => messaging.close());
  await tick();
  const [link] = broker.links;
  link.channel.ack = () => { throw new Error('channel closed'); };
  assert.doesNotThrow(() => link.deliver(message('x')));
  assert.deepEqual(logs.filter(([level]) => level === 'warn').map(([, , fields]) => fields.error), ['channel closed']);
});

test('close() while the connect is still pending resolves and closes the late connection', { timeout: 5000 }, async () => {
  let release;
  let closes = 0;
  let channels = 0;
  const connection = new EventEmitter();
  connection.createChannel = async () => { channels += 1; throw new Error('not wanted'); };
  connection.close = async () => { closes += 1; connection.emit('close'); };
  const messaging = startMessaging({
    amqp: { connect: () => new Promise((resolve) => { release = () => resolve(connection); }) }, config, log: () => {}, onMessage: () => {},
  });
  const closing = messaging.close();
  release();
  await closing;
  assert.equal(closes, 1);
  assert.equal(channels, 0);
  assert.equal(messaging.isConnected(), false);
});

test('only a connection that stayed up 30 seconds resets the wait to 1 second', async (t) => {
  let clock = 1000000;
  t.mock.method(Date, 'now', () => clock);
  const broker = fakeBroker();
  let down = true;
  const waits = [];
  let resume;
  const messaging = startMessaging({
    amqp: { connect: async (...args) => { if (down) throw new Error('refused'); return broker.amqp.connect(...args); } },
    config, log: () => {}, onMessage: () => {},
    sleep: (ms) => new Promise((resolve) => { waits.push(ms); resume = resolve; }),
  });
  t.after(() => messaging.close());
  await tick();
  resume();
  await tick(); // waited 1000, then 2000
  for (const upFor of [29999, 30000]) {
    down = false;
    resume();
    await tick();
    assert.equal(messaging.isConnected(), true);
    down = true;
    clock += upFor;
    broker.links.at(-1).connection.emit('close');
    await tick();
  }
  assert.deepEqual(waits, [1000, 2000, 4000, 1000]);
});
