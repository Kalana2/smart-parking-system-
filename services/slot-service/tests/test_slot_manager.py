import json
import sys
import threading
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator


SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.append(str(SRC_DIR))
sys.path.append(str(Path(__file__).resolve().parent))

from scene import make as scene_camera, to_pixel
from outbox import Outbox
from slot_manager import SlotManager

SLOT_A = {"slot_id": "A1", "polygon": [[0, 0], [10, 0], [10, 10], [0, 10]], "label": ""}
SLOT_B = {"slot_id": "B1", "polygon": [[20, 0], [30, 0], [30, 10], [20, 10]], "label": ""}
# Identity-like calibration: one pixel is one decimetre, so pixel (50, 50) is map point (5, 5).
CAMERA_POINTS = {
	"image_points": [[0, 0], [100, 0], [100, 100], [0, 100], [60, 30], [30, 70]],
	"map_points": [[0, 0], [10, 0], [10, 10], [0, 10], [6, 3], [3, 7]],
}
# The same ground seen shifted: pixel (50, 50) is map point (25, 5), inside slot B1.
CAMERA_B_POINTS = {
	"image_points": [[0, 0], [100, 0], [100, 100], [0, 100], [60, 30], [30, 70]],
	"map_points": [[20, 0], [30, 0], [30, 10], [20, 10], [26, 3], [23, 7]],
}
SCHEMA = Path(__file__).resolve().parents[3] / "shared/events/slot.updated.v1.json"


def make_manager(tmp_path, slots=(SLOT_A, SLOT_B)):
	manager = SlotManager(str(tmp_path / "map.json"), camera_timeout_sec=10)
	manager.set_camera("cam_a", **CAMERA_POINTS)
	manager.set_camera("cam_b", **CAMERA_B_POINTS)
	manager.set_slots(list(slots), now=0)
	return manager


def car(track_id, x=50, y=50, cls="car"):
	return {"track_id": track_id, "class": cls, "bbox": [x - 5, y - 10, x + 5, y]}


def statuses(changes):
	return [(c["slot_id"], c["status"], c["track_id"], c["camera_id"]) for c in changes]


def test_occupy_is_reported_once_and_free_names_the_departed_vehicle(tmp_path):
	manager = make_manager(tmp_path)
	assert statuses(manager.process_vehicles([car(7)], "cam_a", now=1)) == [("A1", "occupied", 7, "cam_a")]
	assert manager.process_vehicles([car(7)], "cam_a", now=2) == []
	assert statuses(manager.process_vehicles([], "cam_a", now=3)) == [("A1", "free", 7, "cam_a")]
	assert manager.process_vehicles([], "cam_a", now=4) == []


def test_events_match_the_published_schema(tmp_path):
	validator = Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))
	manager = make_manager(tmp_path)
	changes = manager.process_vehicles([car(7)], "cam_a", now=1) + manager.process_vehicles([], "cam_a", now=2)
	assert len(changes) == 2
	for change in changes:
		validator.validate({**change, "event_id": "b3e1a8af-4ae5-43da-9a0e-fb08e758b818"})


def test_event_time_is_the_frames_time(tmp_path):
	manager = make_manager(tmp_path)
	[change] = manager.process_vehicles([car(7)], "cam_a", now=1767225600)
	assert change["timestamp"] == "2026-01-01T00:00:00Z"


def test_people_and_other_objects_do_not_occupy_slots(tmp_path):
	manager = make_manager(tmp_path)
	assert manager.process_vehicles([car(1, cls="person"), car(2, cls="dog")], "cam_a", now=1) == []


def test_another_camera_cannot_free_a_slot(tmp_path):
	manager = make_manager(tmp_path)
	manager.process_vehicles([car(7)], "cam_a", now=1)
	# cam_b's frame is empty; its view of A1 (none) says nothing about the car cam_a sees.
	assert manager.process_vehicles([], "cam_b", now=2) == []
	assert manager.get_state("A1")["status"] == "occupied"


def test_still_in_the_slot_keeps_the_same_occupant(tmp_path):
	manager = make_manager(tmp_path)
	manager.process_vehicles([car(7)], "cam_a", now=1)
	assert manager.process_vehicles([car(7), car(9, x=60, y=60)], "cam_a", now=2) == []
	assert manager.get_state("A1")["track_id"] == 7


