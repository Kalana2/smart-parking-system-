# History Service (port 3003, Rust)

Turns events into **durable parking history** in Postgres (who parked where, from when to when, and every alert) and
serves it read-only. The aggregator answers "what is the lot like now"; this service answers "what happened".

| Event read | What it records |
|---|---|
| `slot.updated.v1`, occupied | opens a session for the slot; if one is open already, it stays and only its camera and track change (see *Handover*) |
| `slot.updated.v1`, free | closes the slot's open session at the time of the event |
| `slot.snapshot.v1` | closes sessions whose `free` was lost, and those of slots taken off the map |
| `vehicle.verified.v1` | puts the plate and whether it is registered on the vehicle's session; one `unregistered_parking` alert per session |
| `crash.detected.v1` | stores a `crash` alert |

## API

**The answers contain plates, which are personal data, and there is no login here.** The API gateway will add it; until
then compose publishes the port on localhost only, and only the Host names in `ALLOWED_HOSTS` are served (421 otherwise;
`/healthz` always answers). Requests are not logged, because a path can hold a plate.

| Method | Path | Answer |
|---|---|---|
| `GET` | `/sessions?slot_id=&from=&to=&limit=&before_id=` | `{ sessions: [session], next_before_id }` |
| `GET` | `/sessions/active` | `{ sessions: [session] }`, the cars parked now (at most 1000) |
| `GET` | `/vehicles/{plate}/sessions?from=&to=&limit=&before_id=` | as `/sessions`; `ABC-1234`, `abc 1234` and `ABC1234` are one plate |
| `GET` | `/alerts?type=&from=&to=&limit=&before_id=` | `{ alerts: [alert], next_before_id }`; `type` is `crash` or `unregistered_parking` |
| `GET` | `/healthz`, `/readyz` | `/readyz` is 503 until the broker is connected and the database is prepared, reachable and writable |

- session: `{ id, slot_id, camera_id, track_id, plate_number, registered, entry_time, exit_time }`. `registered` is `null`
  when no plate was read, which is not the same as `false`. `exit_time` is `null` while the car is parked.
- alert: `{ id, type, severity, camera_id, details, created_at }`. An `unregistered_parking` alert names the session and
  slot, not the plate.
- Lists are newest first, `limit` 1 to 100 (default 50). To go on, pass `next_before_id` as `before_id`; it is `null` when
  there is no more.
- `from` (included) and `to` (not included) are UTC times such as `2027-01-31T08:00:00Z`, at most 31 days apart, and
  compare with `entry_time` or `created_at`. With only one given, the other is 31 days away.
- A wrong, unknown or repeated parameter gets 400 with a reason, never a quietly unfiltered list.

```bash
curl 'http://localhost:3003/sessions?slot_id=A1&limit=10'
```

## How it behaves

- **One message at a time, in order**, from one durable queue, `history-service`: the order of a slot's events is what makes
  a session. A message is acknowledged after its transaction is committed.
- **Database down:** the same message is tried again (1, 2, 4 ... 30 seconds) until it is stored. It is not put back on the
  queue, where a later event of the same slot could overtake it. Events meanwhile wait on the broker.
- **Repeats are harmless.** An event delivered twice changes nothing: older events than the slot's latest change are
  ignored, and alerts have a unique `event_id`.
- **Handover.** Slot ids are lot-wide, and a slot can move from one camera to another, or its car can get a new track id,
  without a `free`. That is one stay: the session keeps its entry time and its plate, and takes the new camera and track. A
  plate stored earlier for the new track id is used only if the session has none and, on the same camera, only if it was read
  after the holder before was announced: detection that restarts gives low track ids out again.
- **A lost `free`** is repaired by the next snapshot: the session closes at the time the slot says it changed. A slot service
  that restarted no longer knows that time; then the session closes at the time of the first snapshot more than a minute
  after the session's latest change.
- **Clocks that differ.** A camera whose clock is a little behind can report a new car before the time the last one left. The
  stay is recorded from the moment the slot was free.
- **Plates.** A plate may be read before the car reaches its slot, so the latest reading per (`camera_id`, `track_id`) is
  kept for `PLATE_WINDOW_SEC` (10 minutes) and deleted by the first snapshot or reading after that; if an open session shows
  that plate anyway, after the session closes. A reading counts for a session only within that window of the time its camera
  and track were announced, because track ids are given out again after a restart.
- **Bad messages** are dropped with one log line: not JSON, not matching the schema, over 64 KB (256 KB for a snapshot), ids
  over 50 characters, numbers too large for the database, or dated before 1970 or more than 5 minutes ahead (such an event
  would outrank every real one). So is an event whose data the database refuses for good.
