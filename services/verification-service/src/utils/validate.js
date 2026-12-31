'use strict';

const { normalizePlate } = require('./plate');
const { ValidationError } = require('./errors');

const VEHICLE_TYPES = ['motorcycle', 'car', 'van', 'bus', 'truck'];
const FIELDS = new Set(['plate_number', 'owner_name', 'vehicle_type']);
const MAX_OWNER = 100;
const MAX_LIMIT = 100;
const MAX_OFFSET = 1_000_000;

// Checks and cleans a vehicle from a request body. With { update: true } only the fields given are returned.
function parseVehicle(body, { update = false } = {}) {
  if (body === null || typeof body !== 'object' || Array.isArray(body)) {
    throw new ValidationError(['body must be a JSON object']);
  }
  const problems = [];
  const out = {};
  for (const key of Object.keys(body)) {
    if (!FIELDS.has(key)) problems.push(`unknown field: ${key}`);
  }

  if (update) {
    if ('plate_number' in body) problems.push('plate_number cannot be changed: delete the vehicle and register it again');
  } else {
    const plate = normalizePlate(body.plate_number);
    if (plate === null) problems.push('plate_number must be 2-20 letters A-Z or digits (spaces, dashes, dots and underscores are ignored; other characters are not allowed)');
    out.plate_number = plate;
  }

  if ('owner_name' in body || !update) {
    const owner = body.owner_name === undefined ? null : body.owner_name;
    if (owner === null) {
      out.owner_name = null;
    } else if (typeof owner !== 'string') {
      problems.push('owner_name must be text or null');
    } else {
      const trimmed = owner.trim();
      // eslint-disable-next-line no-control-regex -- control characters are what this refuses
      if (trimmed.length < 1 || trimmed.length > MAX_OWNER || /[\u0000-\u001f\u007f-\u009f\u200e\u200f\u202a-\u202e\u2066-\u2069]/.test(trimmed)) {
        problems.push(`owner_name must be 1-${MAX_OWNER} characters without control characters (use null for none)`);
      }
      out.owner_name = trimmed;
    }
  }

  if ('vehicle_type' in body || !update) {
    const type = body.vehicle_type === undefined ? null : body.vehicle_type;
    if (type !== null && !VEHICLE_TYPES.includes(type)) problems.push(`vehicle_type must be one of ${VEHICLE_TYPES.join(', ')} or null`);
    out.vehicle_type = type;
  }

  if (update && !('owner_name' in body) && !('vehicle_type' in body)) problems.push('nothing to update: give owner_name or vehicle_type');
  if (problems.length) throw new ValidationError(problems);
  return out;
}

function wholeNumber(value, name, fallback, min, max, problems) {
  if (value === undefined) return fallback;
  if (typeof value !== 'string' || !/^\d{1,9}$/.test(value) || Number(value) < min || Number(value) > max) {
    problems.push(`${name} must be a whole number from ${min} to ${max}`);
    return fallback;
  }
  return Number(value);
}

function parseListQuery(query) {
  const problems = [];
  const limit = wholeNumber(query.limit, 'limit', 50, 1, MAX_LIMIT, problems);
  const offset = wholeNumber(query.offset, 'offset', 0, 0, MAX_OFFSET, problems);
  if (problems.length) throw new ValidationError(problems);
  return { limit, offset };
}

module.exports = { parseVehicle, parseListQuery, VEHICLE_TYPES };
