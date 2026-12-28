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


TINT = np.array([60, 60, 255], np.float32)  # BGR red
TINT_WEIGHT = 0.4
COARSE = 8  # how coarse the picture is changes slowly, so it is judged on every 8th canvas pixel


def _canvas_ground(bounds, px_per_m, step=1):
	"""Ground positions (metres) of the canvas pixels, every `step`th one: (points, grid shape, canvas size)."""
	x0, y0, x1, y1 = bounds
	width, height = math.ceil((x1 - x0) * px_per_m), math.ceil((y1 - y0) * px_per_m)
	cols, rows = np.meshgrid(np.arange(0, width, step), np.arange(0, height, step))
	ground = np.stack([x0 + (cols + 0.5) / px_per_m, y0 + (rows + 0.5) / px_per_m], axis=-1)
	return ground.reshape(-1, 2), cols.shape, (width, height)


def _too_coarse(camera, bounds, px_per_m, limit, canvas_shape):
	ground, shape, _ = _canvas_ground(bounds, px_per_m, COARSE)
	pixels, in_front = camera.source_pixels(ground)
	coarse = (camera.metres_per_pixel_many(pixels) > limit).reshape(shape)
	return np.kron(coarse, np.ones((COARSE, COARSE), bool))[: canvas_shape[0], : canvas_shape[1]]


def render_background(layers, bounds, px_per_m, max_m_per_px=None):
	"""`layers` is a list of (CameraMap, BGR picture at the calibration size). Returns (BGR image, px_per_m).

	Ground that a camera sees too coarsely (one pixel covering more than `max_m_per_px` metres) is tinted red.
	"""
	ground, shape, (width, height) = _canvas_ground(bounds, px_per_m)
	canvas = np.full((height, width, 3), BLANK, np.uint8)
	for camera, picture in layers:
		pixels, in_front = camera.source_pixels(ground)
		columns, rows = pixels[:, 0], pixels[:, 1]
		mask = (
			in_front & (columns >= 0) & (columns <= picture.shape[1] - 1) & (rows >= 0) & (rows <= picture.shape[0] - 1)
		).reshape(shape)
		warped = cv2.remap(picture, columns.reshape(shape).astype(np.float32), rows.reshape(shape).astype(np.float32), cv2.INTER_LINEAR)
		canvas[mask] = warped[mask]
		if max_m_per_px is not None:
			tinted = mask & _too_coarse(camera, bounds, px_per_m, max_m_per_px, shape)
			canvas[tinted] = ((1 - TINT_WEIGHT) * canvas[tinted] + TINT_WEIGHT * TINT).astype(np.uint8)
	return canvas, px_per_m