- **Messages that break the connection.** Broken AMQP properties fail inside the client library, before this service can drop
  the message. The queue is therefore a quorum queue with a delivery limit: a message that comes back a fifth time is moved to
  `history-service.dead` (the newest 1000 are kept, for 7 days). Until then, about 30 seconds, the queue waits. A good message can end
  there too, if the service is restarted five times while the database is down: look there if history is missing something.
- **Logs** are JSON lines and never contain plates: errors carry a code, not the database's message, which can quote values.
- **A database call without an answer** is given up after 15 seconds and its connection closed, so frozen connections cannot use
  up the pool. Postgres (14 or later) then ends the query within 5 seconds.
- If its consumer ever ends by mistake the process stops, so Docker starts it again instead of leaving it up but deaf.

## Database

The service owns `parking_sessions`, `track_plates` and `alerts`, and creates or upgrades them itself at start
(`migrations/`, safe to repeat). `infra/docker/postgres/init.sql` describes the same tables for a new volume; a test checks
that the two agree. The first migration also upgrades a database made by the older `init.sql`:

- one open session per slot instead of one per camera and slot; if a slot had several, the newest stays open and each
  older one is closed at the time the next began;
- `is_registered` becomes `NULL`, "unknown", for sessions without a plate, where it said "not registered";
- a new column, `holder_since`: when the camera and track now holding the slot were announced.

Preparing the tables gives up after waiting 10 seconds for a lock (someone's open transaction, say), logs it and tries again.

To change the tables, add a new numbered file in `migrations/`; never edit one that has run. Update `init.sql` with it.

## Limits

- A lost `occupied` cannot be rebuilt: a snapshot has no track id. That stay is missing from the history.
- If one car replaces another without a `free` between them (the camera only sees a new track id), both are one session, and
  the first plate stays unless the second car is read after it took the slot.
- If the slot service loses its saved state, a car that no camera reports again before the first snapshot counts as gone, and
  the rest of its stay is a second session or missing. The same can happen to a car whose frames arrive over a minute late.
- A handover to another camera can bring an earlier car's plate, if that camera reused the track id within 10 minutes.
- A plate counts from the time the verification service announced it. After an outage there, an old reading can look new and
  reach another car with the same track id.
- One instance only. A second copy would take messages out of order.
- History is kept forever. How long plates may be kept is still to be decided.
- A client that connects and never finishes its request is not disconnected. Only localhost and the compose network can do
  that; the gateway has to set the time limits for everyone else.
- A forged event within the 5-minute allowance can still change history; only a broker login per service closes that.

## Moving from an earlier build

RabbitMQ refuses a queue that is declared with other settings. If the log repeats `PRECONDITION_FAILED - inequivalent arg`, the
broker still has a queue from a build before the delivery limit. Stop the service, check that the queue is empty (events in it
would be lost), delete it, and start the service again:

```bash
docker compose exec rabbitmq rabbitmqctl list_queues name messages
docker compose exec rabbitmq rabbitmqctl delete_queue history-service --if-empty
docker compose exec rabbitmq rabbitmqctl delete_queue history-service.dead --if-empty
```

## Settings

See `.env.example`. Each number is checked at start, and a bad one stops the service with a reason. In compose the port is
`HISTORY_PORT` and the Host list `ALLOWED_HOSTS_HISTORY`.

## Code

| File | Holds |
|---|---|
| `src/history.rs` | the rules, with no database, broker or clock |
| `src/events.rs` | from bytes to a checked event |
| `src/store.rs` | Postgres: one transaction per event, and the queries of the API |
| `src/consumer.rs` | the broker connection and the retries |
| `src/http.rs` | the API |
| `src/config.rs`, `src/main.rs` | settings; start and stop. `history-service healthcheck` is the container's health check |

The source is compiled into the image, so after a change: `docker compose up --build history-service`.

## Tests

`cargo test` (or `make test-rust`). Tests that need Postgres or RabbitMQ print SKIPPED and pass without them. To run them, start
throwaway ones on free ports:

```bash
docker run -d --rm --name history-test-pg -e POSTGRES_PASSWORD=test -p 127.0.0.1::5432 postgres:16-alpine
docker run -d --rm --name history-test-mq -p 127.0.0.1::5672 rabbitmq:3-management-alpine
export TEST_DATABASE_URL="postgres://postgres:test@$(docker port history-test-pg 5432)/postgres"
export TEST_AMQP_URL="amqp://guest:guest@$(docker port history-test-mq 5672)"
cargo test
docker stop history-test-pg history-test-mq
```
