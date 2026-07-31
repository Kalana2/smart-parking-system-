import numpy as np

from plate_detector import PlateDetector


class _Config:
	plate_model_path = ""


def _frame(width=640, height=480):
	return np.zeros((height, width, 3), dtype=np.uint8)


def test_heuristic_bbox_inside_vehicle():
	detector = PlateDetector(_Config())
	frame = _frame()
	bbox = [100, 200, 500, 460]
	plate = detector.detect(frame, bbox)
	x1, y1, x2, y2 = plate
	assert x1 >= bbox[0]
	assert y1 >= bbox[1]
	assert x2 <= bbox[2]
	assert y2 <= bbox[3]
	assert y2 < bbox[3]


def test_heuristic_bbox_bottom_center():
	detector = PlateDetector(_Config())
	frame = _frame()
	plate = detector.detect(frame, [0, 0, 640, 480])
	x1, y1, x2, y2 = plate
	assert x1 > 0 and x2 < 640
	assert y1 == 312.0
	assert y2 == 456.0


def test_heuristic_bbox_clamped_to_frame():
	detector = PlateDetector(_Config())
	frame = _frame()
	plate = detector.detect(frame, [300, 300, 700, 600])
	assert plate[2] <= 640.0
	assert plate[3] <= 480.0
