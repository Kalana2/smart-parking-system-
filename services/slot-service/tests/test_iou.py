import sys
from pathlib import Path

import pytest


SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.append(str(SRC_DIR))

from iou import bbox_iou, bbox_to_polygon, match_vehicle_to_slot


def test_bbox_iou():
    assert bbox_iou([0, 0, 10, 10], [0, 0, 10, 10]) == 1.0
    assert bbox_iou([0, 0, 10, 10], [20, 20, 30, 30]) == 0.0
    assert bbox_iou([0, 0, 10, 10], [5, 0, 15, 10]) == pytest.approx(1 / 3)


def test_zero_area_bbox_has_no_overlap():
    assert bbox_iou([0, 0, 0, 0], [0, 0, 10, 10]) == 0.0


def test_match_vehicle_to_slot_polygon():
    slot = bbox_to_polygon([0, 0, 10, 10])
    assert match_vehicle_to_slot([0, 0, 10, 5], slot) == pytest.approx(0.5)