def test_tracker_id_switch_is_reported_as_a_new_occupant(tmp_path):
	manager = make_manager(tmp_path)
	manager.process_vehicles([car(7)], "cam_a", now=1)
	assert statuses(manager.process_vehicles([car(8)], "cam_a", now=2)) == [("A1", "occupied", 8, "cam_a")]


def test_unknown_camera_is_ignored(tmp_path):
	assert make_manager(tmp_path).process_vehicles([car(7)], "cam_zzz", now=1) == []


def test_silent_camera_keeps_its_slot_but_is_marked_stale(tmp_path):
	manager = make_manager(tmp_path)
	manager.process_vehicles([car(7)], "cam_a", now=1)
	assert manager.get_state("A1", now=5)["stale"] is False
	state = manager.get_state("A1", now=100)
	assert (state["status"], state["stale"]) == ("occupied", True)
	assert manager.live(now=100)["vehicles"] == []


def test_another_camera_takes_over_a_stale_slot(tmp_path):
	manager = make_manager(tmp_path)
	manager.process_vehicles([car(7)], "cam_a", now=1)
	# cam_b's pixel (50, 50) is inside B1, so use a camera that sees A1 instead.
	manager.set_camera("cam_c", **CAMERA_POINTS)
	assert statuses(manager.process_vehicles([car(3)], "cam_c", now=100)) == [("A1", "occupied", 3, "cam_c")]


def test_deleting_an_occupied_slot_frees_it_first(tmp_path):
	manager = make_manager(tmp_path)
	manager.process_vehicles([car(7)], "cam_a", now=1)
	assert statuses(manager.set_slots([SLOT_B], now=2)) == [("A1", "free", 7, "cam_a")]
	assert manager.get_state("A1") is None


def test_map_survives_restart_and_corrupt_file_is_not_overwritten(tmp_path):
	make_manager(tmp_path)
	again = SlotManager(str(tmp_path / "map.json"), camera_timeout_sec=10)
	assert [s["slot_id"] for s in again.get_map()["slots"]] == ["A1", "B1"]
	assert [c["camera_id"] for c in again.get_map()["cameras"]] == ["cam_a", "cam_b"]
	(tmp_path / "map.json").write_text("{not json", encoding="utf-8")
	with pytest.raises(ValueError):
		SlotManager(str(tmp_path / "map.json"), camera_timeout_sec=10)
	assert (tmp_path / "map.json").read_text(encoding="utf-8") == "{not json"


def test_bad_slots_are_rejected(tmp_path):
	manager = make_manager(tmp_path)
	for bad in (
		[{"slot_id": "", "polygon": SLOT_A["polygon"]}],
		[{"slot_id": "x", "polygon": [[0, 0], [1, 1]]}],
		[{"slot_id": "x", "polygon": [[0, 0], [1, 1], [2, 2]]}],  # no area
		[{"slot_id": "x", "polygon": [[0, 0], [10, 10], [10, 0], [0, 10]]}],  # bow tie
		[{"slot_id": "x", "polygon": [[0, 0], [float("nan"), 1], [2, 5]]}],
		[SLOT_A, SLOT_A],
	):
		with pytest.raises(ValueError):
			manager.set_slots(bad, now=0)
	assert len(manager.get_map()["slots"]) == 2


def test_saving_the_map_while_frames_arrive_does_not_deadlock(tmp_path):
	manager = make_manager(tmp_path)
	worker = threading.Thread(target=lambda: manager.set_slots([SLOT_A], now=1), daemon=True)
	worker.start()
	worker.join(timeout=2)
	assert not worker.is_alive()


def test_plate_labels_the_occupant_but_never_changes_slot_state(tmp_path):
	manager = make_manager(tmp_path)
	manager.process_vehicles([car(7)], "cam_a", now=1)
	manager.note_plate("cam_a", 7, "ABC1234")
	assert manager.get_state("A1")["plate"] == "ABC1234"
	manager.note_plate("cam_a", 7, "ABC1284")  # a misread
	assert manager.process_vehicles([car(7)], "cam_a", now=2) == []
	assert manager.get_state("A1")["status"] == "occupied"


