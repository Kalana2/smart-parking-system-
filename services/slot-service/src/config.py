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
	rabbitmq_plate_key: str
	rabbitmq_publish_key: str
	rabbitmq_snapshot_key: str
	rabbitmq_retry_max: int
	rabbitmq_retry_base_sec: float
	consume_schema_path: str
	plate_schema_path: str
	publish_schema_path: str
	snapshot_schema_path: str
	snapshot_interval_sec: float
	map_path: str
	learner_path: str
	state_path: str
	outbox_path: str
	camera_urls: dict
	camera_timeout_sec: float
	park_min_sec: float
	vacancy_sec: float
	min_visits: int
	confirm_frames: int
	smooth_frames: int
	max_m_per_px: float


def load_config():
	return Config(
		port=_get_int("PORT", "8002", minimum=1),
		rabbitmq_host=_get_env("RABBITMQ_HOST", "rabbitmq"),
		rabbitmq_port=_get_int("RABBITMQ_PORT", "5672", minimum=1),
		rabbitmq_user=_get_env("RABBITMQ_USER", "parking_admin"),
		rabbitmq_password=_get_env("RABBITMQ_PASSWORD", "parking_password"),
		rabbitmq_exchange=os.getenv("RABBITMQ_EXCHANGE", "events"),
		rabbitmq_consume_key=os.getenv("RABBITMQ_CONSUME_KEY", "vehicle.detected.v1"),
		rabbitmq_plate_key=os.getenv("RABBITMQ_PLATE_KEY", "plate.detected.v1"),
		rabbitmq_publish_key=os.getenv("RABBITMQ_PUBLISH_KEY", "slot.updated.v1"),
		rabbitmq_snapshot_key=os.getenv("RABBITMQ_SNAPSHOT_KEY", "slot.snapshot.v1"),
		rabbitmq_retry_max=_get_int("RABBITMQ_RETRY_MAX", "5", minimum=0),
		rabbitmq_retry_base_sec=_get_float("RABBITMQ_RETRY_BASE_SEC", "1.0", minimum=0.1),
		consume_schema_path=_get_env("EVENT_SCHEMA_CONSUME_PATH", "/app/shared/events/vehicle.detected.v1.json"),
		plate_schema_path=_get_env("EVENT_SCHEMA_PLATE_PATH", "/app/shared/events/plate.detected.v1.json"),
		publish_schema_path=_get_env("EVENT_SCHEMA_PUBLISH_PATH", "/app/shared/events/slot.updated.v1.json"),
		snapshot_schema_path=_get_env("EVENT_SCHEMA_SNAPSHOT_PATH", "/app/shared/events/slot.snapshot.v1.json"),
		snapshot_interval_sec=_get_float("SNAPSHOT_INTERVAL_SEC", "60", minimum=5),
		map_path=_get_env("MAP_PATH", "/app/data/map.json"),
		learner_path=_get_env("LEARNER_PATH", "/app/data/learner.json"),
		state_path=_get_env("STATE_PATH", "/app/data/state.json"),
		outbox_path=_get_env("OUTBOX_PATH", "/app/data/outbox.json"),
		camera_urls=parse_camera_urls(_get_env("CAMERA_URLS", "cam_01=http://detection-service:8001")),
		camera_timeout_sec=_get_float("CAMERA_TIMEOUT_SEC", "10", minimum=1),
		park_min_sec=_get_float("PARK_MIN_SEC", "180", minimum=1),
		vacancy_sec=_get_float("VACANCY_SEC", "60", minimum=1),
		min_visits=_get_int("MIN_VISITS", "3", minimum=2),
		confirm_frames=_get_int("CONFIRM_FRAMES", "3", minimum=1),
		smooth_frames=_get_int("SMOOTH_FRAMES", "5", minimum=1),
		max_m_per_px=_get_float("MAX_METRES_PER_PIXEL", "0.25", minimum=0.01),
	)
