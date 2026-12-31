# Smart Parking System

Event-driven parking platform: cameras → YOLO detection → slot occupancy, plate reading, verification, history,
live state. Services talk only through RabbitMQ events; they deploy independently.

## Services

| Service | Port | Stack | State |
|---|---|---|---|
| detection-service | 8001 | Python, FastAPI, YOLOv8, DeepSORT | done; one copy per camera, `CAMERA_ID` each |
| slot-service | 8002 | Python, FastAPI, OpenCV, Shapely | lot map in metres, multi-camera, `/map` page |
| anpr-service | 8003 | Python, FastAPI, EasyOCR | done; fetches the exact frame per camera (`CAMERA_URLS`) |
| dynamic-slot-service | 8004 | Python, FastAPI | free gaps between parked cars |
| crash-detection-service | 8005 | Python, FastAPI | done; tripwire alerts |
| verification-service | 3001 | Node, Express, pg | done; vehicle registry, answers plates |
| aggregator-service | 3002 | Node, Express | done; live picture in memory |
| history-service | 3003 | Rust, axum, lapin, sqlx | done; sessions and alerts in Postgres, owns its migrations |
| api-gateway | 5000 | Rust, axum, hyper, sqlx, argon2 | login, roles, limits, forwards to 3001-3003; owns `users`, without sqlx migrations |
| frontend | | | not built yet |

Ask the user to approve each remaining service's stack and features before writing it.

## Events (the contract between services)

- JSON Schemas in `shared/events/*.json`, routing keys in `shared/constants/event-names.js`. Exchange `events`
  (topic, durable). Validate on publish and on consume. A schema change touches every service that uses it.
- `vehicle.detected` is one event per frame with all vehicles. Track ids restart when a detection service restarts
  or its video loops, so identify a vehicle by (`camera_id`, `track_id`), never by `track_id` alone.
- Plates are personal data: do not expose them (or owners) on public endpoints.

## Conventions

- Python services follow `services/anpr-service/src/`: `config.py` (`_get_env` helpers, frozen `Config`),
  `publisher.py`, `consumer.py` (reconnect loop, idempotent `close()`), `main.py` (`/healthz`, `/readyz`). Python is
  tab-indented. The copies of config/publisher across services are deliberate (independent deploys).
- Node services: Express, `amqplib`, `ajv` against the shared schemas, tests with `node:test`.
- Rust services follow `services/history-service/`: rules with no I/O in one module, `cargo fmt` and `clippy -D warnings`, tests
  with a real Postgres and RabbitMQ behind `TEST_DATABASE_URL` / `TEST_AMQP_URL`. Only the history service may use sqlx migrations in this database. A migration that has run is never edited; add one.
- Docker entrypoints live outside `/app` (`/usr/local/bin`), because `docker-compose.dev.yml` mounts the source
  over `/app`. A Dockerfile heredoc ends at the first line `EOF`: write Dockerfiles with the Write tool.
- Map coordinates are metres with y growing downwards. A camera's `CAMERA_ID`, its `CAMERA_URLS` key and its
  calibration name must all match.

## Commands

- Tests: run each Python service on its own, `.venv/bin/python -m pytest services/<service>/tests -q` (services share
  module names such as `config`, so one combined run collides). `make test-py` does that; `make test-node` for Node, `make test-rust` for Rust.
- Stack: `make up` / `make down`; second camera: `docker compose --profile second-camera up`; seed: `make seed`.
- Checks: `kc` = `python3 ~/claude-kit/plugins/core/bin/kit-check` (`kc --all`, `kc --security`, `kc --quality`).
- Lint: ruff (`ruff.toml`; tabs, 140 columns) for Python, ESLint (`npm run lint`) per Node service, shellcheck, hadolint
  (`.hadolint.yaml`). `pre-commit install` once per clone; `pre-commit run --all-files` runs every hook, including one
  that refuses AI attribution in commit messages.
- `infra/docker/postgres/init.sql` runs only on an empty volume. Ask before `docker compose down -v`.

## Workflow

Keep `docs/Smart_Parking_Technical_Guide.tex` (features, technologies, how they fit together, why) up to date in the same
branch as each service or feature change, and rebuild it with `make docs`.
One branch per service or feature, small commits (conventional: `feat:`, `fix:`, `chore:`, `docs:`), failing test
first for each fix, merge with `--no-ff` after `kc` and a review pass. Never push unless asked. Commit with explicit
paths, not `git add <directory>`.
Never add a `Co-Authored-By` line, a "Generated with" line or any other AI attribution to commits or pull requests.
