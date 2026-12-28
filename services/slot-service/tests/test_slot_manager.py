import json
import sys
import threading
from pathlib import Path

from jsonschema import Draft202012Validator


SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.append(str(SRC_DIR))

from slot_manager import SlotManager


SLOT = {"slot_id": "A1", "polygon": [[0, 0], [10, 0], [10, 10], [0, 10]]}


def make_manager(tmp_path):
    path = tmp_path / "slot_defs.json"
    path.write_text(json.dumps({"camera_id": "cam", "slots": [SLOT]}), encoding="utf-8")
    return SlotManager(str(path), iou_threshold=0.3, camera_id="cam")


def car(track_id, bbox=(0, 0, 10, 10)):
    return {"track_id": track_id, "bbox": list(bbox)}


def test_occupy_is_reported_once(tmp_path):
    manager = make_manager(tmp_path)
    [change] = manager.process_vehicles([car(7)], "cam")
    assert (change["slot_id"], change["status"], change["track_id"]) == ("A1", "occupied", 7)
    assert manager.process_vehicles([car(7)], "cam") == []


def test_low_overlap_does_not_occupy(tmp_path):
    manager = make_manager(tmp_path)
    assert manager.process_vehicles([car(7, (9, 9, 30, 30))], "cam") == []


def test_free_when_vehicle_leaves(tmp_path):
    manager = make_manager(tmp_path)
    manager.process_vehicles([car(7)], "cam")
    [change] = manager.process_vehicles([], "cam")
    assert (change["slot_id"], change["status"]) == ("A1", "free")
    assert manager.get_state("A1")["track_id"] == -1
    assert manager.process_vehicles([], "cam") == []


def test_changes_match_published_schema(tmp_path):
    schema_path = Path(__file__).resolve().parents[3] / "shared/events/slot.updated.v1.json"
    validator = Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8")))
    manager = make_manager(tmp_path)
    changes = manager.process_vehicles([car(7)], "cam") + manager.process_vehicles([], "cam")
    for change in changes:
        validator.validate({**change, "event_id": "b3e1a8af-4ae5-43da-9a0e-fb08e758b818"})
    assert changes[1]["track_id"] == 7  # the free event names the vehicle that left


def test_update_definitions_does_not_deadlock(tmp_path):
    manager = make_manager(tmp_path)
    worker = threading.Thread(target=manager.update_definitions, args=({"slots": [SLOT]},), daemon=True)
    worker.start()
    worker.join(timeout=2)
    assert not worker.is_alive()
