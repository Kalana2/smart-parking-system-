import json
import sys
from pathlib import Path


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
