import os
from dataclasses import dataclass


def _get_env(name, default=None):
	value = os.getenv(name, default)
	if value is None or value == "":
		raise ValueError(f"Missing required environment variable: {name}")
	return value


def _get_int(name, default=None, minimum=None):
	raw = os.getenv(name, default)
	if raw is None or raw == "":
		raise ValueError(f"Missing required environment variable: {name}")
	try:
		value = int(raw)
	except ValueError as exc:
		raise ValueError(f"Invalid integer for {name}: {raw}") from exc
	if minimum is not None and value < minimum:
		raise ValueError(f"{name} must be >= {minimum}")
	return value


def _get_float(name, default=None, minimum=None, maximum=None):
	raw = os.getenv(name, default)
	if raw is None or raw == "":
		raise ValueError(f"Missing required environment variable: {name}")
	try:
		value = float(raw)
	except ValueError as exc:
		raise ValueError(f"Invalid float for {name}: {raw}") from exc
	if minimum is not None and value < minimum:
		raise ValueError(f"{name} must be >= {minimum}")
	if maximum is not None and value > maximum:
		raise ValueError(f"{name} must be <= {maximum}")
	return value


def parse_camera_urls(raw):
	"""Parse "cam_01=http://host:8001,cam_02=http://other:8001"."""
	urls = {}
	for entry in raw.split(","):
		camera_id, _, url = entry.strip().partition("=")
		if not camera_id or not url.startswith(("http://", "https://")):
			raise ValueError(f"Invalid CAMERA_URLS entry: {entry!r}")
		urls[camera_id] = url.rstrip("/")
	return urls


@dataclass(frozen=True)
class Config:
	port: int
	rabbitmq_host: str
	rabbitmq_port: int
	rabbitmq_user: str
	rabbitmq_password: str
	rabbitmq_exchange: str
	rabbitmq_consume_key: str
	rabbitmq_publish_key: str
	rabbitmq_retry_max: int
	rabbitmq_retry_base_sec: float
	consume_schema_path: str
	publish_schema_path: str
	camera_urls: dict
	ocr_language: str
	ocr_interval_sec: float
	ocr_min_confidence: float
	plate_model_path: str
	snapshot_timeout_sec: float


def load_config():
	return Config(
		port=_get_int("PORT", "8003", minimum=1),
		rabbitmq_host=_get_env("RABBITMQ_HOST", "rabbitmq"),
		rabbitmq_port=_get_int("RABBITMQ_PORT", "5672", minimum=1),
		rabbitmq_user=_get_env("RABBITMQ_USER", "parking_admin"),
		rabbitmq_password=_get_env("RABBITMQ_PASSWORD", "parking_password"),
		rabbitmq_exchange=os.getenv("RABBITMQ_EXCHANGE", "events"),
		rabbitmq_consume_key=os.getenv(
			"RABBITMQ_CONSUME_KEY", "vehicle.detected.v1"
		),
		rabbitmq_publish_key=os.getenv("RABBITMQ_PUBLISH_KEY", "plate.detected.v1"),
		rabbitmq_retry_max=_get_int("RABBITMQ_RETRY_MAX", "5", minimum=0),
		rabbitmq_retry_base_sec=_get_float(
			"RABBITMQ_RETRY_BASE_SEC", "1.0", minimum=0.1
		),
		consume_schema_path=_get_env(
			"EVENT_SCHEMA_CONSUME_PATH",
			"/app/shared/events/vehicle.detected.v1.json",
		),
		publish_schema_path=_get_env(
			"EVENT_SCHEMA_PUBLISH_PATH",
			"/app/shared/events/plate.detected.v1.json",
		),
		camera_urls=parse_camera_urls(
			_get_env("CAMERA_URLS", "cam_01=http://detection-service:8001")
		),
		ocr_language=os.getenv("OCR_LANGUAGE", "en"),
		ocr_interval_sec=_get_float(
			"OCR_INTERVAL_SEC", "3.0", minimum=0.0
		),
		ocr_min_confidence=_get_float(
			"OCR_MIN_CONFIDENCE", "0.4", minimum=0.0, maximum=1.0
		),
		plate_model_path=os.getenv("PLATE_MODEL_PATH", ""),
		snapshot_timeout_sec=_get_float(
			"SNAPSHOT_TIMEOUT_SEC", "5.0", minimum=0.1
		),
	)
