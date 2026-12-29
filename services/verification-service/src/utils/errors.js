'use strict';

class ValidationError extends Error {
  constructor(details) {
    super(details.join('; '));
    this.name = 'ValidationError';
    this.details = details;
  }
}

class NotFoundError extends Error {
  constructor(what) {
    super(`${what} not found`);
    this.name = 'NotFoundError';
  }
}

class DuplicateError extends Error {
  constructor(what) {
    super(`${what} already exists`);
    this.name = 'DuplicateError';
  }
}

// A message that can never be processed, however often it is retried: it is dropped, not requeued.
class PermanentError extends Error {
  constructor(message) {
    super(message);
    this.name = 'PermanentError';
  }
}

module.exports = { ValidationError, NotFoundError, DuplicateError, PermanentError };
