const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { createVerifier, ResultCache } = require('../src/services/verifier');
const { createValidators } = require('../src/messaging/schemas');
const { fakeRepository } = require('./helpers');

const SCHEMAS = path.join(__dirname, '..', '..', '..', 'shared', 'events');
const validators = createValidators({
  consumePath: path.join(SCHEMAS, 'plate.detected.v1.json'),
  publishPath: path.join(SCHEMAS, 'vehicle.verified.v1.json'),
});

const plateEvent = (over = {}) => ({
  event_id: 'b3e1a8af-4ae5-43da-9a0e-fb08e758b818', timestamp: '2026-01-01T00:00:00Z', frame_id: 7, camera_id: 'cam_01',
  track_id: 4, bbox: [1, 2, 3, 4], plate_text: 'abc-1234', confidence: 0.9, ...over,
});

function setup({ ttlSec = 60, vehicles = [{ plate_number: 'ABC1234', owner_name: 'John Silva', vehicle_type: 'car' }] } = {}) {
  const repo = fakeRepository(vehicles);
  const sent = [];
  let now = 1000;
  const verifier = createVerifier({
    repository: repo, publish: async (p) => { sent.push(p); }, ttlSec, now: () => now,
    uuid: () => 'c21fbcd2-acd7-4113-a55a-0bec9d0aab3a', clock: () => new Date('2026-01-01T00:00:05Z'),
  });
  return { repo, sent, verifier, advance: (sec) => { now += sec * 1000; } };
}

test('a registered plate is announced with its type, and never with its owner', async () => {
  const { verifier, sent } = setup();
  assert.equal(await verifier.handle(plateEvent()), 'published');
  assert.deepEqual(sent[0], {
    event_id: 'c21fbcd2-acd7-4113-a55a-0bec9d0aab3a', timestamp: '2026-01-01T00:00:05.000Z', camera_id: 'cam_01', track_id: 4,
    plate_number: 'ABC1234', registered: true, vehicle_type: 'car', plate_event_id: 'b3e1a8af-4ae5-43da-9a0e-fb08e758b818',
  });
  assert.equal(validators.validatePublish(sent[0]), null, 'matches vehicle.verified.v1');
  assert.doesNotMatch(JSON.stringify(sent[0]), /John|owner/i);
});

test('an unknown plate is announced as not registered', async () => {
  const { verifier, sent } = setup();
  await verifier.handle(plateEvent({ plate_text: 'ZZZ 9999' }));
  assert.deepEqual([sent[0].plate_number, sent[0].registered, sent[0].vehicle_type], ['ZZZ9999', false, null]);
  assert.equal(validators.validatePublish(sent[0]), null);
});

test('the same vehicle is announced once, then again after the time limit', async () => {
  const { verifier, sent, advance } = setup({ ttlSec: 60 });
  assert.equal(await verifier.handle(plateEvent()), 'published');
  advance(3);
  assert.equal(await verifier.handle(plateEvent({ event_id: '11111111-1111-4111-8111-111111111111' })), 'duplicate');
  advance(58);
  assert.equal(await verifier.handle(plateEvent()), 'published');
  assert.equal(sent.length, 2);
});

test('a changed answer is announced at once', async () => {
  const { verifier, sent, repo } = setup();
  await verifier.handle(plateEvent({ plate_text: 'NEW 0001' }));
  await repo.create({ plate_number: 'NEW0001', owner_name: null, vehicle_type: 'van' }); // registered a moment later
  assert.equal(await verifier.handle(plateEvent({ plate_text: 'NEW 0001' })), 'published');
  assert.deepEqual([sent[0].registered, sent[1].registered, sent[1].vehicle_type], [false, true, 'van']);
  await verifier.handle(plateEvent({ plate_text: 'ABC1234' })); // the OCR now reads another plate for the same track
  assert.equal(sent.length, 3);
});

test('vehicles are told apart by camera as well as track', async () => {
  const { verifier, sent } = setup();
  await verifier.handle(plateEvent({ camera_id: 'cam_01' }));
  await verifier.handle(plateEvent({ camera_id: 'cam_02' }));
  assert.equal(sent.length, 2);
});

test('text that cannot be a plate is ignored without touching the database', async () => {
  const { verifier, sent, repo } = setup();
  assert.equal(await verifier.handle(plateEvent({ plate_text: '---' })), 'ignored');
  assert.equal(await verifier.handle(plateEvent({ plate_text: 'සිංහල' })), 'ignored');
  assert.deepEqual([sent.length, repo.calls.length], [0, 0]);
});

