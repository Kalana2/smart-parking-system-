'use strict';

const STABLE_MS = 30000;
const defaultSleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const KEYS = require('./schemas').KEYS;

// Keeps one connection to the broker: a durable queue bound to the four event keys and a consumer. If anything drops it
// connects again, waiting 1, 2, 4 ... up to 30 seconds while the broker is down.
function startMessaging({ amqp = require('amqplib'), config, onMessage, log, sleep = defaultSleep }) {
  let connection = null;
  let connected = false;
  let stopped = false;
  let backoff = 1000;
  let connectedAt = 0;
  let wake;
  const stopping = new Promise((resolve) => { wake = resolve; }); // lets close() cut a reconnect wait short

  async function connectOnce() {
    connection = await amqp.connect({
      protocol: 'amqp', hostname: config.host, port: config.port, username: config.user, password: config.password, heartbeat: 30,
    }, { timeout: 10000 });
    connection.on('error', (err) => log('warn', 'broker connection error', { error: err.message }));
    if (stopped) { // close() was called while this connection was being made
      await connection.close().catch(() => {});
      return undefined;
    }
    const closed = new Promise((resolve) => connection.once('close', resolve));
    const channel = await connection.createChannel();
    channel.on('error', (err) => log('warn', 'broker channel error', { error: err.message }));
    channel.once('close', () => { if (!stopped) connection.close().catch(() => {}); });
    await channel.assertExchange(config.exchange, 'topic', { durable: true });
    await channel.assertQueue(config.queue, { durable: true });
    for (const key of KEYS) await channel.bindQueue(config.queue, config.exchange, key);
    await channel.prefetch(config.prefetch);
    await channel.consume(config.queue, (message) => {
      if (!message) { // the broker cancelled this consumer: nothing would arrive any more, so start over
        log('warn', 'the broker cancelled the consumer: reconnecting');
        return connection.close().catch(() => {});
      }
      try {
        onMessage(message.content, message.fields.routingKey);
      } catch (err) {
        log('error', 'processing failed, the message is dropped', { error: err.message });
      }
      try {
        channel.ack(message);
      } catch (err) {
        log('warn', 'could not acknowledge, the channel is closed: the broker will redeliver', { error: err.message });
      }
      return undefined;
    });
    connected = true;
    connectedAt = Date.now();
    log('info', 'connected to the broker');
    return closed;
  }

  const loop = (async () => {
    while (!stopped) {
      try {
        await connectOnce();
        if (connectedAt && Date.now() - connectedAt >= STABLE_MS) backoff = 1000;
      } catch (err) {
        log('warn', 'broker unavailable', { error: err.message });
      }
      connected = false;
      connectedAt = 0;
      if (stopped) break;
      await Promise.race([sleep(backoff), stopping]);
      backoff = Math.min(backoff * 2, 30000);
    }
  })();

  return {
    isConnected: () => connected,
    async close() {
      stopped = true;
      wake();
      if (connection) await connection.close().catch(() => {});
      await loop;
    },
  };
}

module.exports = { startMessaging };
