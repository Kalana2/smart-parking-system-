'use strict';

// Preloaded with `node -r` by index.test.js: replaces amqplib with a broker that delivers one slot event.
const Module = require('node:module');
const { EventEmitter } = require('node:events');
const { slot } = require('./helpers');

const connect = async () => {
  const connection = new EventEmitter();
  const channel = Object.assign(new EventEmitter(), {
    assertExchange: async () => {},
    assertQueue: async () => {},
    bindQueue: async () => {},
    prefetch: async () => {},
    consume: async (queue, handler) => {
      setImmediate(() => handler({ content: Buffer.from(JSON.stringify(slot())), fields: { routingKey: 'slot.updated.v1' } }));
    },
    ack: () => {},
  });
  connection.createChannel = async () => channel;
  connection.close = async () => { connection.emit('close'); };
  return connection;
};

const load = Module._load;
Module._load = function fakeLoad(request, ...rest) {
  return request === 'amqplib' ? { connect } : load.call(this, request, ...rest);
};