test('a failure to look up or to publish is not remembered, so the retry is announced', async () => {
  const { verifier, sent, repo } = setup();
  const find = repo.findByPlate.bind(repo);
  repo.findByPlate = async () => { throw new Error('database down'); };
  await assert.rejects(verifier.handle(plateEvent()), /database down/);
  repo.findByPlate = find;
  const verifier2 = createVerifier({ repository: repo, publish: async () => { throw new Error('broker down'); }, ttlSec: 60 });
  await assert.rejects(verifier2.handle(plateEvent()), /broker down/);
  assert.equal(await verifier.handle(plateEvent()), 'published');
  assert.equal(sent.length, 1);
});

test('a retried event is announced under the same event_id, so consumers can recognise the copy', async () => {
  const repo = fakeRepository([{ plate_number: 'ABC1234', vehicle_type: 'car' }]);
  const ids = [];
  let fail = true;
  const verifier = createVerifier({ repository: repo, ttlSec: 60, publish: async (p) => { ids.push(p.event_id); if (fail) throw new Error('broker down'); } });
  await assert.rejects(verifier.handle(plateEvent()));
  await assert.rejects(verifier.handle(plateEvent()));
  fail = false;
  await verifier.handle(plateEvent());
  assert.equal(ids.length, 3);
  assert.equal(new Set(ids).size, 1);
  assert.match(ids[0], /^[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  const other = createVerifier({ repository: repo, ttlSec: 60, publish: async (p) => ids.push(p.event_id) });
  await other.handle(plateEvent({ event_id: '11111111-1111-4111-8111-111111111111' }));
  assert.notEqual(ids.at(-1), ids[0]); // a different plate event is a different announcement
});

test('events for one vehicle that arrive together are handled in order, and announced once', async () => {
  const repo = fakeRepository([{ plate_number: 'OLD111' }, { plate_number: 'NEW222' }]);
  const sent = [];
  const find = repo.findByPlate.bind(repo);
  repo.findByPlate = async (plate) => { if (plate === 'OLD111') await new Promise((r) => setTimeout(r, 40)); return find(plate); }; // the first lookup is slower
  const verifier = createVerifier({ repository: repo, ttlSec: 60, publish: async (p) => { sent.push(p.plate_number); } });
  const same = await Promise.all(Array.from({ length: 10 }, () => verifier.handle(plateEvent({ plate_text: 'OLD 111' }))));
  assert.deepEqual([same.filter((r) => r === 'published').length, sent.length], [1, 1]);
  sent.length = 0;
  await Promise.all([verifier.handle(plateEvent({ track_id: 8, plate_text: 'OLD 111' })), verifier.handle(plateEvent({ track_id: 8, plate_text: 'NEW 222' }))]);
  assert.deepEqual(sent, ['OLD111', 'NEW222']); // the reading that came first is announced first
});

test('a registered type outside the allowed list is announced as unknown, not lost', async () => {
  const { verifier, sent } = setup({ vehicles: [{ plate_number: 'ABC1234', vehicle_type: 'Car' }] }); // written outside the API
  assert.equal(await verifier.handle(plateEvent()), 'published');
  assert.deepEqual([sent[0].registered, sent[0].vehicle_type], [true, null]);
  assert.equal(validators.validatePublish(sent[0]), null);
});

test('the memory of announced vehicles is bounded', () => {
  const now = 0;
  const cache = new ResultCache({ ttlSec: 60, maxSize: 3, now: () => now });
  for (let i = 0; i < 10; i++) cache.remember(`cam:${i}`, { plate: 'ABC1234', registered: true, type: 'car' });
  assert.equal(cache.size(), 3);
  assert.equal(cache.isRepeat('cam:0', { plate: 'ABC1234', registered: true, type: 'car' }), false); // the oldest were dropped
  assert.equal(cache.isRepeat('cam:9', { plate: 'ABC1234', registered: true, type: 'car' }), true);
});

test('with a time limit of zero every plate event is announced', async () => {
  const { verifier, sent } = setup({ ttlSec: 0 });
  await verifier.handle(plateEvent());
  await verifier.handle(plateEvent());
  assert.equal(sent.length, 2);
});
