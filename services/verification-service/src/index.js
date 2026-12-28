'use strict';

const { Pool } = require('pg');
const { loadConfig } = require('./config');
const { log } = require('./utils/logger');
const { createApp } = require('./app');
const { createVehicleRepository } = require('./models/Vehicle');
const { createVehicleService } = require('./services/vehicleService');
const { createVerifier } = require('./services/verifier');
const { createValidators } = require('./messaging/schemas');
const { processDelivery } = require('./messaging/consumer');
const { createPublish } = require('./messaging/publisher');
const { startMessaging } = require('./messaging/connection');

async function main() {
  const config = loadConfig();
  const validators = createValidators({ consumePath: config.schemaConsumePath, publishPath: config.schemaPublishPath });

  const pool = new Pool({ ...config.postgres, max: 10, connectionTimeoutMillis: 5000 });
  // Without this handler an error on an idle connection (the database restarting) would crash the whole service.
  pool.on('error', (err) => log('error', 'idle database connection failed', { error: err.message }));
  const repository = createVehicleRepository(pool);

  let messaging;
  const publish = createPublish({ getChannel: () => messaging.getPublishChannel(), config: config.rabbit, validate: validators.validatePublish });
  const verifier = createVerifier({ repository, publish, ttlSec: config.resultTtlSec });
  messaging = startMessaging({
    config: config.rabbit,
    onMessage: (content) => processDelivery({ content, validate: validators.validateConsume, verifier, log }),
    log,
  });

  const ready = async () => {
    if (!messaging.isConnected()) return { ok: false, reason: 'the message broker is not connected' };
    if (!(await repository.tableExists())) {
      return { ok: false, reason: 'the vehicles table is missing: the database was created without infra/docker/postgres/init.sql' };
    }
    return { ok: true };
  };
  const app = createApp({ vehicles: createVehicleService(repository), ready });
  const server = app.listen(config.port, () => log('info', 'verification service listening', { port: config.port }));

  const stop = async (signal) => {
    log('info', 'shutting down', { signal });
    setTimeout(() => process.exit(1), 10000).unref(); // do not hang on a stuck connection
    server.close();
    await messaging.close();
    await pool.end();
    process.exit(0);
  };
  process.on('SIGTERM', () => stop('SIGTERM'));
  process.on('SIGINT', () => stop('SIGINT'));
}

main().catch((err) => {
  log('error', 'failed to start', { error: err.message });
  process.exit(1);
});