def test_plate_is_forgotten_when_its_track_leaves_the_camera(tmp_path):
	manager = make_manager(tmp_path)
	manager.process_vehicles([car(7)], "cam_a", now=1)
	manager.note_plate("cam_a", 7, "ABC1234")
	manager.process_vehicles([], "cam_a", now=2)
	manager.process_vehicles([car(7, x=500, y=500)], "cam_a", now=3)  # a different car reusing id 7
	assert manager.live(now=3)["vehicles"][0]["plate"] == ""


def test_same_plate_on_two_cameras_is_one_car_at_its_latest_sighting(tmp_path):
	manager = make_manager(tmp_path)
	manager.process_vehicles([car(7)], "cam_a", now=1)
	manager.note_plate("cam_a", 7, "ABC1234")
	manager.process_vehicles([car(3)], "cam_b", now=4)
	manager.note_plate("cam_b", 3, "ABC1234")
	[dot] = [v for v in manager.live(now=5)["vehicles"] if v["plate"] == "ABC1234"]
	assert dot["camera_id"] == "cam_b"


def strict_manager(tmp_path, **options):
	manager = SlotManager(str(tmp_path / "map.json"), camera_timeout_sec=10, **options)
	manager.set_camera("cam_a", **CAMERA_POINTS)
	manager.set_camera("cam_b", **CAMERA_B_POINTS)
	manager.set_slots([SLOT_A, SLOT_B], now=0)
	return manager


def test_a_slot_changes_only_after_consecutive_confirming_frames(tmp_path):
	manager = strict_manager(tmp_path, confirm_frames=3)
	assert manager.process_vehicles([car(7)], "cam_a", now=1) == []
	assert manager.process_vehicles([], "cam_a", now=2) == []  # a one-frame blip
	assert manager.process_vehicles([car(7)], "cam_a", now=3) == []
	assert manager.process_vehicles([car(7)], "cam_a", now=4) == []
	assert statuses(manager.process_vehicles([car(7)], "cam_a", now=5)) == [("A1", "occupied", 7, "cam_a")]
	assert manager.process_vehicles([], "cam_a", now=6) == []  # one missed detection does not free it
	assert manager.process_vehicles([car(7)], "cam_a", now=7) == []
	assert manager.process_vehicles([], "cam_a", now=8) == []
	assert manager.process_vehicles([], "cam_a", now=9) == []
	assert statuses(manager.process_vehicles([], "cam_a", now=10)) == [("A1", "free", 7, "cam_a")]


def test_frames_from_other_cameras_do_not_restart_the_count(tmp_path):
	manager = strict_manager(tmp_path, confirm_frames=2)
	manager.process_vehicles([car(7)], "cam_a", now=1)
	manager.process_vehicles([], "cam_b", now=1.5)  # cam_b cannot see A1 and says nothing about it
	assert statuses(manager.process_vehicles([car(7)], "cam_a", now=2)) == [("A1", "occupied", 7, "cam_a")]


def test_one_frame_where_a_dot_jumps_is_smoothed_away(tmp_path):
	manager = strict_manager(tmp_path, smooth_frames=3)
	manager.process_vehicles([car(7, x=150, y=50)], "cam_a", now=1)  # off the map's slots
	manager.process_vehicles([car(7, x=150, y=50)], "cam_a", now=2)
	assert manager.process_vehicles([car(7)], "cam_a", now=3) == []  # one frame inside the slot: median stays outside
	assert statuses(manager.process_vehicles([car(7)], "cam_a", now=4)) == [("A1", "occupied", 7, "cam_a")]


def test_detections_where_one_pixel_means_too_much_ground_are_ignored(tmp_path):
	manager = SlotManager(str(tmp_path / "map.json"), camera_timeout_sec=10, max_m_per_px=0.09)
	camera = scene_camera()
	manager.set_camera("cam", camera.image_points, camera.map_points, image_width=640, image_height=360)
	manager.set_slots(
		[
			{"slot_id": "NEAR", "polygon": [[3, 0], [7, 0], [7, 2], [3, 2]]},
			{"slot_id": "FAR", "polygon": [[3, 13], [7, 13], [7, 15], [3, 15]]},
		],
		now=0,
	)

	def vehicle(ground, track_id):
		px, py = to_pixel(ground)
		return {"track_id": track_id, "class": "car", "bbox": [px - 10, py - 20, px + 10, py]}

	near, far = vehicle([5, 1], 1), vehicle([5, 14], 2)
	assert statuses(manager.process_vehicles([near], "cam", now=1)) == [("NEAR", "occupied", 1, "cam")]
	assert manager.process_vehicles([near, far], "cam", now=2) == []  # FAR stays free: that car is too far to place
	assert [v["track_id"] for v in manager.live(now=2)["vehicles"]] == [1]


