"""Draw each camera's picture flattened onto the lot map."""

import math

import cv2
import numpy as np

BLANK = (30, 30, 30)
MARGIN_M = 2.0
DEFAULT_BOUNDS = [0, 0, 20, 15]
MAX_SIDE_M = 300.0
MAX_SIDE_PX = 2000
MAX_PX_PER_M = 20


def map_bounds(lot):
	"""[x0, y0, x1, y1] in metres around every camera point and slot corner."""
	points = [p for c in lot["cameras"] for p in c["map_points"]] + [p for s in lot["slots"] for p in s["polygon"]]
	if not points:
		return list(DEFAULT_BOUNDS)
	xs, ys = [p[0] for p in points], [p[1] for p in points]
	bounds = [min(xs) - MARGIN_M, min(ys) - MARGIN_M, max(xs) + MARGIN_M, max(ys) + MARGIN_M]
	if bounds[2] - bounds[0] > MAX_SIDE_M or bounds[3] - bounds[1] > MAX_SIDE_M:
		raise ValueError(f"the map is larger than {MAX_SIDE_M} m; check the points")
	return bounds


def pixels_per_metre(bounds):
	return max(1.0, min(MAX_PX_PER_M, MAX_SIDE_PX / max(bounds[2] - bounds[0], bounds[3] - bounds[1])))


def render_background(layers, bounds, px_per_m):
	"""`layers` is a list of (CameraMap, BGR picture). Returns (BGR image, px_per_m)."""
	x0, y0, x1, y1 = bounds
	width, height = math.ceil((x1 - x0) * px_per_m), math.ceil((y1 - y0) * px_per_m)
	canvas = np.full((height, width, 3), BLANK, np.uint8)
	to_pixels = np.array([[px_per_m, 0, -x0 * px_per_m], [0, px_per_m, -y0 * px_per_m], [0, 0, 1]])
	for camera, picture in layers:
		matrix = to_pixels @ camera.matrix
		rows, cols = np.mgrid[0 : picture.shape[0], 0 : picture.shape[1]]
		# Pixels above the horizon would fold back onto the map, so only the ground side is drawn.
		w = camera.matrix[2, 0] * cols + camera.matrix[2, 1] * rows + camera.matrix[2, 2]
		valid = ((w * camera.w_sign) > 1e-3).astype(np.uint8) * 255
		warped = cv2.warpPerspective(picture, matrix, (width, height))
		mask = cv2.warpPerspective(valid, matrix, (width, height), flags=cv2.INTER_NEAREST)
		canvas[mask > 127] = warped[mask > 127]
	return canvas, px_per_m
