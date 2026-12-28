'use strict';

const express = require('express');
const { vehicleRoutes } = require('./routes/vehicles');
const { createVehicleController } = require('./controllers/vehicleController');
const { createErrorHandler } = require('./middleware/errorHandler');
const { log: defaultLog } = require('./utils/logger');

// `ready` answers { ok, reason? }: is every dependency this service needs working?
function createApp({ vehicles, ready, log = defaultLog }) {
  const app = express();
  app.disable('x-powered-by');
  app.use(express.json({ limit: '10kb' }));

  app.get('/healthz', (req, res) => res.json({ status: 'ok' }));
  app.get('/readyz', async (req, res) => {
    const state = await ready().catch((err) => {
      log('error', 'readiness check failed', { error: err.message }); // the detail stays in the log
      return { ok: false, reason: 'a dependency check failed' };
    });
    res.status(state.ok ? 200 : 503).json(state.ok ? { status: 'ready' } : { status: 'not ready', reason: state.reason });
  });
  app.use('/vehicles', vehicleRoutes(createVehicleController(vehicles)));

  app.use((req, res) => res.status(404).json({ error: 'not found' }));
  app.use(createErrorHandler(log));
  return app;
}

module.exports = { createApp };