def test_camera_calibration_survives_a_restart(tmp_path):
	manager = SlotManager(str(tmp_path / "map.json"), camera_timeout_sec=10)
	camera = scene_camera(k1=-0.12)
	saved = manager.set_camera("cam", camera.image_points, camera.map_points, image_width=640, image_height=360)
	again = SlotManager(str(tmp_path / "map.json"), camera_timeout_sec=10).get_map()["cameras"][0]
	assert again["distortion"] == saved["distortion"] != 0
	assert again["point_errors_m"] == saved["point_errors_m"]


def test_a_failed_save_changes_nothing_in_memory(tmp_path, monkeypatch):
	manager = make_manager(tmp_path)
	manager.process_vehicles([car(7)], "cam_a", now=1)

	def broken(*args, **kwargs):
		raise OSError(28, "No space left on device")

	monkeypatch.setattr(manager, "_write", broken)
	with pytest.raises(OSError):
		manager.set_slots([], now=2)
	with pytest.raises(OSError):
		manager.set_camera("cam_c", **CAMERA_POINTS)
	assert [s["slot_id"] for s in manager.get_map()["slots"]] == ["A1", "B1"]
	assert [c["camera_id"] for c in manager.get_map()["cameras"]] == ["cam_a", "cam_b"]
	assert manager.get_state("A1")["status"] == "occupied"  # the car is still there for the next frame


def test_a_map_wider_than_the_limit_is_refused_before_anything_changes(tmp_path):
	manager = make_manager(tmp_path)
	with pytest.raises(ValueError, match="larger"):
		manager.set_slots([SLOT_A, {"slot_id": "W", "polygon": [[0, 0], [500, 0], [500, 5], [0, 5]]}], now=1)
	assert len(manager.get_map()["slots"]) == 2
	spread = {"image_points": CAMERA_POINTS["image_points"], "map_points": [[x * 40, y * 40] for x, y in CAMERA_POINTS["map_points"]]}
	with pytest.raises(ValueError, match="larger"):
		manager.set_camera("cam_far", **spread)
	assert "cam_far" not in [c["camera_id"] for c in manager.get_map()["cameras"]]


def test_ids_and_labels_must_be_clean_text(tmp_path):
	manager = make_manager(tmp_path)
	for bad in (
		{"slot_id": "A\n", "polygon": SLOT_A["polygon"]},
		{"slot_id": "x", "label": "\ud800", "polygon": SLOT_A["polygon"]},
	):
		with pytest.raises(ValueError):
			manager.set_slots([bad], now=1)


def test_deleting_a_camera_frees_the_slots_it_held_and_forgets_it(tmp_path):
	manager = make_manager(tmp_path)
	manager.process_vehicles([car(7)], "cam_a", now=1)
	manager.note_plate("cam_a", 7, "ABC1234")
	assert statuses(manager.delete_camera("cam_a", now=2)) == [("A1", "free", 7, "cam_a")]
	assert manager.get_state("A1")["status"] == "free"
	assert manager.delete_camera("cam_a", now=3) == []
	assert [c["camera_id"] for c in manager.get_map()["cameras"]] == ["cam_b"]
	assert manager.note_plate("cam_a", 7, "ABC1234") is None  # a camera that is gone keeps no plates


def test_adding_slots_from_several_threads_loses_none(tmp_path):
	manager = make_manager(tmp_path, slots=())
	threads = [
		threading.Thread(target=manager.add_slot, args=({"slot_id": f"L{i}", "polygon": [[i * 3, 0], [i * 3 + 2, 0], [i * 3 + 2, 2]]},))
		for i in range(12)
	]
	for t in threads:
		t.start()
	for t in threads:
		t.join(5)
	assert sorted(s["slot_id"] for s in manager.get_map()["slots"]) == sorted(f"L{i}" for i in range(12))
	with pytest.raises(ValueError):
		manager.add_slot({"slot_id": "L0", "polygon": [[0, 0], [1, 0], [1, 1]]})


