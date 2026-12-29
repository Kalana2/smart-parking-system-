'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { startMessaging } = require('../src/messaging/connection');

const config = { host: 'h', port: 1, user: 'u', password: 'p', exchange: 'events', queue: 'q', prefetch: 7 };
const tick = () => new Promise((resolve) => setImmediate(resolve));

function fakeBroker() {
  const links = [];
  const connect = async () => {
    const connection = new EventEmitter();
    const channel = new EventEmitter();
    const link = { connection, channel, bindings: [], acks: [] };
    Object.assign(channel, {
      assertExchange: async () => {},
      assertQueue: async () => {},
      bindQueue: async (queue, exchange, key) => { link.bindings.push(key); },
      prefetch: async (n) => { link.prefetch = n; },
      consume: async (queue, handler) => { link.deliver = handler; },
      ack: (message) => { link.acks.push(message); },
    });
    connection.createChannel = async () => channel;
    connection.close = async () => { connection.emit('close'); };
    links.push(link);
    return connection;
  };
  return { links, amqp: { connect } };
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
