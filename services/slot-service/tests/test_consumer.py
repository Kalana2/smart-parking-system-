import json
import sys
from pathlib import Path
from types import SimpleNamespace


SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.append(str(SRC_DIR))

from consumer import Consumer
from outbox import Outbox
from publisher import Publisher
from slot_learner import SlotLearner
from slot_manager import SlotManager

SCHEMAS = Path(__file__).resolve().parents[3] / "shared" / "events"
VEHICLE, PLATE = "vehicle.detected.v1", "plate.detected.v1"


def config(tmp_path):
	return SimpleNamespace(
		consume_schema_path=str(SCHEMAS / "vehicle.detected.v1.json"),
		plate_schema_path=str(SCHEMAS / "plate.detected.v1.json"),
		publish_schema_path=str(SCHEMAS / "slot.updated.v1.json"),
		rabbitmq_consume_key=VEHICLE,
		rabbitmq_plate_key=PLATE,
		map_path=str(tmp_path / "map.json"),
	)


class FakePublisher(Publisher):
	def __init__(self, cfg):
		super().__init__(
			SimpleNamespace(
				publish_schema_path=cfg.publish_schema_path,
				snapshot_schema_path=str(SCHEMAS / "slot.snapshot.v1.json"),
				rabbitmq_publish_key="slot.updated.v1",
				rabbitmq_snapshot_key="slot.snapshot.v1",
			)
		)
		self.sent, self.fail = [], False

	def _publish(self, payload, validator, routing_key, retries=None):
		if self.fail:
			raise RuntimeError("broker down")
		payload["event_id"] = "b3e1a8af-4ae5-43da-9a0e-fb08e758b818"
		self._validate(payload, validator)
		self.sent.append(payload)


def setup(tmp_path):
	cfg = config(tmp_path)
	outbox = Outbox()
	manager = SlotManager(cfg.map_path, camera_timeout_sec=10, outbox=outbox)
	manager.set_camera(
		"cam", [[0, 0], [100, 0], [100, 100], [0, 100], [60, 30], [30, 70]], [[0, 0], [10, 0], [10, 10], [0, 10], [6, 3], [3, 7]]
	)
	manager.set_slots([{"slot_id": "A1", "polygon": [[0, 0], [10, 0], [10, 10], [0, 10]]}])
	learner = SlotLearner(str(tmp_path / "learner.json"), 180, 60, 3)
	publisher = FakePublisher(cfg)
	return SimpleNamespace(consumer=Consumer(cfg, manager, publisher, learner, outbox), manager=manager, publisher=publisher)


def vehicles_message(second, vehicles):
	return json.dumps(
		{
			"event_id": "b3e1a8af-4ae5-43da-9a0e-fb08e758b818",
			"timestamp": f"2026-01-01T00:00:{second:02d}Z",
			"frame_id": second,
			"camera_id": "cam",
			"vehicles": vehicles,
		}
	).encode()


CAR = [{"track_id": 7, "class": "car", "bbox": [45, 40, 55, 50], "confidence": 0.9}]


def deliver(consumer, key, body):
	consumer._callback(None, SimpleNamespace(routing_key=key), None, body)


def test_frames_publish_valid_slot_events(tmp_path):
	app = setup(tmp_path)
	deliver(app.consumer, VEHICLE, vehicles_message(1, CAR))
	deliver(app.consumer, VEHICLE, vehicles_message(2, []))
	assert [(e["status"], e["track_id"]) for e in app.publisher.sent] == [("occupied", 7), ("free", 7)]


def test_plate_event_labels_the_vehicle_without_touching_the_slot(tmp_path):
	app = setup(tmp_path)
	deliver(app.consumer, VEHICLE, vehicles_message(1, CAR))
	plate = {
		"event_id": "b3e1a8af-4ae5-43da-9a0e-fb08e758b818",
		"timestamp": "2026-01-01T00:00:02Z",
		"frame_id": 1,
		"camera_id": "cam",
		"track_id": 7,
		"bbox": [0, 0, 1, 1],
		"plate_text": "ABC1234",
		"confidence": 0.9,
	}
	deliver(app.consumer, PLATE, json.dumps(plate).encode())
	state = app.manager.get_state("A1")
	assert (state["status"], state["plate"]) == ("occupied", "ABC1234")
	assert len(app.publisher.sent) == 1


def test_failed_publish_is_retried_with_the_next_message(tmp_path):
	app = setup(tmp_path)
	app.publisher.fail = True
	deliver(app.consumer, VEHICLE, vehicles_message(1, CAR))
	assert app.publisher.sent == []
	app.publisher.fail = False
	deliver(app.consumer, VEHICLE, vehicles_message(2, CAR))
	assert [e["status"] for e in app.publisher.sent] == ["occupied"]


def test_invalid_or_unmapped_messages_are_dropped(tmp_path):
	app = setup(tmp_path)
	deliver(app.consumer, VEHICLE, b"not json")
	deliver(app.consumer, VEHICLE, json.dumps({"camera_id": "cam"}).encode())
	other_camera = json.loads(vehicles_message(1, CAR))
	other_camera["camera_id"] = "cam_unknown"
	deliver(app.consumer, VEHICLE, json.dumps(other_camera).encode())
	assert app.publisher.sent == []


def test_a_learner_failure_does_not_lose_the_slot_event(tmp_path):
	app = setup(tmp_path)

	def broken(*args, **kwargs):
		raise OSError(28, "No space left on device")

	app.consumer.learner.observe = broken
	app.consumer.learner.slot_used = broken
	deliver(app.consumer, VEHICLE, vehicles_message(1, CAR))
	assert [e["status"] for e in app.publisher.sent] == ["occupied"]


def test_a_slot_that_just_became_free_counts_as_used(tmp_path):
	app = setup(tmp_path)
	used = []
	app.consumer.learner.slot_used = lambda slot_id, now: used.append(slot_id)
	deliver(app.consumer, VEHICLE, vehicles_message(1, CAR))
	deliver(app.consumer, VEHICLE, vehicles_message(2, []))
	assert used == ["A1", "A1"]  # on occupied and on free: it was in use until the moment it emptied
