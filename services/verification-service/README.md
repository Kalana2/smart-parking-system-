# Verification Service (port 3001)

Two jobs:

1. **Registry**: the list of registered vehicles, with an HTTP API to manage it.
2. **Verification**: for every `plate.detected.v1` event, looks the plate up and publishes `vehicle.verified.v1`
   (`registered` true or false, and the vehicle type).

## Registry API

No login here: the API gateway adds it later, so compose publishes the port on localhost only.

| Method | Path | |
|---|---|---|
| `POST` | `/vehicles` | Register `{ "plate_number": "ABC-1234", "owner_name": "John Silva", "vehicle_type": "car" }`. 201, or 409 if the plate exists |
| `GET` | `/vehicles?limit=50&offset=0` | List, at most 100 per page: `{ items, total, limit, offset }` |
| `GET` | `/vehicles/:plate` | One vehicle, or 404 |
| `PUT` | `/vehicles/:plate` | Change `owner_name` and/or `vehicle_type` (only the fields you send change). The plate cannot be changed: delete and register again |
| `DELETE` | `/vehicles/:plate` | 204, or 404 |
| `GET` | `/healthz`, `/readyz` | `/readyz` is 503 until the broker is connected and the `vehicles` table exists |

- Replies include the row `id` (used in the change log, which never contains plates or owners).
- Plates are cleaned to uppercase letters and digits (2 to 20), so `ABC-1234`, `abc 1234`, `ABC.1234` and `ABC1234` are
  one plate, in the body and in the URL. Spaces, dashes, dots and underscores are ignored; any other character (such as
  `Ç`) means it is not a plate, so it is refused rather than quietly shortened into another car's plate.
- `owner_name`: 1 to 100 characters or `null`. `vehicle_type`: `motorcycle`, `car`, `van`, `bus`, `truck` or `null`.
- Unknown fields, bad values and bodies over 10 KB are refused (422, 400 or 413). Errors never include database details.

## Verification

- Listens on a durable queue `verification-service` bound to `plate.detected.v1`. A message is acknowledged only after
  its result was published and confirmed by the broker, so a crash or a database outage means it is retried, not lost.
  Messages that are not valid `plate.detected.v1` events are dropped and logged.
- Publishes `vehicle.verified.v1`: `camera_id`, `track_id`, `plate_number`, `registered`, `vehicle_type` (null when not
  registered) and `plate_event_id`. **The owner is deliberately not in the event**: it is personal data and nothing
  downstream needs it.
- The ANPR service repeats a plate every few seconds, so each vehicle (camera + track) is announced once, again
  immediately if the answer changes (a new registration, or the OCR now reads another plate), and otherwise again after
  `RESULT_TTL_SEC` (60). That memory is in the process only: after a restart a vehicle is simply announced again.
- Messages are handled one at a time (`RABBITMQ_PREFETCH=1`) so a vehicle's results come out once and in order. A
  retried announcement keeps the same `event_id`, so consumers can recognise a copy.
- Matching is **exact** after cleaning. One misread character makes a registered car look unregistered, so downstream
  alerts based on `registered: false` need a person to look.

## Database

Uses the `vehicles` table from `infra/docker/postgres/init.sql`. That script runs only when the Postgres volume is
created, so a volume made before the schema existed has no table: the service then stays not ready and says so.
Recreate the volume (`docker compose down -v` deletes the database) or run the script by hand.

## Settings

See `.env.example`. Logs are JSON lines and never contain plates or owners (request paths are left out because they hold the plate).

## Tests

`npm test` runs everything that needs no services. For the real-database tests start a Postgres with `init.sql` and run
`TEST_DATABASE_URL=postgres://user:pass@host:port/db npm test`.
