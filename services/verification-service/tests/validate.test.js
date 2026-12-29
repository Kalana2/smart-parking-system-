const test = require('node:test');
const assert = require('node:assert/strict');
const { parseVehicle, parseListQuery } = require('../src/utils/validate');
const { ValidationError } = require('../src/utils/errors');

const fails = (fn) => assert.throws(fn, ValidationError);

test('a complete vehicle is cleaned and accepted', () => {
  assert.deepEqual(
    parseVehicle({ plate_number: 'abc-1234', owner_name: '  John Silva ', vehicle_type: 'car' }),
    { plate_number: 'ABC1234', owner_name: 'John Silva', vehicle_type: 'car' },
  );
});

test('owner and type are optional and may be null', () => {
  assert.deepEqual(parseVehicle({ plate_number: 'ABC1234' }), { plate_number: 'ABC1234', owner_name: null, vehicle_type: null });
  assert.deepEqual(parseVehicle({ plate_number: 'ABC1234', owner_name: null, vehicle_type: null }), { plate_number: 'ABC1234', owner_name: null, vehicle_type: null });
});

test('bad bodies are refused with the reasons', () => {
  for (const body of [null, undefined, 'x', 5, [], [{ plate_number: 'ABC1234' }]]) fails(() => parseVehicle(body));
  fails(() => parseVehicle({}));
  fails(() => parseVehicle({ plate_number: '---' }));
  fails(() => parseVehicle({ plate_number: 'ABC1234', vehicle_type: 'tank' }));
  fails(() => parseVehicle({ plate_number: 'ABC1234', owner_name: 'x'.repeat(101) }));
  fails(() => parseVehicle({ plate_number: 'ABC1234', owner_name: '' }));
  fails(() => parseVehicle({ plate_number: 'ABC1234', owner_name: 'bad\u0000name' }));
  fails(() => parseVehicle({ plate_number: 'ABC1234', owner_name: 42 }));
  fails(() => parseVehicle({ plate_number: 'ABC1234', owner_name: 'John\u202Eevil' })); // text-direction override
  fails(() => parseVehicle({ plate_number: 'ABC1234', owner_name: 'John\u0085Silva' })); // a C1 control character
  fails(() => parseVehicle({ plate_number: 'ABC1234', colour: 'red' }));
  fails(() => parseVehicle({ plate_number: 'ABC1234', __proto__: { x: 1 }, constructor: 1 }));
  try { parseVehicle({ plate_number: 'ABC1234', vehicle_type: 'tank', colour: 'red' }); } catch (e) { assert.equal(e.details.length, 2); }
});

test('an update carries only the fields to change, and never the plate', () => {
  assert.deepEqual(parseVehicle({ owner_name: 'New Owner' }, { update: true }), { owner_name: 'New Owner' });
  assert.deepEqual(parseVehicle({ vehicle_type: null }, { update: true }), { vehicle_type: null });
  fails(() => parseVehicle({}, { update: true }));
  fails(() => parseVehicle({ plate_number: 'XYZ9999' }, { update: true }));
});

test('a plate with letters from another alphabet is refused instead of being quietly shortened', () => {
  fails(() => parseVehicle({ plate_number: 'ABÇ1234' }));
  fails(() => parseVehicle({ plate_number: 'AB/1234' }));
});

test('list paging is capped and must be whole numbers', () => {
  assert.deepEqual(parseListQuery({}), { limit: 50, offset: 0 });
  assert.deepEqual(parseListQuery({ limit: '100', offset: '20' }), { limit: 100, offset: 20 });
  for (const q of [{ limit: '101' }, { limit: '0' }, { limit: '-1' }, { limit: '1.5' }, { limit: 'abc' }, { offset: '-1' }, { offset: '1e9' }, { limit: ['1', '2'] }]) fails(() => parseListQuery(q));
});
