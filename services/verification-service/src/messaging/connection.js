'use strict';

const { handleDelivery } = require('./consumer');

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

  async function connectOnce() {
    connection = await amqp.connect({
      protocol: 'amqp', hostname: config.host, port: config.port, username: config.user, password: config.password, heartbeat: 30,
    });
    connection.on('error', (err) => log('warn', 'broker connection error', { error: err.message }));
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
    await consumer.consume(config.queue, (message) => (
      message ? handleDelivery(consumer, message, onMessage, { log, sleep, retryDelayMs }) : undefined
    ));
    connected = true;
    backoff = 1000; // only a connection that really worked starts the waiting again from the beginning
    log('info', 'connected to the broker');
    return closed;
  }

  const loop = (async () => {
    while (!stopped) {
      try {
        await connectOnce();
      } catch (err) {
        log('warn', 'broker unavailable', { error: err.message });
      }
      connected = false;
      publishChannel = null;
      if (stopped) break;
      await sleep(backoff);
      backoff = Math.min(backoff * 2, 30000);
    }
  })();

  return {
    isConnected: () => connected,
    getPublishChannel: () => publishChannel,
    async close() {
      stopped = true;
      if (connection) await connection.close().catch(() => {});
      await loop;
    },
  };
}

module.exports = { startMessaging };