def test_recalibrating_forgets_smoothed_positions(tmp_path):
	manager = strict_manager(tmp_path, smooth_frames=5)
	for second in range(4):
		manager.process_vehicles([car(7, x=150, y=50)], "cam_a", now=second)  # between the slots
	manager.set_camera("cam_a", **CAMERA_POINTS)
	assert statuses(manager.process_vehicles([car(7)], "cam_a", now=10)) == [("A1", "occupied", 7, "cam_a")]


def three_cameras(tmp_path, **options):
	manager = strict_manager(tmp_path, **options)
	manager.set_camera("cam_c", **CAMERA_POINTS)  # a second camera that sees the same ground as cam_a
	return manager


def feed(manager, camera, frames, start):
	"""Send one frame per second; `frames` is a list of vehicle lists. Returns all the changes."""
	changes = []
	for i, vehicles in enumerate(frames):
		changes += manager.process_vehicles(vehicles, camera, now=start + i)
	return changes


def test_taking_over_a_silent_cameras_slot_needs_the_same_confirmation(tmp_path):
	manager = three_cameras(tmp_path, confirm_frames=3)
	feed(manager, "cam_a", [[car(7)]] * 3, start=0)
	assert statuses(feed(manager, "cam_c", [[car(9)], [], [], []], start=20)) == []  # one frame, then gone
	assert manager.get_state("A1")["track_id"] == 7  # still held by the silent camera, nothing freed
	assert statuses(feed(manager, "cam_c", [[car(9)]] * 3, start=30)) == [("A1", "occupied", 9, "cam_c")]


def test_a_slot_is_not_freed_while_another_live_camera_still_sees_the_car(tmp_path):
	manager = three_cameras(tmp_path, confirm_frames=3)
	feed(manager, "cam_a", [[car(7)]] * 3, start=0)
	changes = []
	for second in range(3, 9):
		changes += manager.process_vehicles([], "cam_a", now=second)  # cam_a lost the car behind something
		changes += manager.process_vehicles([car(5)], "cam_c", now=second + 0.5)
	assert [c["status"] for c in changes] == ["occupied"]
	assert (changes[0]["camera_id"], changes[0]["track_id"]) == ("cam_c", 5)


def test_one_missed_detection_while_another_car_passes_is_not_a_change_of_occupant(tmp_path):
	manager = strict_manager(tmp_path, confirm_frames=3)
	feed(manager, "cam_a", [[car(7)]] * 3, start=0)
	assert feed(manager, "cam_a", [[car(9)], [car(7)]], start=10) == []
	assert feed(manager, "cam_a", [[car(9)], [car(9)]], start=20) == []
	assert statuses(feed(manager, "cam_a", [[car(9)]], start=30)) == [("A1", "occupied", 9, "cam_a")]


def test_a_car_that_left_while_the_service_was_down_is_freed_after_a_restart(tmp_path):
	options = {"camera_timeout_sec": 10, "state_path": str(tmp_path / "state.json")}
	first = SlotManager(str(tmp_path / "map.json"), **options)
	first.set_camera("cam_a", **CAMERA_POINTS)
	first.set_slots([SLOT_A], now=0)
	first.process_vehicles([car(7)], "cam_a", now=1)
	again = SlotManager(str(tmp_path / "map.json"), **options)
	assert again.get_state("A1")["status"] == "occupied"
	assert statuses(again.process_vehicles([], "cam_a", now=100)) == [("A1", "free", 7, "cam_a")]


def test_a_damaged_or_unwritable_state_file_never_blocks_slot_events(tmp_path):
	(tmp_path / "state.json").write_text("{oops", encoding="utf-8")
	manager = SlotManager(str(tmp_path / "map.json"), camera_timeout_sec=10, state_path=str(tmp_path / "state.json"))
	manager.set_camera("cam_a", **CAMERA_POINTS)
	manager.set_slots([SLOT_A], now=0)
	assert statuses(manager.process_vehicles([car(7)], "cam_a", now=1)) == [("A1", "occupied", 7, "cam_a")]
	broken = SlotManager(str(tmp_path / "map2.json"), camera_timeout_sec=10, state_path=str(tmp_path / "no" / "such" / "state.json"))
	broken.set_camera("cam_a", **CAMERA_POINTS)
	broken.set_slots([SLOT_A], now=0)
	assert statuses(broken.process_vehicles([car(7)], "cam_a", now=1)) == [("A1", "occupied", 7, "cam_a")]


