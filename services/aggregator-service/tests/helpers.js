'use strict';

// Valid sample events, one per key this service reads.
const slot = (over = {}) => ({
  event_id: '00000000-0000-4000-8000-000000000001', timestamp: '2026-12-29T10:00:00Z', camera_id: 'cam1',
  slot_id: 'A1', status: 'occupied', track_id: 1, iou_score: 0.8, ...over,
});
const gap = (over = {}) => ({
  event_id: '00000000-0000-4000-8000-000000000002', timestamp: '2026-12-29T10:00:00Z', camera_id: 'cam1', slot_id: 'g1',
  location: [0, 0, 10, 10], status: 'free', vehicle_fit: 'car', stable_since: '2026-12-29T09:59:00Z', ...over,
});
const verified = (over = {}) => ({
  event_id: '00000000-0000-4000-8000-000000000003', timestamp: '2026-12-29T10:00:00Z', camera_id: 'cam1', track_id: 7,
  plate_number: 'ABC1234', registered: false, vehicle_type: null, ...over,
});
const crash = (over = {}) => ({
  event_id: '00000000-0000-4000-8000-000000000004', timestamp: '2026-12-29T10:00:00Z', camera_id: 'cam1',
  track_ids: [1, 2], severity: 'high', location: [5, 5], reason: 'overlap', ...over,
});

// A fixed "now" after every fixture time: events dated past now() + 5 minutes are ignored as forged.
const LATER = Date.parse('2028-01-01T00:00:00Z');

module.exports = { slot, gap, verified, crash, LATER };
