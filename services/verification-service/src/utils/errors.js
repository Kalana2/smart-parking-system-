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

module.exports = { ValidationError, NotFoundError, DuplicateError };
