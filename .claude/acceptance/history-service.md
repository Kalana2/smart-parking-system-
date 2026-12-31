# Acceptance: history-service (Rust)

Turns events into durable parking history in Postgres and serves it read-only on port 3003.
Times are UTC. "Session" = one row of `parking_sessions`.

## Sessions from slot.updated.v1

1. `occupied` for a slot with no open session opens one: slot, camera, track, entry = event time, no exit, plate unknown.
2. `occupied` for a slot that already has an open session (a handover to another camera, or a new track id on the same
   camera) keeps that session and updates its camera and track. No second open session exists for a slot, ever.
3. `free` closes the slot's open session with exit = event time.
4. A `free` older than the open session's entry changes nothing.
5. A redelivered `occupied` that arrives after its `free` does not reopen a session: an `occupied` earlier than the
   slot's latest exit is ignored. An `occupied` at exactly the latest exit time is a new car and opens a session.
6. The same event delivered twice leaves the same rows as once.
7. `free` for a slot with no open session changes nothing.

## Snapshots (slot.snapshot.v1)

8. A slot listed `free` whose open session started before the slot's `updated` is closed at `updated` (a lost `free`).
9. A slot missing from the snapshot whose open session started before the snapshot time is closed at the snapshot time
   (the slot was deleted and its `free` was lost).
10. A slot listed `occupied` changes nothing. Limit: a lost `occupied` cannot be rebuilt, the snapshot has no track id.

## Plates (vehicle.verified.v1)

11. The plate is stored for (camera, track); a later verification of the same (camera, track) replaces it, an older one does not.
12. Verified after occupied: the plate and registered flag are set on that vehicle's open session, if read at most
    `PLATE_WINDOW_SEC` after that camera and track were announced in the slot.
13. Verified before occupied: when the session opens, it takes the stored plate if it was seen at most
    `PLATE_WINDOW_SEC` (default 600) before entry. An older mapping is not used: track ids restart.
14. A session never verified shows plate unknown and registered unknown (null), not "unregistered".
15. A verified unregistered vehicle in an open session raises exactly one `unregistered_parking` alert per session,
    however many verifications arrive. The alert names the session and slot, not the plate.

## Alerts (crash.detected.v1)

16. A crash is stored once per `event_id` with severity, camera and details (track ids, location, reason).

## Bad input

17. A message that is not JSON, fails its schema (including a bad uuid or date-time), is over 64 KiB (256 KiB for a
    snapshot), has an id over 50 characters, a track id over 2147483647, or a time more than 5 minutes ahead, is
    acknowledged and dropped with one log line, and the next message is processed.
18. A database outage does not lose or reorder events: the same delivery is retried until it commits, then acked.
19. Plates never appear in logs (not in request logs, not in error logs).

## HTTP

20. `GET /healthz` is 200 always. `GET /readyz` is 503 until the broker is connected and the database is reachable.
21. A Host header not in `ALLOWED_HOSTS` gets 421 on every path but `/healthz`.
22. `GET /sessions?slot_id=&from=&to=&limit=&before_id=`: newest first, limit 1..100 (default 50), from/to RFC 3339 and
    at most 31 days apart, keyset paging by `before_id`. Bad parameters get 400 with a reason.
23. `GET /sessions/active`: open sessions, at most 1000.
24. `GET /vehicles/{plate}/sessions`: the plate is cleaned like verification's (`ABC-1234` = `abc 1234` = `ABC1234`);
    text that cannot be a plate gets 400. Same paging as /sessions.
25. `GET /alerts?type=&from=&to=&limit=&before_id=`: same paging rules; type is `crash` or `unregistered_parking`.
26. Errors answer a generic message; the port is published on 127.0.0.1 only.

## Database

27. Migrations run at start and are idempotent. On a database built by the old `init.sql`, the open-session index
    becomes one per `slot_id` (duplicate open rows for a slot are closed first, keeping the newest).
