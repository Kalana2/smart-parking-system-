# Aggregator Service (port 3002)

Keeps the **live picture of the lot** in memory, built only from events, and serves it read-only over HTTP for the
dashboard and the API gateway.

| Event read | What it changes |
|---|---|
| `slot.updated.v1` | the status of one marked slot, keyed by (`camera_id`, `slot_id`) |
| `dynamic.slot.detected.v1` | a free or taken gap between parked cars, keyed by (`camera_id`, `slot_id`) |
| `vehicle.verified.v1` | whether a vehicle, keyed by (`camera_id`, `track_id`), is registered. **The plate is not kept** |
| `crash.detected.v1` | the list of recent crash alerts |

## API

No login here: the API gateway adds it later, so compose publishes the port on localhost only, and only the Host names
in `ALLOWED_HOSTS` are served (421 otherwise; `/healthz` always answers).

| Method | Path | Answer |
|---|---|---|
| `GET` | `/summary` | `{ updated_at, slots: { total, occupied, free, by_camera }, free_gaps: { total, by_fit }, vehicles: { registered, unregistered }, crashes: { recent } }` |
| `GET` | `/slots` | `{ slots: [slot.updated events] }`, the latest per slot |
| `GET` | `/gaps` | `{ gaps: [dynamic.slot.detected events] }`, free gaps seen in the last `GAP_TTL_SEC` |
| `GET` | `/alerts` | `{ crashes: [newest first], unregistered_vehicles: [{ camera_id, track_id, timestamp }] }` |
| `GET` | `/healthz`, `/readyz` | `/readyz` is 503 while the broker is not connected |

## How it behaves

- One durable queue, `aggregator-service`, bound to the four keys. Each message is checked against the schema of its
  routing key; anything invalid, not JSON or over 64 KB is dropped with one log line. Messages are always acknowledged:
  the work is in memory, so a retry could only repeat a bad message.
- **Idempotent and ordered by event time**: a redelivered event changes nothing, and an event older than the one held
  for the same key is ignored, so a late message cannot move a slot back.
- A gap is announced only while it exists; nothing says it closed. A gap not seen again for `GAP_TTL_SEC` (120) is
  dropped.
- Bounded memory: at most `MAX_ALERTS` (50) crashes and `MAX_VEHICLES` (5000) vehicles, the oldest dropped first.

## Limits

- **State lives in the process.** After a restart the picture is empty until events arrive again. A slot whose status
  does not change sends no new event, so it stays unknown until it does. The durable queue only replays what arrived
  while the service was down.
- One instance only: the queue hands each message to one consumer, so two copies would each see only part of the events.

## Settings

See `.env.example`. Logs are JSON lines and never contain plates.

## Tests

`npm test` (node:test, no services needed).
