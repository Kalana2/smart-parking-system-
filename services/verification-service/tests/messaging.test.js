const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const path = require('node:path');
const { processDelivery, handleDelivery } = require('../src/messaging/consumer');
const { createPublish } = require('../src/messaging/publisher');
const { startMessaging } = require('../src/messaging/connection');
const { createValidators } = require('../src/messaging/schemas');
const { PermanentError } = require('../src/utils/errors');
const { loadConfig } = require('../src/config');

const SCHEMAS = path.join(__dirname, '..', '..', '..', 'shared', 'events');
const validators = createValidators({ consumePath: path.join(SCHEMAS, 'plate.detected.v1.json'), publishPath: path.join(SCHEMAS, 'vehicle.verified.v1.json') });
const quiet = () => {};
const goodEvent = { event_id: 'b3e1a8af-4ae5-43da-9a0e-fb08e758b818', timestamp: '2026-01-01T00:00:00Z', frame_id: 1, camera_id: 'cam_01', track_id: 4, bbox: [1, 2, 3, 4], plate_text: 'ABC1234', confidence: 0.9 };
const body = (o) => Buffer.from(JSON.stringify(o));

test('a good plate event reaches the verifier', async () => {
  const seen = [];
  const result = await processDelivery({ content: body(goodEvent), validate: validators.validateConsume, verifier: { handle: async (e) => { seen.push(e); return 'published'; } }, log: quiet });
  assert.deepEqual([result, seen.length], ['published', 1]);
});

test('oversized or hostile messages are dropped before they are parsed, and cost one short log line', async () => {
  const verifier = { handle: async () => { throw new Error('must not be called'); } };
  const logs = [];
  const log = (...a) => logs.push(JSON.stringify(a));
  const huge = { length: 70 * 1024, toString() { throw new Error('a huge message must not even be decoded'); } };
  assert.equal(await processDelivery({ content: huge, validate: validators.validateConsume, verifier, log }), 'dropped');
  assert.equal(await processDelivery({ content: body({ ...goodEvent, camera_id: 'c'.repeat(51) }), validate: validators.validateConsume, verifier, log }), 'dropped');
  const manyBadItems = { ...goodEvent, bbox: Array.from({ length: 12000 }, () => 'x') };
  assert.equal(await processDelivery({ content: body(manyBadItems), validate: validators.validateConsume, verifier, log }), 'dropped');
  assert.ok(logs.every((l) => l.length < 2000), `a log line was ${Math.max(...logs.map((l) => l.length))} bytes`);
});

test('garbage is dropped, never retried', async () => {
  const verifier = { handle: async () => { throw new Error('must not be called'); } };
  for (const content of [Buffer.from('not json'), body({ camera_id: 'cam' }), body({ ...goodEvent, plate_text: '' }), Buffer.from('null'), Buffer.from('[1]')]) {
    assert.equal(await processDelivery({ content, validate: validators.validateConsume, verifier, log: quiet }), 'dropped');
  }
});

function fakeChannel() {
  const calls = [];
  return { calls, ack: (m) => calls.push(['ack', m]), nack: (m, all, requeue) => calls.push(['nack', m, all, requeue]) };
}

test('a delivery is acknowledged only after it was processed', async () => {
  const ch = fakeChannel();
  const order = [];
  await handleDelivery(ch, 'MSG', async () => { order.push('processed'); }, { log: quiet, sleep: async () => {}, retryDelayMs: 0 });
  assert.deepEqual(ch.calls, [['ack', 'MSG']]);
  assert.deepEqual(order, ['processed']);
});

test('a transient failure puts the message back after a pause', async () => {
  const ch = fakeChannel();
  const events = [];
  await handleDelivery(ch, 'MSG', async () => { throw new Error('database down'); }, { log: quiet, sleep: async (ms) => events.push(['sleep', ms]), retryDelayMs: 2000 });
  assert.deepEqual(ch.calls, [['nack', 'MSG', false, true]]);
  assert.deepEqual(events, [['sleep', 2000]]);
});

test('a permanent failure is dropped instead of looping forever', async () => {
  const ch = fakeChannel();
  await handleDelivery(ch, 'MSG', async () => { throw new PermanentError('our own event is invalid'); }, { log: quiet, sleep: async () => {}, retryDelayMs: 0 });
  assert.deepEqual(ch.calls, [['ack', 'MSG']]);
});

