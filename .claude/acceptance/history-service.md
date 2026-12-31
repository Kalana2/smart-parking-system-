# Acceptance: history-service (Rust)

Turns events into durable parking history in Postgres and serves it read-only on port 3003. Times are UTC.
"Session" is one row of `parking_sessions`; its "holder" is the camera and track that hold the slot now.

| id | given | when | then | level |
|---|---|---|---|---|
| AC1 | a slot with no open session | `occupied` | one opens: slot, camera, track, entry = event time, no exit, plate unknown | integration |
| AC2 | a slot with an open session | `occupied` from another camera, or with a new track id | the same session stays open with its entry and takes the new camera and track; a slot never has two open sessions. A plate it already has stays; it is not replaced by one stored earlier for the new track | integration |
| AC3 | an open session | `free` after its latest change | it closes with exit = event time | integration |
| AC4 | an open session | `free` older than its latest change (its entry, or its latest handover) | nothing changes | integration |
| AC5 | a closed session | `occupied` from before its exit, by the same vehicle or no later than its last holder was announced; by another vehicle after that; by another vehicle at exactly its exit | ignored, it is a late copy; a session opens at the exit (that camera's clock is behind); a session opens | integration |
| AC6 | recorded events | the same events again | the same rows | integration |
| AC7 | a slot with no open session | `free` | nothing changes | integration |
| AC8 | an open session | a snapshot lists the slot free, `updated` after its latest change | it closes at `updated` (its `free` was lost). If `updated` is not later, as after a restart of the slot service, it closes at the snapshot time once that is over a minute after the latest change | integration |
| AC9 | an open session | a later snapshot does not list the slot | it closes at the snapshot time (the slot was deleted) | integration |
| AC10 | any slot | a snapshot lists it occupied | nothing changes; a lost `occupied` cannot be rebuilt, the snapshot has no track id | integration |
| AC11 | a plate stored for a camera and track | another reading of the same camera and track | a later one replaces it, an older one does not, also after old plates were deleted | integration |
| AC12 | an open session | its holder is verified at most `PLATE_WINDOW_SEC` (600) after being announced; later than that | plate and registered are set; not set | integration |
| AC13 | a verified vehicle | it occupies a slot at most `PLATE_WINDOW_SEC` later; later than that | the session takes the plate; it does not, because track ids restart. On a handover, only if the session has no plate and, on the same camera, the reading is newer than the holder before | integration |
| AC14 | a session never verified | it is listed | plate and registered are null, not "unregistered" | integration |
| AC15 | an unregistered vehicle in a slot | any number of verifications | exactly one `unregistered_parking` alert per session, naming session and slot, not the plate | integration |
| AC16 | - | a crash, once or repeated | one alert with severity, camera and details (track ids, location, reason) | integration |
| AC17 | - | a message that is not JSON, fails its schema (also a bad uuid or time), is over 64 KiB (256 KiB for a snapshot), has an id over 50 characters, a track id over 2147483647 or a time before 1970 or over 5 minutes ahead | it is acknowledged and dropped with one log line, and the next one is processed | integration |
| AC18 | the database is unavailable | events arrive | none is lost or reordered: each is retried until it commits. Data the database refuses for good is dropped with one log line | integration |
| AC19 | any event, request or error | it is logged | no plate appears | integration |
| AC20 | the broker or the database is missing, or the database has no tables or refuses writes | `GET /healthz`, `GET /readyz` | 200; 503 until both are there | integration |
| AC21 | a Host header not in `ALLOWED_HOSTS` | any path but `/healthz` | 421 | integration |
| AC22 | sessions | `GET /sessions?slot_id=&from=&to=&limit=&before_id=` | latest recorded first (by id), limit 1 to 100 (default 50), from and to at most 31 days apart, paging by `before_id`; a bad, unknown or repeated parameter gets 400 with a reason | integration |
| AC23 | open sessions | `GET /sessions/active` | all of them, at most 1000 | integration |
| AC24 | sessions of a plate | `GET /vehicles/{plate}/sessions` | `ABC-1234`, `abc 1234` and `ABC1234` are one plate; text that cannot be a plate gets 400; paging as AC22 | integration |
| AC25 | alerts | `GET /alerts?type=&from=&to=&limit=&before_id=` | rules as AC22; type is `crash` or `unregistered_parking` | integration |
| AC26 | an internal error; the compose file | any request | a generic message; the port is published on 127.0.0.1 only | integration |
| AC27 | a database made by the old `init.sql` | the service starts, twice | the open-session index is per `slot_id`; of duplicate open rows the newest stays open and the others are closed | integration |
| AC28 | a message whose AMQP properties the client library cannot read | it is delivered | after a few returns it is moved to `<queue>.dead` (at most 1000 messages, 7 days), and the messages behind it are processed | integration |
| AC29 | far more open sessions than a lot has slots (forged) | a verification or a snapshot | it is recorded without running out of time, and one car raises at most 10 alerts | integration |
| AC30 | another session holds a lock on the tables | the service prepares the database | it gives up after 10 seconds, logs a code, and a later try succeeds | integration |
| AC31 | a plate older than `PLATE_WINDOW_SEC` | the next snapshot | the plate is deleted from `track_plates`, unless an open session of that vehicle shows it; then the first snapshot after it closes | integration |
| AC32 | database calls that never get an answer | they are given up | their connections are closed, so later calls still get one, and within 5 seconds nothing waits in Postgres either | integration |
