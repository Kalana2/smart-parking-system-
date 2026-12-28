// Needs a Postgres with infra/docker/postgres/init.sql loaded: TEST_DATABASE_URL=postgres://user:pass@host:port/db npm test
const test = require('node:test');
const assert = require('node:assert/strict');
const { createVehicleRepository } = require('../src/models/Vehicle');
const { DuplicateError, NotFoundError } = require('../src/utils/errors');

const url = process.env.TEST_DATABASE_URL;
const skip = url ? false : 'set TEST_DATABASE_URL to run against a real Postgres';

test('the vehicles table in a real database', { skip }, async (t) => {
  const { Pool } = require('pg');
  const pool = new Pool({ connectionString: url, max: 2 });
  t.after(() => pool.end());
  const repo = createVehicleRepository(pool);
  await pool.query("DELETE FROM vehicles WHERE plate_number LIKE 'TEST%'");

  await t.test('readiness sees the table', async () => assert.equal(await repo.tableExists(), true));

  await t.test('create, read, list, update, delete', async () => {
    const created = await repo.create({ plate_number: 'TEST0001', owner_name: 'Ann', vehicle_type: 'car' });
    assert.equal(created.plate_number, 'TEST0001');
    assert.equal(typeof created.id, 'number');
    assert.equal((await repo.findByPlate('TEST0001')).owner_name, 'Ann');
    const listed = await repo.list({ limit: 100, offset: 0 });
    assert.ok(listed.items.some((v) => v.plate_number === 'TEST0001') && listed.total >= 1);
    const updated = await repo.update('TEST0001', { owner_name: null, vehicle_type: 'van' });
    assert.deepEqual([updated.owner_name, updated.vehicle_type], [null, 'van']);
    assert.ok(new Date(updated.updated_at) >= new Date(created.updated_at));
    assert.equal(await repo.remove('TEST0001'), created.id);
    assert.equal(await repo.findByPlate('TEST0001'), null);
  });

  await t.test('a second registration of the same plate is a DuplicateError', async () => {
    await repo.create({ plate_number: 'TEST0002', owner_name: null, vehicle_type: null });
    await assert.rejects(repo.create({ plate_number: 'TEST0002', owner_name: null, vehicle_type: null }), DuplicateError);
    await repo.remove('TEST0002');
  });

  await t.test('updating or deleting a plate that is not there is a NotFoundError', async () => {
    await assert.rejects(repo.update('TEST9999', { owner_name: 'x' }), NotFoundError);
    await assert.rejects(repo.remove('TEST9999'), NotFoundError);
  });

  await t.test('values are parameters, never part of the SQL', async () => {
    const odd = "TEST'; DROP TABLE vehicles;--";
    assert.equal(await repo.findByPlate(odd), null);
    await repo.create({ plate_number: 'TEST0003', owner_name: "Robert'); DROP TABLE vehicles;--", vehicle_type: null });
    assert.equal((await repo.findByPlate('TEST0003')).owner_name, "Robert'); DROP TABLE vehicles;--");
    await repo.remove('TEST0003');
    assert.equal(await repo.tableExists(), true);
  });

  await t.test('an unreachable column is never built from input', async () => {
    await repo.create({ plate_number: 'TEST0004', owner_name: 'x', vehicle_type: null });
    const result = await repo.update('TEST0004', { owner_name: 'y', 'plate_number = \'HACK\' --': 'z' }).catch((e) => e);
    assert.equal((await repo.findByPlate('HACK')), null);
    assert.ok(result instanceof Error || result.owner_name === 'y');
    await repo.remove('TEST0004');
  });
});