test('an acknowledgement that fails because the channel just closed does not crash the process', async () => {
  const closed = () => { throw new Error('Channel closed'); };
  const logs = [];
  const opts = { log: (...a) => logs.push(a), sleep: async () => {}, retryDelayMs: 0 };
  await handleDelivery({ ack: closed, nack: closed }, 'MSG', async () => {}, opts); // the work was done, the ack fails
  await handleDelivery({ ack: closed, nack: closed }, 'MSG', async () => { throw new Error('database down'); }, opts); // and the nack too
  await handleDelivery({ ack: closed, nack: closed }, 'MSG', async () => { throw new PermanentError('bad'); }, opts);
  assert.ok(logs.some((l) => /redeliver/.test(l[1])));
});

test('publishing validates, needs a connection, and waits for the broker to confirm', async () => {
  const sent = [];
  const channel = { publish: (...a) => { sent.push(a); return true; }, waitForConfirms: async () => { sent.push('confirmed'); } };
  const verified = { event_id: 'c21fbcd2-acd7-4113-a55a-0bec9d0aab3a', timestamp: '2026-01-01T00:00:05Z', camera_id: 'cam_01', track_id: 4, plate_number: 'ABC1234', registered: true, vehicle_type: 'car' };
  const config = { exchange: 'events', publishKey: 'vehicle.verified.v1' };
  const publish = createPublish({ getChannel: () => channel, config, validate: validators.validatePublish });
  await publish(verified);
  assert.equal(sent[0][0], 'events');
  assert.equal(sent[0][1], 'vehicle.verified.v1');
  assert.deepEqual(JSON.parse(sent[0][2]), verified);
  assert.deepEqual([sent[0][3].persistent, sent[0][3].contentType], [true, 'application/json']);
  assert.equal(sent[1], 'confirmed');
  await assert.rejects(createPublish({ getChannel: () => null, config, validate: validators.validatePublish })(verified), /not connected/);
  await assert.rejects(publish({ ...verified, registered: 'yes' }), PermanentError);
});

// ---- the connection: queue setup, consuming, and coming back after a drop -----------------------------------

function fakeBroker() {
  const broker = { connects: 0, connections: [], failNext: 0 };
  broker.amqp = {
    connect: async () => {
      broker.connects += 1;
      if (broker.failNext > 0) { broker.failNext -= 1; throw new Error('ECONNREFUSED'); }
      const conn = new EventEmitter();
      const makeChannel = () => {
        const ch = new EventEmitter();
        Object.assign(ch, {
          log: [], consumer: null,
          assertExchange: async (...a) => ch.log.push(['exchange', ...a]),
          assertQueue: async (...a) => ch.log.push(['queue', ...a]),
          bindQueue: async (...a) => ch.log.push(['bind', ...a]),
          prefetch: async (n) => ch.log.push(['prefetch', n]),
          consume: async (q, fn) => { ch.consumer = fn; ch.log.push(['consume', q]); },
          ack: (m) => ch.log.push(['ack', m.id]), nack: (m, a, r) => ch.log.push(['nack', m.id, r]),
          close: async () => {},
        });
        return ch;
      };
      conn.channels = [];
      conn.createChannel = async () => { const c = makeChannel(); conn.channels.push(c); return c; };
      conn.createConfirmChannel = async () => { const c = makeChannel(); c.publish = () => true; c.waitForConfirms = async () => {}; conn.channels.push(c); return c; };
      conn.close = async () => conn.emit('close');
      broker.connections.push(conn);
      return conn;
    },
  };
  return broker;
}

const until = async (fn, ms = 2000) => { const t = Date.now(); while (!fn()) { if (Date.now() - t > ms) throw new Error('timed out'); await new Promise((r) => setTimeout(r, 5)); } };

test('the queue is durable and bound to the plate key, messages are acknowledged after processing', async () => {
  const broker = fakeBroker();
  const processed = [];
  const m = startMessaging({ amqp: broker.amqp, config: loadConfig({}).rabbit, onMessage: async (c) => { processed.push(c.toString()); }, log: quiet, sleep: async () => {} });
  await until(() => m.isConnected());
  const consumer = broker.connections[0].channels[0];
  const log = consumer.log.map((l) => l[0]);
  assert.deepEqual(log, ['exchange', 'queue', 'bind', 'prefetch', 'consume']);
  assert.deepEqual(consumer.log[0].slice(1, 4), ['events', 'topic', { durable: true }]);
  assert.deepEqual(consumer.log[1].slice(1), ['verification-service', { durable: true }]);
  assert.deepEqual(consumer.log[2].slice(1), ['verification-service', 'events', 'plate.detected.v1']);
  await consumer.consumer({ id: 1, content: Buffer.from('hello') });
  assert.deepEqual(processed, ['hello']);
  assert.deepEqual(consumer.log.at(-1), ['ack', 1]);
  await m.close();
});

