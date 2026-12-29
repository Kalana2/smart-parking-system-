"""Defences against forged frames and damaged data files (security review, 2026-12-29)."""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.append(str(SRC_DIR))
sys.path.append(str(Path(__file__).resolve().parent))

import main
from outbox import Outbox
from publisher import Publisher
from slot_manager import MAX_SLOTS, SlotManager
from test_consumer import CAR, SCHEMAS, VEHICLE, deliver, setup
from test_slot_manager import SLOT_A, car, make_manager


def frame(timestamp, vehicles=CAR):
	return json.dumps(
		{
			"event_id": "b3e1a8af-4ae5-43da-9a0e-fb08e758b818",
			"timestamp": timestamp,
			"frame_id": 1,
			"camera_id": "cam",
			"vehicles": vehicles,
		}
	).encode()


def iso(seconds_from_now):
	return (datetime.now(timezone.utc) + timedelta(seconds=seconds_from_now)).isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize("timestamp", ["0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59Z", "not a time"])
def test_a_frame_dated_out_of_range_changes_nothing(tmp_path, timestamp, capsys):
	app = setup(tmp_path)
	deliver(app.consumer, VEHICLE, frame(timestamp))
	assert app.manager.get_state("A1")["status"] == "free"
	assert app.publisher.sent == []
	assert "processing failed" in capsys.readouterr().out
	app.manager.snapshot()  # still works


def test_a_frame_a_little_ahead_of_this_clock_is_accepted(tmp_path):
	app = setup(tmp_path)
	deliver(app.consumer, VEHICLE, frame(iso(60)))
	assert app.manager.get_state("A1")["status"] == "occupied"


def test_a_change_that_cannot_be_announced_leaves_the_slot_as_it_was(tmp_path):
	manager = make_manager(tmp_path)
	with pytest.raises((ValueError, OverflowError, OSError)):
		manager.process_vehicles([car(7)], "cam_a", now=-62135600000)  # before year 1: no event time can be written
	assert manager.get_state("A1")["status"] == "free"
	manager.snapshot()


def test_a_map_file_with_too_many_slots_is_refused(tmp_path):
	slots = [
		{
			"slot_id": f"S{i}",
			"polygon": [[i % 25 * 3, i // 25 * 3], [i % 25 * 3 + 2, i // 25 * 3], [i % 25 * 3 + 2, i // 25 * 3 + 2]],
			"label": "",
		}
		for i in range(MAX_SLOTS + 1)
	]
	path = tmp_path / "map.json"
	path.write_text(json.dumps({"cameras": [], "slots": slots}))
	with pytest.raises(ValueError, match="at most"):
		SlotManager(str(path), camera_timeout_sec=10)


@pytest.mark.parametrize("updated", [1e20, -1e20, 253402300800])
def test_a_saved_time_out_of_range_is_ignored(tmp_path, updated, capsys):
	make_manager(tmp_path, slots=[SLOT_A])
	state = tmp_path / "state.json"
	state.write_text(json.dumps({"A1": {"track_id": 7, "camera_id": "cam_a", "updated": updated}}))
	manager = SlotManager(str(tmp_path / "map.json"), camera_timeout_sec=10, state_path=str(state))
	assert manager.get_state("A1")["status"] == "free"
	manager.snapshot()
	assert "ignoring saved state of A1" in capsys.readouterr().out


class Channel:
	def __init__(self):
		self.calls = 0

	def basic_publish(self, **kw):
		self.calls += 1
		raise RuntimeError("broker down")


def test_a_snapshot_is_tried_once_and_never_holds_the_lock_through_retries(tmp_path, monkeypatch):
	config = SimpleNamespace(
		publish_schema_path=str(SCHEMAS / "slot.updated.v1.json"),
		snapshot_schema_path=str(SCHEMAS / "slot.snapshot.v1.json"),
		rabbitmq_exchange="events",
		rabbitmq_publish_key="slot.updated.v1",
		rabbitmq_snapshot_key="slot.snapshot.v1",
		rabbitmq_retry_max=5,
		rabbitmq_retry_base_sec=1.0,
	)
	publisher = Publisher(config)
	publisher.connection, publisher.channel = SimpleNamespace(is_closed=False), Channel()
	slept = []
	monkeypatch.setattr("publisher.time.sleep", slept.append)
	with pytest.raises(RuntimeError):
		publisher.publish_snapshot(make_manager(tmp_path, slots=[SLOT_A]).snapshot(now=1))
	assert publisher.channel.calls == 1 and slept == []


class BadSnapshot:
	def publish(self, event):
		pass

	def publish_snapshot(self, event):
		raise ValueError("Event schema validation failed: " + "x" * 50000)


def test_an_invalid_snapshot_waits_a_whole_interval_and_logs_one_short_line(tmp_path, capsys):
	manager, outbox = make_manager(tmp_path, slots=[SLOT_A]), Outbox()
	last = main.maybe_snapshot(outbox, BadSnapshot(), manager, None, now=1000, interval=60)
	assert last == 1000  # it will be just as invalid in a second
	assert max(len(line) for line in capsys.readouterr().out.splitlines()) <= 300
