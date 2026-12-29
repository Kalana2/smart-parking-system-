'use strict';

const { handleDelivery } = require('./consumer');

const STABLE_MS = 30000;
const defaultSleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// Keeps one connection to the broker: a durable queue bound to the plate key, a consumer, and a confirm channel for
// publishing. If anything drops it connects again, waiting 1, 2, 4 ... up to 30 seconds while the broker is down.
function startMessaging({
  amqp = require('amqplib'), config, onMessage, log, sleep = defaultSleep, retryDelayMs = 2000,
}) {
  let connection = null;
  let publishChannel = null;
  let connected = false;
  let stopped = false;
  let backoff = 1000;
  let connectedAt = 0;
  let wake;
  const stopping = new Promise((resolve) => { wake = resolve; }); // lets close() cut a reconnect wait short

  async function connectOnce() {
    connection = await amqp.connect({
      protocol: 'amqp', hostname: config.host, port: config.port, username: config.user, password: config.password, heartbeat: 30,
    }, { timeout: 10000 }); // a broker that accepts the connection but never answers must not hang the service
    connection.on('error', (err) => log('warn', 'broker connection error', { error: err.message }));
    if (stopped) { // close() was called while this connection was being made
      await connection.close().catch(() => {});
      return undefined;
    }
    const closed = new Promise((resolve) => connection.once('close', resolve));

    const consumer = await connection.createChannel();
    publishChannel = await connection.createConfirmChannel();
    for (const channel of [consumer, publishChannel]) {
      channel.on('error', (err) => log('warn', 'broker channel error', { error: err.message }));
      // A channel that closed on its own leaves the connection looking healthy: restart it all.
      channel.once('close', () => { if (!stopped) connection.close().catch(() => {}); });
    }
    await consumer.assertExchange(config.exchange, 'topic', { durable: true });
    await consumer.assertQueue(config.queue, { durable: true });
    await consumer.bindQueue(config.queue, config.exchange, config.consumeKey);
    await consumer.prefetch(config.prefetch);
    await consumer.consume(config.queue, (message) => {
      if (message) return handleDelivery(consumer, message, onMessage, { log, sleep, retryDelayMs });
      // null means the broker cancelled this consumer, for instance because the queue was deleted. Nothing would
      // arrive any more, yet the connection looks fine: start over.
      log('warn', 'the broker cancelled the consumer: reconnecting');
      return connection.close().catch(() => {});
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
        // Only a connection that stayed up for a while starts the waiting again from the beginning: one that drops
        // right after every connect (a refused permission, say) must not reconnect in a tight loop.
        if (connectedAt && Date.now() - connectedAt >= STABLE_MS) backoff = 1000;
      } catch (err) {
        log('warn', 'broker unavailable', { error: err.message });
      }
      connected = false;
      connectedAt = 0;
      publishChannel = null;
      if (stopped) break;
      await Promise.race([sleep(backoff), stopping]);
      backoff = Math.min(backoff * 2, 30000);
    }
  })();

  return {
    isConnected: () => connected,
    getPublishChannel: () => publishChannel,
    async close() {
      stopped = true;
      wake();
      if (connection) await connection.close().catch(() => {});
      await loop;
    },
  };
}

module.exports = { startMessaging };
