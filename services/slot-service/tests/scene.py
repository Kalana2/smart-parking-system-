"""A synthetic camera with known geometry, shared by the mapping and background tests."""

import math
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.append(str(Path(__file__).resolve().parent.parent / "src"))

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
