import json
from pathlib import Path

from consumer import Consumer
from publisher import Publisher

SCHEMAS = Path(__file__).resolve().parents[3] / "shared" / "events"


class Config:
	consume_schema_path = str(SCHEMAS / "vehicle.detected.v1.json")
	publish_schema_path = str(SCHEMAS / "dynamic.slot.detected.v1.json")
	stable_sec = 5
	missing_sec = 2
	match_tolerance_px = 30


class FakePublisher(Publisher):
	def __init__(self):
		super().__init__(Config())
		self.sent = []

	def publish(self, payload):
		payload["event_id"] = "b3e1a8af-4ae5-43da-9a0e-fb08e758b818"
		self._validate(payload)
		self.sent.append(payload)


def message(second):
	cars = [[0, 0, 100, 250], [300, 0, 400, 250]]
	return json.dumps(
		{
			"event_id": "b3e1a8af-4ae5-43da-9a0e-fb08e758b818",
			"timestamp": f"2026-01-01T00:00:{second:02d}Z",
			"frame_id": second,
			"camera_id": "cam",
			"vehicles": [{"track_id": i, "class": "car", "bbox": box, "confidence": 0.9} for i, box in enumerate(cars)],
		}
	).encode()


def test_detection_events_become_a_schema_valid_free_event():
	publisher = FakePublisher()
	consumer = Consumer(Config(), publisher)
	for second in range(7):
		consumer._callback(None, None, None, message(second))
	[event] = publisher.sent
	assert event["status"] == "free"
	assert event["location"] == [100, 0, 200, 250]
	assert event["stable_since"] == "2026-01-01T00:00:00Z"


def test_invalid_message_is_dropped():
	publisher = FakePublisher()
	Consumer(Config(), publisher)._callback(None, None, None, b"not json")
	assert publisher.sent == []


def test_people_do_not_make_a_parking_gap():
	publisher = FakePublisher()
	consumer = Consumer(Config(), publisher)
	for second in range(7):
		consumer._callback(None, None, None, message(second).replace(b'"car"', b'"person"'))
	assert publisher.sent == []


def test_a_failed_publish_is_retried():
	class Flaky(FakePublisher):
		failed = False

		def publish(self, payload):
			if not self.failed:
				self.failed = True
				raise RuntimeError("broker down")
			super().publish(payload)

	publisher = Flaky()
	consumer = Consumer(Config(), publisher)
	for second in range(8):
		consumer._callback(None, None, None, message(second))
	assert [e["status"] for e in publisher.sent] == ["free"]


def test_a_closed_channel_is_reopened():
	class Closed:
		is_closed = True

	class Open:
		is_closed = False

		def basic_publish(self, **kwargs):
			pass

	class Reconnecting(Publisher):
		def connect(self):
			self.connection, self.channel = Open(), Open()

	config = Config()
	config.rabbitmq_retry_max, config.rabbitmq_exchange, config.rabbitmq_publish_key = 0, "events", "key"
	publisher = Reconnecting(config)
	publisher.connection, publisher.channel = Open(), Closed()
	publisher.publish(
		{
			"timestamp": "2026-01-01T00:00:00Z",
			"camera_id": "c",
			"slot_id": "s",
			"location": [0, 0, 1, 1],
			"status": "free",
			"vehicle_fit": "car",
			"stable_since": "2026-01-01T00:00:00Z",
		}
	)
