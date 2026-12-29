'use strict';

const { ValidationError, NotFoundError, DuplicateError } = require('../utils/errors');

function createErrorHandler(log) {
  // Express recognises an error handler by its four parameters.
  // eslint-disable-next-line no-unused-vars
  return (err, req, res, next) => {
    if (err instanceof ValidationError) return res.status(422).json({ error: 'validation failed', details: err.details });
    if (err instanceof NotFoundError) return res.status(404).json({ error: err.message });
    if (err instanceof DuplicateError) return res.status(409).json({ error: err.message });
    if (err.type === 'entity.parse.failed') return res.status(400).json({ error: 'the body is not valid JSON' });
    if (err.type === 'entity.too.large') return res.status(413).json({ error: 'the body is too large' });
    // A mistake by the client (a bad percent-encoding, an unsupported charset) is theirs, not a server error.
    const status = err.status || err.statusCode;
    if (Number.isInteger(status) && status >= 400 && status < 500) return res.status(status).json({ error: 'bad request' });
    // The path is left out of the log: it holds the plate.
    log('error', 'request failed', { method: req.method, error: err.message });
    return res.status(500).json({ error: 'internal error' });
  };
}

module.exports = { createErrorHandler };
