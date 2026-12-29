'use strict';

// Express 5 passes a rejected promise to the error handler, so these need no try/catch.
// Every change is logged with the row number only: who is registered is personal data, but that it changed is not.
function createVehicleController(vehicles, log) {
  return {
    register: async (req, res) => {
      const vehicle = await vehicles.register(req.body);
      log('info', 'vehicle registered', { id: vehicle.id });
      res.status(201).json(vehicle);
    },
    list: async (req, res) => res.json(await vehicles.list(req.query)),
    get: async (req, res) => res.json(await vehicles.get(req.params.plate)),
    change: async (req, res) => {
      const vehicle = await vehicles.change(req.params.plate, req.body);
      log('info', 'vehicle changed', { id: vehicle.id });
      res.json(vehicle);
    },
    remove: async (req, res) => {
      const id = await vehicles.remove(req.params.plate);
      log('info', 'vehicle removed', { id });
      res.status(204).end();
    },
  };
}

module.exports = { createVehicleController };
