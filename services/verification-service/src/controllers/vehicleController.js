'use strict';

// Express 5 passes a rejected promise to the error handler, so these need no try/catch.
function createVehicleController(vehicles) {
  return {
    register: async (req, res) => res.status(201).json(await vehicles.register(req.body)),
    list: async (req, res) => res.json(await vehicles.list(req.query)),
    get: async (req, res) => res.json(await vehicles.get(req.params.plate)),
    change: async (req, res) => res.json(await vehicles.change(req.params.plate, req.body)),
    remove: async (req, res) => { await vehicles.remove(req.params.plate); res.status(204).end(); },
  };
}

module.exports = { createVehicleController };
