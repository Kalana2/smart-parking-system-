'use strict';

const { normalizePlate } = require('../utils/plate');
const { parseVehicle, parseListQuery } = require('../utils/validate');
const { NotFoundError } = require('../utils/errors');

// The registry: checks input, then asks the repository.
function createVehicleService(repository) {
  const plateFromUrl = (text) => {
    const plate = normalizePlate(text);
    if (plate === null) throw new NotFoundError('vehicle'); // not a possible plate, so not registered
    return plate;
  };

  return {
    register: (body) => repository.create(parseVehicle(body)),

    async get(text) {
      const vehicle = await repository.findByPlate(plateFromUrl(text));
      if (!vehicle) throw new NotFoundError('vehicle');
      return vehicle;
    },

    async list(query) {
      const { limit, offset } = parseListQuery(query);
      const { items, total } = await repository.list({ limit, offset });
      return { items, total, limit, offset };
    },

    change: (text, body) => repository.update(plateFromUrl(text), parseVehicle(body, { update: true })),

    remove: (text) => repository.remove(plateFromUrl(text)),
  };
}

module.exports = { createVehicleService };