def test_an_unknown_camera_is_reported_once(tmp_path, capsys):
	manager = make_manager(tmp_path)
	for second in range(3):
		manager.process_vehicles([car(7)], "cam_zzz", now=second)
	assert capsys.readouterr().out.count("cam_zzz") == 1


def test_events_are_queued_in_the_order_the_state_changed(tmp_path):
	outbox = Outbox()
	manager = SlotManager(str(tmp_path / "map.json"), camera_timeout_sec=10, outbox=outbox)
	manager.set_camera("cam_a", **CAMERA_POINTS)
	manager.set_slots([SLOT_A], now=0)
	manager.process_vehicles([car(7)], "cam_a", now=1)
	manager.set_slots([], now=2)
	sent = []
	outbox.flush(sent.append)
	assert [(e["slot_id"], e["status"]) for e in sent] == [("A1", "occupied"), ("A1", "free")]


def test_unsent_events_and_occupancy_survive_a_restart_together(tmp_path):
	paths = {"state_path": str(tmp_path / "state.json")}
	first_box = Outbox(path=str(tmp_path / "outbox.json"))
	first = SlotManager(str(tmp_path / "map.json"), camera_timeout_sec=10, outbox=first_box, **paths)
	first.set_camera("cam_a", **CAMERA_POINTS)
	first.set_slots([SLOT_A], now=0)
	first.process_vehicles([car(7)], "cam_a", now=1)  # the broker is down: nothing is sent
	box = Outbox(path=str(tmp_path / "outbox.json"))
	again = SlotManager(str(tmp_path / "map.json"), camera_timeout_sec=10, outbox=box, **paths)
	assert again.process_vehicles([car(7)], "cam_a", now=100) == []  # same car, nothing new to say
	sent = []
	box.flush(sent.append)
	assert [(e["slot_id"], e["status"], e["track_id"]) for e in sent] == [("A1", "occupied", 7)]


def test_nonsense_in_the_state_file_is_ignored_slot_by_slot(tmp_path):
	import json as _json

	(tmp_path / "state.json").write_text(
		_json.dumps(
			{
				"A1": {"track_id": -1, "camera_id": "cam_a", "updated": 5},
				"B1": {"track_id": 3, "camera_id": "cam_b", "updated": float("nan")},
			}
		),
		encoding="utf-8",
	)
	manager = SlotManager(str(tmp_path / "map.json"), camera_timeout_sec=10, state_path=str(tmp_path / "state.json"))
	manager.set_camera("cam_a", **CAMERA_POINTS)
	manager.set_slots([SLOT_A, SLOT_B], now=0)
	assert [s["status"] for s in manager.get_states()] == ["free", "free"]
	assert manager.live(now=1)["slots"]  # and the page's data can be built


def test_a_camera_that_died_before_the_car_left_does_not_inherit_the_slot(tmp_path):
	manager = three_cameras(tmp_path, confirm_frames=3)
	feed(manager, "cam_a", [[car(7)]] * 3, start=1)
	for second in (3.5, 4.5, 5.5):
		manager.process_vehicles([car(8)], "cam_c", now=second)  # cam_c sees the car too, then goes silent
	changes = feed(manager, "cam_a", [[], [], []], start=8)
	assert statuses(changes) == [("A1", "free", 7, "cam_a")]
	assert feed(manager, "cam_a", [[]] * 20, start=12) == []
	assert manager.get_state("A1")["status"] == "free"


def test_a_car_another_camera_glimpses_once_does_not_cause_a_false_handover(tmp_path):
	manager = three_cameras(tmp_path, confirm_frames=3)
	feed(manager, "cam_a", [[car(7)]] * 3, start=1)
	changes = []
	changes += manager.process_vehicles([], "cam_a", now=8)
	changes += manager.process_vehicles([car(99)], "cam_c", now=8.2)  # a passing car, seen once
	changes += manager.process_vehicles([], "cam_a", now=9)
	changes += manager.process_vehicles([], "cam_c", now=9.2)
	changes += manager.process_vehicles([], "cam_a", now=10)
	assert statuses(changes) == [("A1", "free", 7, "cam_a")]
