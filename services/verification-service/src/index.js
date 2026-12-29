'use strict';

const { createPools } = require('./models/pool');
const { loadConfig } = require('./config');
const { log } = require('./utils/logger');
const { createApp, startHttp } = require('./app');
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

  const pools = createPools(config.postgres);
  for (const pool of Object.values(pools)) {
    // Without this handler an error on an idle connection (the database restarting) would crash the whole service.
    pool.on('error', (err) => log('error', 'idle database connection failed', { error: err.message }));
  }
  const repository = createVehicleRepository(pools.http);
  const verifierRepository = createVehicleRepository(pools.verifier);

  const publish = createPublish({ getChannel: () => messaging.getPublishChannel(), config: config.rabbit, validate: validators.validatePublish });
  const verifier = createVerifier({ repository: verifierRepository, publish, ttlSec: config.resultTtlSec });
  // getChannel above reads `messaging` only when a message is published, after this line has run.
  const messaging = startMessaging({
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
  const app = createApp({ vehicles: createVehicleService(repository), ready, allowedHosts: config.allowedHosts });
  const server = startHttp(app, config.port, log);

  let stopping = false;
  const stop = async (signal) => {
    if (stopping) return; // a second signal must not end the pool twice
    stopping = true;
    log('info', 'shutting down', { signal });
    setTimeout(() => process.exit(1), 10000).unref(); // do not hang on a stuck connection
    server.close();
    await messaging.close();
    await Promise.all(Object.values(pools).map((pool) => pool.end()));
    process.exit(0);
  };
  process.on('SIGTERM', () => stop('SIGTERM'));
  process.on('SIGINT', () => stop('SIGINT'));
}

main().catch((err) => {
  log('error', 'failed to start', { error: err.message });
  process.exit(1);
});
