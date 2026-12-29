'use strict';

const { DuplicateError, NotFoundError } = require('../utils/errors');

const COLUMNS = 'id, plate_number, owner_name, vehicle_type, created_at, updated_at';
const UPDATABLE = ['owner_name', 'vehicle_type']; // the only columns an update may set; never built from request keys
const UNIQUE_VIOLATION = '23505';

// The vehicles table, with every value passed as a parameter.
function createVehicleRepository(pool) {
  return {
    async tableExists() {
      const { rows } = await pool.query("SELECT to_regclass('public.vehicles') IS NOT NULL AS found");
      return rows[0].found;
    },

    async findByPlate(plate) {
      const { rows } = await pool.query(`SELECT ${COLUMNS} FROM vehicles WHERE plate_number = $1`, [plate]);
      return rows[0] || null;
    },

    async list({ limit, offset }) {
      const [page, count] = await Promise.all([
        pool.query(`SELECT ${COLUMNS} FROM vehicles ORDER BY plate_number LIMIT $1 OFFSET $2`, [limit, offset]),
        pool.query('SELECT count(*)::int AS total FROM vehicles'),
      ]);
      return { items: page.rows, total: count.rows[0].total };
    },

    async create({ plate_number, owner_name, vehicle_type }) {
      try {
        const { rows } = await pool.query(
          `INSERT INTO vehicles (plate_number, owner_name, vehicle_type) VALUES ($1, $2, $3) RETURNING ${COLUMNS}`,
          [plate_number, owner_name, vehicle_type],
        );
        return rows[0];
      } catch (err) {
        if (err.code === UNIQUE_VIOLATION) throw new DuplicateError(`vehicle ${plate_number}`);
        throw err;
      }
    },

    async update(plate, fields) {
      const columns = UPDATABLE.filter((column) => column in fields);
      if (columns.length === 0) throw new Error('update called with nothing to change');
      const assignments = columns.map((column, i) => `${column} = $${i + 2}`);
      const { rows } = await pool.query(
        `UPDATE vehicles SET ${assignments.join(', ')}, updated_at = NOW() WHERE plate_number = $1 RETURNING ${COLUMNS}`,
        [plate, ...columns.map((column) => fields[column])],
      );
      if (rows.length === 0) throw new NotFoundError(`vehicle ${plate}`);
      return rows[0];
    },

    async remove(plate) {
      const { rows } = await pool.query('DELETE FROM vehicles WHERE plate_number = $1 RETURNING id', [plate]);
      if (rows.length === 0) throw new NotFoundError(`vehicle ${plate}`);
      return rows[0].id;
    },
  };
}

module.exports = { createVehicleRepository };
