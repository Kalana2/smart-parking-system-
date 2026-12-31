import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

from jsonschema import Draft202012Validator, FormatChecker

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.append(str(SRC_DIR))
sys.path.append(str(Path(__file__).resolve().parent))

import main
from outbox import Outbox
from publisher import Publisher
from slot_manager import MAX_SLOTS
from test_slot_manager import SLOT_A, SLOT_B, car, make_manager

SCHEMAS = Path(__file__).resolve().parents[3] / "shared/events"
SNAPSHOT = Draft202012Validator(__import__("json").loads((SCHEMAS / "slot.snapshot.v1.json").read_text()), format_checker=FormatChecker())


def valid(snapshot):
	errors = [e.message for e in SNAPSHOT.iter_errors({**snapshot, "event_id": str(uuid.uuid4())})]
	assert not errors, errors


def test_a_snapshot_lists_every_slot_with_its_holder_and_last_change(tmp_path):
	manager = make_manager(tmp_path)
	changes = manager.process_vehicles([car(7)], "cam_a", now=100)  # A1 occupied at 100
	snapshot = manager.snapshot(now=200)
	valid(snapshot)
	assert snapshot["timestamp"] == "1970-01-01T00:03:20Z"
	slots = {s["slot_id"]: s for s in snapshot["slots"]}
	assert slots["A1"] == {"slot_id": "A1", "status": "occupied", "camera_id": "cam_a", "updated": changes[0]["timestamp"]}
	# B1 never changed: free, no camera, and older than any real event
	assert slots["B1"] == {"slot_id": "B1", "status": "free", "camera_id": None, "updated": "1970-01-01T00:00:00Z"}


def test_a_freed_slot_has_no_camera_and_the_time_it_was_freed(tmp_path):
	manager = make_manager(tmp_path)
	manager.process_vehicles([car(7)], "cam_a", now=100)
	freed = manager.process_vehicles([], "cam_a", now=150)
	snapshot = manager.snapshot(now=200)
	valid(snapshot)
	a1 = next(s for s in snapshot["slots"] if s["slot_id"] == "A1")
	assert a1 == {"slot_id": "A1", "status": "free", "camera_id": None, "updated": freed[0]["timestamp"]}


def test_a_snapshot_of_a_full_map_with_long_ids_is_valid(tmp_path):
	slots = [
		{"slot_id": f"{i:03d}".ljust(50, "x"), "polygon": [[x, y], [x + 2, y], [x + 2, y + 2], [x, y + 2]], "label": ""}
		for i in range(MAX_SLOTS)
		for x, y in [((i % 25) * 3, (i // 25) * 3)]
	]
	manager = make_manager(tmp_path, slots=slots)
	snapshot = manager.snapshot(now=1)
	valid(snapshot)
	assert len(snapshot["slots"]) == MAX_SLOTS


def test_an_empty_map_gives_an_empty_snapshot(tmp_path):
	manager = make_manager(tmp_path, slots=[])
	valid(manager.snapshot(now=1))


class SnapshotPublisher:
	def __init__(self, fail=False):
		self.sent, self.fail = [], fail

	def publish(self, event):
		pass

	def publish_snapshot(self, event):
		if self.fail:
			raise RuntimeError("broker down")
		self.sent.append(event)


def test_a_snapshot_goes_out_at_once_then_every_interval(tmp_path):
	manager, outbox, publisher = make_manager(tmp_path, slots=[SLOT_A]), Outbox(), SnapshotPublisher()
	last = main.maybe_snapshot(outbox, publisher, manager, None, now=1000, interval=60)
	assert len(publisher.sent) == 1 and last == 1000
	last = main.maybe_snapshot(outbox, publisher, manager, last, now=1059, interval=60)
	assert len(publisher.sent) == 1
	last = main.maybe_snapshot(outbox, publisher, manager, last, now=1060, interval=60)
	assert len(publisher.sent) == 2 and last == 1060


def test_no_snapshot_while_changes_are_still_waiting(tmp_path):
	# They would arrive after it anyway, and while the broker is down snapshots must not pile up.
	manager, outbox, publisher = make_manager(tmp_path, slots=[SLOT_A]), Outbox(), SnapshotPublisher()
	outbox.add([{"slot_id": "A1"}])
	assert main.maybe_snapshot(outbox, publisher, manager, None, now=1000, interval=60) is None
	assert publisher.sent == []


def test_a_failed_snapshot_is_tried_again_next_time(tmp_path, capsys):
	manager, outbox = make_manager(tmp_path, slots=[SLOT_A]), Outbox()
	assert main.maybe_snapshot(outbox, SnapshotPublisher(fail=True), manager, 500, now=1000, interval=60) == 500
	assert "snapshot" in capsys.readouterr().out
	publisher = SnapshotPublisher()
	main.maybe_snapshot(outbox, publisher, manager, 500, now=1001, interval=60)
	assert len(publisher.sent) == 1


def test_the_publisher_sends_a_snapshot_under_its_own_key_and_checks_it(tmp_path):
	config = SimpleNamespace(
		publish_schema_path=str(SCHEMAS / "slot.updated.v1.json"),
		snapshot_schema_path=str(SCHEMAS / "slot.snapshot.v1.json"),
		rabbitmq_exchange="events",
		rabbitmq_publish_key="slot.updated.v1",
		rabbitmq_snapshot_key="slot.snapshot.v1",
		rabbitmq_retry_max=0,
		rabbitmq_retry_base_sec=0.1,
	)
	publisher = Publisher(config)
	sent = []
	publisher.connection = SimpleNamespace(is_closed=False)
	publisher.channel = SimpleNamespace(basic_publish=lambda **kw: sent.append(kw))
	publisher.publish_snapshot(make_manager(tmp_path, slots=[SLOT_A, SLOT_B]).snapshot(now=1))
	assert sent[0]["routing_key"] == "slot.snapshot.v1"
	try:
		publisher.publish_snapshot({"timestamp": "1970-01-01T00:00:01Z", "slots": [{"slot_id": "A1"}]})
	except ValueError:
		pass
	else:
		raise AssertionError("an invalid snapshot was sent")
	assert len(sent) == 1


def test_the_first_snapshot_waits_an_interval_so_cameras_can_report_first(tmp_path):
	# Without its saved state every slot starts free: announcing that would end the stays of cars that are still parked.
	class OneRound:
		def __init__(self):
			self.rounds = 0
			self.stop_event = self

		def is_set(self):
			return self.rounds > 0

		def wait(self, _seconds):
			self.rounds += 1

	outbox, publisher, manager = Outbox(), SnapshotPublisher(), make_manager(tmp_path, slots=[SLOT_A])
	main._flush_loop(OneRound(), outbox, publisher, manager, 60)
	assert publisher.sent == []
	main._flush_loop(OneRound(), outbox, publisher, manager, 0)
	assert len(publisher.sent) == 1
