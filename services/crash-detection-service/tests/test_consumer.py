import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from config import load_config
from consumer import Consumer
from publisher import Publisher

SCHEMAS = Path(__file__).resolve().parents[3] / "shared" / "events"
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def config():
	return SimpleNamespace(
		consume_schema_path=str(SCHEMAS / "vehicle.detected.v1.json"),
		publish_schema_path=str(SCHEMAS / "crash.detected.v1.json"),
		min_moving_px_s=30,
		sudden_stop_min_speed_px_s=100,
		velocity_drop_ratio=0.7,
		window_sec=0.5,
		heading_change_deg=60,
		iou_threshold=0.5,
		cooldown_sec=10,
		stale_sec=5,
		max_jump_px_s=3000,
	)


class FakePublisher(Publisher):
	def __init__(self, cfg):
		super().__init__(cfg)
		self.sent, self.fail = [], False

	def publish(self, payload):
		if self.fail:
			raise RuntimeError("broker down")
		payload["event_id"] = "b3e1a8af-4ae5-43da-9a0e-fb08e758b818"
		self._validate(payload)
		self.sent.append(payload)


def frame(i, vehicles, camera="cam_01"):
	stamp = (T0 + timedelta(seconds=i * 0.1)).isoformat().replace("+00:00", "Z")
	return json.dumps(
		{
			"event_id": "b3e1a8af-4ae5-43da-9a0e-fb08e758b818",
			"timestamp": stamp,
			"frame_id": i,
			"camera_id": camera,
			"vehicles": [
				{"track_id": t, "class": "car", "bbox": [x - 50, y - 30, x + 50, y + 30], "confidence": 0.9} for t, x, y in vehicles
			],
		}
	).encode()


def crash_frames():
	return [[(1, 300, 200), (2, 700 - 40 * i, 200)] for i in range(14)]  # car 2 drives into parked car 1


def feed(consumer, frames):
	for i, vehicles in enumerate(frames):
		consumer._callback(None, None, None, frame(i, vehicles))


def test_a_crash_becomes_one_schema_valid_event():
	publisher = FakePublisher(config())
	feed(Consumer(config(), publisher), crash_frames())
	[event] = publisher.sent
	assert (event["camera_id"], event["reason"], event["severity"], event["track_ids"]) == ("cam_01", "overlap", "high", [1, 2])
	assert event["timestamp"].startswith("2026-01-01T00:00:")


def test_a_failed_publish_is_sent_with_the_next_frame():
	publisher = FakePublisher(config())
	consumer = Consumer(config(), publisher)
	publisher.fail = True
	feed(consumer, crash_frames())
	assert publisher.sent == []
	publisher.fail = False
	consumer._callback(None, None, None, frame(20, [(1, 300, 200), (2, 300, 200)]))
	assert [e["reason"] for e in publisher.sent] == ["overlap"]


def test_bad_messages_are_dropped_without_stopping_the_consumer():
	publisher = FakePublisher(config())
	consumer = Consumer(config(), publisher)
	for body in (b"not json", json.dumps({"camera_id": "cam"}).encode()):
		consumer._callback(None, None, None, body)
	feed(consumer, crash_frames())
	assert len(publisher.sent) == 1


def test_defaults_and_bad_settings(monkeypatch):
	cfg = load_config()
	assert (cfg.port, cfg.cooldown_sec, cfg.iou_threshold) == (8005, 10, 0.5)
	monkeypatch.setenv("VELOCITY_DROP_RATIO", "1.5")
	with pytest.raises(ValueError):
		load_config()


def test_a_retried_alert_keeps_the_same_event_id():
	class Channel:
		is_closed = False

		def __init__(self):
			self.ids, self.fail = [], True

		def basic_publish(self, exchange, routing_key, body, properties):
			self.ids.append(json.loads(body)["event_id"])
			if self.fail:
				raise RuntimeError("broker down")

	class RealPublisher(Publisher):  # the real publish(): schema check, id, retry loop; only the connection is faked
		def connect(self):
			self.connection, self.channel = SimpleNamespace(is_closed=False), channel

	cfg = config()
	cfg.rabbitmq_retry_max, cfg.rabbitmq_retry_base_sec = 0, 0.1
	cfg.rabbitmq_exchange, cfg.rabbitmq_publish_key = "events", "crash.detected.v1"
	channel = Channel()
	consumer = Consumer(cfg, RealPublisher(cfg))
	feed(consumer, crash_frames())  # the publish fails: the alert stays queued
	channel.fail = False
	consumer._callback(None, None, None, frame(20, [(1, 300, 200), (2, 300, 200)]))  # retried with the next frame
	assert len(channel.ids) >= 2 and len(set(channel.ids)) == 1  # retried on every frame, always under one id


def test_a_timestamp_without_a_zone_is_refused():
	publisher = FakePublisher(config())
	consumer = Consumer(config(), publisher)
	for i, vehicles in enumerate(crash_frames()):
		body = json.loads(frame(i, vehicles))
		body["timestamp"] = body["timestamp"].rstrip("Z")  # read as the host's local time, which may not be the camera's
		consumer._callback(None, None, None, json.dumps(body).encode())
	assert publisher.sent == []
