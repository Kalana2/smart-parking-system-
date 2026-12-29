# Aggregator Service (port 3002)

Keeps the **live picture of the lot** in memory, built only from events, and serves it read-only over HTTP for the
dashboard and the API gateway.

| Event read | What it changes |
|---|---|
| `slot.updated.v1` | the status of one marked slot, keyed by `slot_id` (ids are lot-wide; `camera_id` is the camera holding it now) |
| `slot.snapshot.v1` | every slot on the map, sent by the slot service at start and every minute: fills in slots that never changed while the aggregator listened, and removes slots taken off the map |
| `dynamic.slot.detected.v1` | a free or taken gap between parked cars, keyed by (`camera_id`, `slot_id`) |
| `vehicle.verified.v1` | whether a vehicle, keyed by (`camera_id`, `track_id`), is registered. **The plate is not kept, not even in memory** |
| `crash.detected.v1` | the list of recent crash alerts |

## API

No login here: the API gateway adds it later, so compose publishes the port on localhost only, and only the Host names
in `ALLOWED_HOSTS` are served (421 otherwise; `/healthz` always answers).

| Method | Path | Answer |
|---|---|---|
| `GET` | `/summary` | `{ updated_at, slots: { total, occupied, free, by_camera: { camera: occupied slots } }, free_gaps: { total, by_fit }, vehicles: { registered, unregistered }, crashes: { recent } }` |
| `GET` | `/slots` | `{ slots: [{ slot_id, status, camera_id (null when free), timestamp }] }` |
| `GET` | `/gaps` | `{ gaps: [dynamic.slot.detected events] }`, the gaps free now |
| `GET` | `/alerts` | `{ crashes: [newest first], unregistered_vehicles: [{ camera_id, track_id, timestamp }] }` |
| `GET` | `/healthz`, `/readyz` | `/readyz` is 503 while the broker is not connected |

## How it behaves

- One durable queue, `aggregator-service`, bound to the five keys. Each message is checked against the schema of its
  routing key; anything invalid, not JSON or too big (64 KB, 256 KB for a snapshot) is dropped with one log line. Messages are always acknowledged:
  the work is in memory, so a retry could only repeat a bad message.
- **Idempotent and ordered by event time**: a redelivered event changes nothing, and an event older than the one held
  for the same key is ignored, so a late message cannot move a slot back.
- A slot can move from one camera to another (a handover) without a `free` from the first: it is one slot, counted
  under the camera that sent its latest event.
- A gap is announced `free` once and `taken` when it goes; it is free until then. In case a `taken` was lost (the
  dynamic-slot service restarted), a gap is also dropped `GAP_TTL_SEC` (6 hours) after its last event.
- A vehicle counts, and an unregistered one is listed in `/alerts`, for `VEHICLE_TTL_SEC` (1 hour) after it was last
  verified.
- Bounded memory: at most `MAX_ALERTS` (50) crashes and `MAX_VEHICLES` (5000) vehicles, the oldest dropped first;
  expired entries are removed on every event, not only when someone reads.
- `updated_at` is the time of the last event that changed something.
- **Against forged events** (anyone who can publish to the broker): ids over 50 characters are dropped, an event dated
  more than 5 minutes ahead of this service's clock is ignored (it would otherwise outrank every real one until a
  restart), times over 40 characters are dropped, and there are at most 1000 slots (plus those a snapshot lists) and
  5000 gaps. Within the 5-minute allowance a forged event can still hide a slot change or crash alerts for up to
  5 minutes; only per-service broker logins close that.

## Limits

- **Up to a minute to fill in.** After a start or restart, slots that have not changed are known once the next
  snapshot arrives (`SNAPSHOT_INTERVAL_SEC` in the slot service, 60); `/readyz` already says ready before that.
- One instance only: the queue hands each message to one consumer, so two copies would each see only part of the events.

## Settings

See `.env.example`. Logs are JSON lines and never contain plates.

## Tests

`npm test` (node:test, no services needed).
