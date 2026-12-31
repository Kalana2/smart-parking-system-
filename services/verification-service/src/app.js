'use strict';

const express = require('express');
const { vehicleRoutes } = require('./routes/vehicles');
const { createVehicleController } = require('./controllers/vehicleController');
const { createErrorHandler } = require('./middleware/errorHandler');
const { log: defaultLog } = require('./utils/logger');

const hostName = (header) => {
  const match = /^(\[[^\]]+\]|[^:]+)(?::\d+)?$/.exec(header || '');
  return match ? match[1].toLowerCase() : '';
};

// `ready` answers { ok, reason? }: is every dependency this service needs working?
function createApp({
  vehicles, ready, log = defaultLog, allowedHosts = ['localhost', '127.0.0.1', '[::1]', 'verification-service'],
}) {
  // CSRF needs credentials the browser sends by itself; no cookies or other ambient credentials, and bodies must be application/json, which a cross-site form cannot send.
  const app = express(); // nosemgrep: javascript.express.security.audit.express-check-csurf-middleware-usage.express-check-csurf-middleware-usage
  app.disable('x-powered-by');
  app.get('/healthz', (req, res) => res.json({ status: 'ok' })); // before the Host check: the container's own health check must always get through
  app.use((req, res, next) => (allowedHosts.includes(hostName(req.headers.host))
    ? next()
    : res.status(421).json({ error: 'unknown host' })));
  app.use(express.json({ limit: '10kb' }));

  app.get('/readyz', async (req, res) => {
    const state = await ready().catch((err) => {
      log('error', 'readiness check failed', { error: err.message }); // the detail stays in the log
      return { ok: false, reason: 'a dependency check failed' };
    });
    res.status(state.ok ? 200 : 503).json(state.ok ? { status: 'ready' } : { status: 'not ready', reason: state.reason });
  });
  app.use('/vehicles', vehicleRoutes(createVehicleController(vehicles, log)));

  app.use((req, res) => res.status(404).json({ error: 'not found' }));
  app.use(createErrorHandler(log));
  return app;
}

// Starts listening. If that fails (the port is taken) the service stops instead of running on without its API.
function startHttp(app, port, log, exit = process.exit, host) {
  const onListen = (err) => {
    if (err) {
      log('error', 'cannot listen', { port, error: err.message });
      exit(1);
      return;
    }
    log('info', 'verification service listening', { port });
  };
  return host ? app.listen(port, host, onListen) : app.listen(port, onListen);
}

module.exports = { createApp, startHttp };
