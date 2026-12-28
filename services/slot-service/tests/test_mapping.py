import math
import random
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest


SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.append(str(SRC_DIR))

from mapping import CameraMap

WIDTH, HEIGHT = 640, 360
# The true camera: a 10 x 15 m rectangle of ground seen as a trapezoid in a 640x360 picture.
GROUND_TO_IMAGE = cv2.getPerspectiveTransform(
	np.float32([[0, 0], [10, 0], [10, 15], [0, 15]]), np.float32([[120, 300], [520, 310], [430, 120], [200, 115]])
)
GRID = [[2, 2], [8, 2], [5, 5], [2, 9], [8, 9], [5, 13], [3, 14], [9, 14], [5, 8]]


def to_pixel(ground, k1=0.0):
	"""What the camera records for a ground point: perspective, then lens bend (same model as the service)."""
	x, y, w = GROUND_TO_IMAGE @ [ground[0], ground[1], 1.0]
	undistorted = np.array([x / w, y / w])
	centre, half_diagonal = np.array([WIDTH / 2, HEIGHT / 2]), math.hypot(WIDTH, HEIGHT) / 2
	pixel = undistorted
	for _ in range(80):  # find the distorted pixel whose undistorted position is `undistorted`
		q = (pixel - centre) / half_diagonal
		pixel = centre + (undistorted - centre) / (1 + k1 * q @ q)
	return pixel.tolist()


def make(points=GRID, k1=0.0, **overrides):
	args = {
		"camera_id": "cam",
		"image_points": [to_pixel(p, k1) for p in points],
		"map_points": [list(map(float, p)) for p in points],
		"image_width": WIDTH,
		"image_height": HEIGHT,
	}
	args.update(overrides)
	return CameraMap(**args)


def test_projection_is_exact_for_exact_clicks():
	camera = make()
	for ground in ([4.2, 6.1], [7.5, 11.3], [1.0, 1.0]):
		assert camera.project(*to_pixel(ground)) == pytest.approx(ground, abs=0.01)
	assert max(camera.point_errors_m) < 0.01


def test_ground_point_is_bottom_centre_or_centre():
	assert make().ground_point_of([100, 10, 200, 90]) == (150, 90)
	assert make(ground_point="center").ground_point_of([100, 10, 200, 90]) == (150, 50)


def test_fewer_than_six_points_are_rejected():
	with pytest.raises(ValueError, match="6"):
		make(GRID[:5])


def test_a_wrong_click_is_named():
	pixels = [to_pixel(p) for p in GRID]
	pixels[3] = [pixels[3][0] + 40, pixels[3][1] - 25]
	with pytest.raises(ValueError, match="point 4"):
		make(image_points=pixels)


def test_every_point_gets_an_error_so_the_user_can_see_the_worst():
	pixels = [to_pixel(p) for p in GRID]
	pixels[6][0] += 3  # a slightly sloppy click
	camera = make(image_points=pixels)
	assert camera.point_errors_m.index(max(camera.point_errors_m)) == 6
	assert 0.01 < max(camera.point_errors_m) < 0.5


def test_bad_calibrations_are_rejected():
	pixels = [to_pixel(p) for p in GRID]
	bad = {
		"mismatched counts": {"map_points": [list(map(float, p)) for p in GRID[:-1]]},
		"duplicate pixel": {"image_points": [pixels[0]] * 2 + pixels[2:]},
		"duplicate ground point": {"map_points": [[2.0, 2.0]] * 2 + [list(map(float, p)) for p in GRID[2:]]},
		"collinear": {"image_points": [[i * 10, i * 10] for i in range(9)], "map_points": [[i, i] for i in range(9)]},
		"not a number": {"image_points": [[float("nan"), 0]] + pixels[1:]},
		"absurd distance": {"map_points": [[i * 1e5, (i % 3) * 1e5] for i in range(9)]},
		"unknown ground point": {"ground_point": "top"},
		"order mixed up": {"map_points": [list(map(float, p)) for p in GRID[1:] + GRID[:1]]},
		"distortion out of range": {"distortion": 5},
	}
	for name, overrides in bad.items():
		with pytest.raises(ValueError):
			make(**overrides)
			pytest.fail(name)


def test_lens_bend_is_found_and_corrected():
	rng = random.Random(1)
	probes = [[rng.uniform(1, 9), rng.uniform(1, 14)] for _ in range(30)]
	bent = make(k1=-0.12)  # distortion fitted from the points
	flat = make(k1=-0.12, distortion=0.0)  # the same clicks, bend ignored
	worst = lambda camera: max(math.dist(camera.project(*to_pixel(p, -0.12)), p) for p in probes)
	assert bent.distortion == pytest.approx(-0.12, abs=0.02)
	assert worst(bent) < 0.05
	assert worst(flat) > 3 * worst(bent)


def test_distortion_is_only_fitted_with_enough_points_and_a_known_picture_size():
	assert make(GRID[:7], k1=-0.12).distortion == 0.0
	assert make(k1=-0.12, image_width=0, image_height=0).distortion == 0.0
	assert make().distortion == pytest.approx(0.0, abs=0.01)


def test_points_beyond_the_horizon_are_not_projected():
	camera = make()
	m = camera.matrix
	horizon_y = -(m[2, 0] * 320 + m[2, 2]) / m[2, 1]  # where the third row of the mapping is zero
	assert camera.project(320, 210) is not None
	assert camera.project(320, horizon_y - 5) is None


def test_each_pixel_covers_more_ground_far_away():
	camera = make()
	near, far = camera.metres_per_pixel(320, 305), camera.metres_per_pixel(320, 125)
	assert 0 < near < far


def test_project_many_agrees_with_project():
	camera = make()
	pixels = np.array([to_pixel(p) for p in GRID[:4]])
	mapped, valid = camera.project_many(pixels)
	assert valid.all()
	for pixel, point in zip(pixels, mapped):
		assert tuple(point) == pytest.approx(camera.project(*pixel))


def test_sloppy_clicks_do_not_invent_a_lens_bend():
	rng = random.Random(7)
	noisy = [[x + rng.gauss(0, 1.0), y + rng.gauss(0, 1.0)] for x, y in (to_pixel(p) for p in GRID)]
	camera = make(image_points=noisy)  # a straight lens, clicks off by about a pixel
	assert abs(camera.distortion) < 0.05
	assert camera.error_m < 0.2
