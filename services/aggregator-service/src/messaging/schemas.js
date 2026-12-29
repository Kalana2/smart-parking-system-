'use strict';

const fs = require('node:fs');
const path = require('node:path');
const Ajv2020 = require('ajv/dist/2020');
const addFormats = require('ajv-formats');

// The events this service reads: routing key = schema file name. Returns key -> validator (null, or a list of problems).
const KEYS = ['slot.updated.v1', 'slot.snapshot.v1', 'dynamic.slot.detected.v1', 'vehicle.verified.v1', 'crash.detected.v1'];

function createValidators(schemaDir) {
  const ajv = new Ajv2020();
  addFormats(ajv);
  const validators = {};
  for (const k of KEYS) {
    const validate = ajv.compile(JSON.parse(fs.readFileSync(path.join(schemaDir, `${k}.json`), 'utf8')));
    validators[k] = (data) => (validate(data) ? null : validate.errors.map((e) => `${e.instancePath || '/'} ${e.message}`));
  }
  return validators;
}

module.exports = { createValidators, KEYS };