test('after the connection drops it reconnects, backing off while the broker is down', async () => {
  const broker = fakeBroker();
  const pauses = [];
  const m = startMessaging({ amqp: broker.amqp, config: loadConfig({}).rabbit, onMessage: async () => {}, log: quiet, sleep: async (ms) => { pauses.push(ms); } });
  await until(() => m.isConnected());
  broker.failNext = 2; // the broker is still down for the next two attempts
  broker.connections[0].emit('close');
  await until(() => broker.connects === 4 && m.isConnected());
  assert.deepEqual(pauses.slice(0, 3), [1000, 2000, 4000]);
  assert.equal(await Promise.resolve(m.isConnected()), true);
  await m.close();
});

test('the broker cancelling the consumer (the queue was deleted) restarts the connection', async () => {
  const broker = fakeBroker();
  const m = startMessaging({ amqp: broker.amqp, config: loadConfig({}).rabbit, onMessage: async () => {}, log: quiet, sleep: async () => {} });
  await until(() => m.isConnected());
  await broker.connections[0].channels[0].consumer(null); // what the broker sends when the queue disappears
  await until(() => broker.connects === 2 && m.isConnected());
  await m.close();
});

test('connecting gives up after a while instead of hanging on a broker that never answers', async () => {
  const broker = fakeBroker();
  const seen = [];
  const connect = broker.amqp.connect;
  broker.amqp.connect = (...args) => { seen.push(args); return connect(...args); };
  const m = startMessaging({ amqp: broker.amqp, config: loadConfig({}).rabbit, onMessage: async () => {}, log: quiet, sleep: async () => {} });
  await until(() => m.isConnected());
  assert.ok(seen[0][1] && seen[0][1].timeout > 0 && seen[0][1].timeout <= 30000);
  await m.close();
});

test('closing while waiting to reconnect is immediate', async () => {
  const broker = fakeBroker();
  broker.failNext = 1000;
  const m = startMessaging({ amqp: broker.amqp, config: loadConfig({}).rabbit, onMessage: async () => {}, log: quiet, sleep: () => new Promise(() => {}) });
  await until(() => broker.connects >= 1);
  const started = Date.now();
  await m.close();
  assert.ok(Date.now() - started < 500);
});

test('closing while a connection is still being made leaves nothing connected', async () => {
  const broker = fakeBroker();
  const slow = broker.amqp.connect;
  broker.amqp.connect = async (...a) => { await new Promise((r) => setTimeout(r, 60)); return slow(...a); }; // the handshake takes a while
  const m = startMessaging({ amqp: broker.amqp, config: loadConfig({}).rabbit, onMessage: async () => {}, log: quiet, sleep: async () => {} });
  await new Promise((r) => setTimeout(r, 10));
  await m.close();
  assert.equal(m.isConnected(), false);
  assert.equal(broker.connections[0].channels.length, 0, 'no channel or consumer was set up after the stop');
});

test('a connection that keeps dropping right after it is made does not reconnect in a tight loop', async () => {
  const broker = fakeBroker();
  const pauses = [];
  const connect = broker.amqp.connect;
  broker.amqp.connect = async (...a) => { const c = await connect(...a); setTimeout(() => c.emit('close'), 1); return c; }; // fails soon after every connect
  const m = startMessaging({ amqp: broker.amqp, config: loadConfig({}).rabbit, onMessage: async () => {}, log: quiet, sleep: async (ms) => { pauses.push(ms); await new Promise((r) => setTimeout(r, 5)); } });
  await until(() => pauses.length >= 4);
  assert.deepEqual(pauses.slice(0, 4), [1000, 2000, 4000, 8000]);
  await m.close();
});

test('there is nothing to publish with while disconnected, so readiness says not ready', async () => {
  const broker = fakeBroker();
  broker.failNext = 1000;
  const m = startMessaging({ amqp: broker.amqp, config: loadConfig({}).rabbit, onMessage: async () => {}, log: quiet, sleep: async () => { await new Promise((r) => setTimeout(r, 1)); } });
  await until(() => broker.connects >= 3);
  assert.equal(m.isConnected(), false);
  assert.equal(m.getPublishChannel(), null);
  await m.close();
});
