'use strict';

const { loadConfig } = require('./config');
const { log } = require('./utils/logger');
const { createApp, startHttp } = require('./app');
const { createState } = require('./services/state');
const { createValidators } = require('./messaging/schemas');
const { processDelivery } = require('./messaging/consumer');
const { startMessaging } = require('./messaging/connection');

function main() {
  const config = loadConfig();
  const validators = createValidators(config.schemaDir);
  const state = createState({
    gapTtlMs: config.gapTtlSec * 1000, vehicleTtlMs: config.vehicleTtlSec * 1000, maxAlerts: config.maxAlerts, maxVehicles: config.maxVehicles,
  });
  const messaging = startMessaging({
    config: config.rabbit,
    onMessage: (content, routingKey) => processDelivery({ content, routingKey, validators, state, log }),
    log,
  });
  const app = createApp({ state, ready: messaging.isConnected, allowedHosts: config.allowedHosts });
  const server = startHttp(app, config.port, log);

  let stopping = false;
  const stop = async (signal) => {
    if (stopping) return;
    stopping = true;
    log('info', 'shutting down', { signal });
    setTimeout(() => process.exit(1), 10000).unref();
    server.close();
    await messaging.close();
    process.exit(0);
  };
  process.on('SIGTERM', () => stop('SIGTERM'));
  process.on('SIGINT', () => stop('SIGINT'));
}

try {
  main();
} catch (err) {
  log('error', 'failed to start', { error: err.message });
  process.exit(1);
}
