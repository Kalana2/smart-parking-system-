'use strict';

const express = require('express');
const { log: defaultLog } = require('./utils/logger');

const hostName = (header) => {
  const match = /^(\[[^\]]+\]|[^:]+)(?::\d+)?$/.exec(header || '');
  return match ? match[1].toLowerCase() : '';
};

// Read-only. No plates or owners are held, so nothing here is personal data; the Host check is still kept until the
// gateway adds login, so a web page cannot reach this through a name it controls (DNS rebinding).
function createApp({ state, ready, log = defaultLog, allowedHosts = ['localhost', '127.0.0.1', '[::1]', 'aggregator-service'] }) {
  // CSRF needs credentials the browser sends by itself; read-only GETs and no cookies: there is nothing for a forged cross-site request to do or ride on.
  const app = express(); // nosemgrep: javascript.express.security.audit.express-check-csurf-middleware-usage.express-check-csurf-middleware-usage
  app.disable('x-powered-by');
  app.get('/healthz', (req, res) => res.json({ status: 'ok' })); // before the Host check: the container's own health check must get through
  app.use((req, res, next) => (allowedHosts.includes(hostName(req.headers.host))
    ? next()
    : res.status(421).json({ error: 'unknown host' })));

  app.get('/readyz', (req, res) => {
    const ok = ready();
    res.status(ok ? 200 : 503).json(ok ? { status: 'ready' } : { status: 'not ready', reason: 'the message broker is not connected' });
  });
  app.get('/summary', (req, res) => res.json(state.summary()));
  app.get('/slots', (req, res) => res.json({ slots: state.slots() }));
  app.get('/gaps', (req, res) => res.json({ gaps: state.gaps() }));
  app.get('/alerts', (req, res) => res.json({ crashes: state.crashes(), unregistered_vehicles: state.unregistered() }));

  app.use((req, res) => res.status(404).json({ error: 'not found' }));
  // eslint-disable-next-line no-unused-vars
  app.use((err, req, res, next) => {
    log('error', 'request failed', { method: req.method, error: err.message });
    res.status(500).json({ error: 'internal error' });
  });
  return app;
}

function startHttp(app, port, log, exit = process.exit, host) {
  const onListen = (err) => {
    if (err) {
      log('error', 'cannot listen', { port, error: err.message });
      exit(1);
      return;
    }
    log('info', 'aggregator service listening', { port });
  };
  return host ? app.listen(port, host, onListen) : app.listen(port, onListen);
}

module.exports = { createApp, startHttp };
