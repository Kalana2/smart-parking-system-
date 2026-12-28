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
	min_moving_px_s: float
	sudden_stop_min_speed_px_s: float
	velocity_drop_ratio: float
	window_sec: float
	heading_change_deg: float
	iou_threshold: float
	cooldown_sec: float
	stale_sec: float
	max_jump_px_s: float


def load_config():
	return Config(
		port=_get_int("PORT", "8005", minimum=1),
		rabbitmq_host=_get_env("RABBITMQ_HOST", "rabbitmq"),
		rabbitmq_port=_get_int("RABBITMQ_PORT", "5672", minimum=1),
		rabbitmq_user=_get_env("RABBITMQ_USER", "parking_admin"),
		rabbitmq_password=_get_env("RABBITMQ_PASSWORD", "parking_password"),
		rabbitmq_exchange=os.getenv("RABBITMQ_EXCHANGE", "events"),
		rabbitmq_consume_key=os.getenv("RABBITMQ_CONSUME_KEY", "vehicle.detected.v1"),
		rabbitmq_publish_key=os.getenv("RABBITMQ_PUBLISH_KEY", "crash.detected.v1"),
		rabbitmq_retry_max=_get_int("RABBITMQ_RETRY_MAX", "5", minimum=0),
		rabbitmq_retry_base_sec=_get_float("RABBITMQ_RETRY_BASE_SEC", "1.0", minimum=0.1),
		consume_schema_path=_get_env("EVENT_SCHEMA_CONSUME_PATH", "/app/shared/events/vehicle.detected.v1.json"),
		publish_schema_path=_get_env("EVENT_SCHEMA_PUBLISH_PATH", "/app/shared/events/crash.detected.v1.json"),
		# Speeds are in pixels of the camera picture per second, so tune them to your resolution and mounting height.
		min_moving_px_s=_get_float("MIN_MOVING_PX_S", "30", minimum=1),
		sudden_stop_min_speed_px_s=_get_float("SUDDEN_STOP_MIN_SPEED_PX_S", "100", minimum=1),
		velocity_drop_ratio=_get_float("VELOCITY_DROP_RATIO", "0.7", minimum=0.1, maximum=0.99),
		window_sec=_get_float("WINDOW_SEC", "0.5", minimum=0.05, maximum=5),
		heading_change_deg=_get_float("HEADING_CHANGE_DEG", "60", minimum=10, maximum=180),
		iou_threshold=_get_float("IOU_THRESHOLD", "0.5", minimum=0.05, maximum=1),
		cooldown_sec=_get_float("COOLDOWN_SEC", "10", minimum=0),
		stale_sec=_get_float("STALE_SEC", "5", minimum=0.5),
		max_jump_px_s=_get_float("MAX_JUMP_PX_S", "3000", minimum=100),  # faster than any vehicle: the id belongs to another one now
	)
