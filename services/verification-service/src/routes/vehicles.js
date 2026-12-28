'use strict';

const express = require('express');

function vehicleRoutes(controller) {
  const router = express.Router();
  router.route('/').post(controller.register).get(controller.list);
  router.route('/:plate').get(controller.get).put(controller.change).delete(controller.remove);
  return router;
}

module.exports = { vehicleRoutes };
