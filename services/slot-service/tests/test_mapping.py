import sys
from pathlib import Path

import pytest


SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.append(str(SRC_DIR))

from mapping import CameraMap

# A 10 x 15 m rectangle on the ground (y grows downwards on the map), seen in a 640x360 picture.
IMAGE = [[120, 300], [520, 310], [430, 120], [200, 115]]
GROUND = [[0, 0], [10, 0], [10, 15], [0, 15]]


def make(**overrides):
	args = {"camera_id": "cam", "image_points": IMAGE, "map_points": GROUND}
	args.update(overrides)
	return CameraMap(**args)


def test_calibration_points_land_on_their_ground_positions():
	camera = make()
	for pixel, ground in zip(IMAGE, GROUND):
		assert camera.project(*pixel) == pytest.approx(ground, abs=1e-6)
	assert camera.error_m < 1e-6


def test_a_point_between_the_corners_lands_between_them():
	x, y = make().project(320, 210)
	assert 0 < x < 10 and 0 < y < 15


def test_ground_point_is_bottom_centre_or_centre():
	assert make().ground_point_of([100, 10, 200, 90]) == (150, 90)
	assert make(ground_point="center").ground_point_of([100, 10, 200, 90]) == (150, 50)


def test_bad_calibrations_are_rejected():
	bad = {
		"too few points": {"image_points": IMAGE[:3], "map_points": GROUND[:3]},
		"mismatched counts": {"map_points": GROUND[:3]},
		"duplicate pixel": {"image_points": [IMAGE[0]] * 2 + IMAGE[2:]},
		"duplicate ground point": {"map_points": [GROUND[0]] * 2 + GROUND[2:]},
		"collinear": {"image_points": [[0, 0], [10, 10], [20, 20], [30, 30]]},
		"not a number": {"image_points": [[float("nan"), 0]] + IMAGE[1:]},
		"absurd distance": {"map_points": [[0, 0], [1e6, 0], [1e6, 1e6], [0, 1e6]]},
		"unknown ground point": {"ground_point": "top"},
		"inconsistent points": {"map_points": [[0, 0], [10, 0], [0, 15], [10, 15]]},
	}
	for name, overrides in bad.items():
		with pytest.raises(ValueError):
			make(**overrides)
			pytest.fail(name)


def test_points_beyond_the_horizon_are_not_projected():
	# Looking down a road: the horizon is the line y=100 in the picture. A pixel above it is not on the ground.
	camera = CameraMap("cam", [[100, 300], [540, 300], [400, 200], [240, 200]], [[0, 0], [4, 0], [4, 20], [0, 20]])
	assert camera.project(320, 250) is not None
	assert camera.project(320, 50) is None
