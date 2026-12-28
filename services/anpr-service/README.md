# ANPR Service

The ANPR service consumes `vehicle.detected.v1` events, fetches the exact frame of each event from the
camera's detection service (`GET /snapshot?frame_id=N`), crops each vehicle's plate region, extracts the plate
text with EasyOCR, and publishes `plate.detected.v1` events to RabbitMQ.

## Features

- Consumes `vehicle.detected.v1` and validates against the shared JSON schema
- Plate localization: heuristic bottom-center crop of the vehicle bbox by default;
  set `PLATE_MODEL_PATH` to a YOLO plate model to use it instead
- OCR via EasyOCR (English), with text normalization (`[A-Z0-9]{3,10}`)
- Per-track dedup: repeated readings of the same plate within `OCR_INTERVAL_SEC`
  are suppressed
- HTTP endpoints for health, readiness, and recent plate reads

## HTTP API

| Endpoint              | Description                                   |
| --------------------- | --------------------------------------------- |
| `GET /healthz`        | Service health and last error (if any)        |
| `GET /readyz`         | Ready once the RabbitMQ consumer is running   |
| `GET /api/plates/latest?limit=10` | Most recent published plates |

## Configuration

Environment variables (see `src/config.py` for defaults):

| Variable                     | Default                                  |
| ---------------------------- | ---------------------------------------- |
| `RABBITMQ_CONSUME_KEY`       | `vehicle.detected.v1`                    |
| `RABBITMQ_PUBLISH_KEY`       | `plate.detected.v1`                      |
| `CAMERA_URLS`                | `cam_01=http://detection-service:8001` (`camera_id=url`, comma separated) |
| `OCR_LANGUAGE`               | `en`                                     |
| `OCR_INTERVAL_SEC`           | `3.0`                                    |
| `OCR_MIN_CONFIDENCE`         | `0.4`                                    |
| `PLATE_MODEL_PATH`           | *(empty — heuristic crop)*               |

## Run

```bash
docker compose up --build anpr-service
```

EasyOCR downloads its detection/recognition models on first use (~100 MB,
stored under `~/.EasyOCR`); the container needs network access once for this.

## Test

```bash
python -m pytest services/anpr-service/tests -q

# Optional: run the end-to-end OCR tests (downloads EasyOCR models)
ANPR_RUN_OCR_TESTS=1 python -m pytest services/anpr-service/tests -q
```
