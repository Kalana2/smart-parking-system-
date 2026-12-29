'use strict';
const { DuplicateError, NotFoundError } = require('../src/utils/errors');

// The repository's behaviour, in memory: the same results and the same errors as the pg one.
function fakeRepository(initial = []) {
  let nextId = 1;
  const rows = new Map(initial.map((v) => [v.plate_number, { id: nextId++, owner_name: null, vehicle_type: null, created_at: new Date(0), updated_at: new Date(0), ...v }]));
  return {
    rows,
    calls: [],
    async tableExists() { return true; },
    async findByPlate(plate) { this.calls.push(['findByPlate', plate]); return rows.get(plate) || null; },
    async list({ limit, offset }) {
      const all = [...rows.values()].sort((a, b) => a.plate_number.localeCompare(b.plate_number));
      return { items: all.slice(offset, offset + limit), total: all.length };
    },
    async create(v) {
      if (rows.has(v.plate_number)) throw new DuplicateError(`vehicle ${v.plate_number}`);
      const row = { id: nextId++, ...v, created_at: new Date(), updated_at: new Date() };
      rows.set(v.plate_number, row);
      return row;
    },
    async update(plate, fields) {
      if (!rows.has(plate)) throw new NotFoundError(`vehicle ${plate}`);
      const row = Object.assign(rows.get(plate), fields, { updated_at: new Date() });
      return row;
    },
    async remove(plate) {
      const row = rows.get(plate);
      if (!row) throw new NotFoundError(`vehicle ${plate}`);
      rows.delete(plate);
      return row.id;
    },
  };
}

async function listen(app) {
  const server = await new Promise((resolve) => { const s = app.listen(0, '127.0.0.1', () => resolve(s)); });
  const base = `http://127.0.0.1:${server.address().port}`;
  const call = async (method, path, body, headers = {}) => {
    const init = { method, headers: { ...headers } };
    if (body !== undefined) {
      init.body = typeof body === 'string' ? body : JSON.stringify(body);
      init.headers['content-type'] = init.headers['content-type'] || 'application/json';
    }
    const res = await fetch(base + path, init);
    const text = await res.text();
    return { status: res.status, body: text ? JSON.parse(text) : null };
  };
  return { call, close: () => new Promise((resolve) => server.close(resolve)) };
}

module.exports = { fakeRepository, listen };
