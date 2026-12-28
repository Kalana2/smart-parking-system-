'use strict';

const fs = require('node:fs');
const Ajv2020 = require('ajv/dist/2020');
const addFormats = require('ajv-formats');

// The shared JSON Schemas every service validates against. Each validator returns null, or a list of problems.
function createValidators({ consumePath, publishPath }) {
  const ajv = new Ajv2020(); // stops at the first problem: reporting every one of a huge array's items costs memory
  addFormats(ajv);
  const compile = (file) => {
    const validate = ajv.compile(JSON.parse(fs.readFileSync(file, 'utf8')));
    return (data) => (validate(data) ? null : validate.errors.map((e) => `${e.instancePath || '/'} ${e.message}`));
  };
  return { validateConsume: compile(consumePath), validatePublish: compile(publishPath) };
}

module.exports = { createValidators };
