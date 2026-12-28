"""Camera pixel -> parking-lot map. The map is in metres with y growing downwards, like the map canvas."""

import math

import cv2
import numpy as np

MAX_ABS_M = 1000.0  # no real lot is larger; also guards against typos
MAX_ERROR_M = 1.0  # clicks are imprecise, but beyond this the points disagree with each other
GROUND_POINTS = ("bottom", "center")


def _points(raw, name):
	try:
		array = np.array(raw, dtype=np.float64)
	except (TypeError, ValueError) as exc:
		raise ValueError(f"{name} must be a list of [x, y] pairs") from exc
	if array.ndim != 2 or array.shape[1] != 2 or len(array) > 50:
		raise ValueError(f"{name} must be at most 50 [x, y] pairs")
	if not np.isfinite(array).all():
		raise ValueError(f"{name} contains a value that is not a number")
	return array


def _has_duplicates(points, resolution):
	return len({tuple(np.round(p / resolution)) for p in points}) != len(points)


class CameraMap:
	def __init__(self, camera_id, image_points, map_points, ground_point="bottom"):
		if ground_point not in GROUND_POINTS:
			raise ValueError(f"ground_point must be one of {GROUND_POINTS}")
		image = _points(image_points, "image_points")
		ground = _points(map_points, "map_points")
		if len(image) < 4 or len(image) != len(ground):
			raise ValueError("need at least 4 image points and the same number of map points")
		if np.abs(ground).max() > MAX_ABS_M:
			raise ValueError(f"map points must be within {MAX_ABS_M} m of the zero point")
		if _has_duplicates(image, 1.0) or _has_duplicates(ground, 0.01):
			raise ValueError("points must all be different")
		for name, points in (("image", image), ("map", ground)):
			if cv2.contourArea(cv2.convexHull(points.astype(np.float32))) < 1e-3 * max(1.0, np.ptp(points, axis=0).max()) ** 2:
				raise ValueError(f"{name} points are in a line; spread them over the area")

		matrix, _ = cv2.findHomography(image, ground, method=0)
		if matrix is None or not np.isfinite(matrix).all() or np.linalg.cond(matrix) > 1e8:
			raise ValueError("these points do not define a usable view; check they are in the same order")
		self.camera_id = camera_id
		self.image_points = image.tolist()
		self.map_points = ground.tolist()
		self.ground_point = ground_point
		self.matrix = matrix

		w = image @ matrix[2, :2] + matrix[2, 2]
		if not (w > 0).all() and not (w < 0).all():
			raise ValueError("the points are inconsistent: some are on the wrong side of the horizon")
		self._w_sign = 1.0 if w[0] > 0 else -1.0

		projected = [self.project(*p) for p in image]
		self.error_m = max(math.dist(p, g) for p, g in zip(projected, ground))
		if self.error_m > MAX_ERROR_M:
			raise ValueError(f"points disagree by up to {self.error_m:.1f} m; check them (limit {MAX_ERROR_M} m)")

	def project(self, x, y):
		"""Map position in metres, or None for a pixel that is not on the ground (beyond the horizon)."""
		u, v, w = self.matrix @ np.array([x, y, 1.0])
		if w * self._w_sign <= 1e-9:
			return None
		point = (float(u / w), float(v / w))
		if abs(point[0]) > MAX_ABS_M or abs(point[1]) > MAX_ABS_M:
			return None
		return point

	def ground_point_of(self, bbox):
		x1, y1, x2, y2 = bbox
		return ((x1 + x2) / 2, y2 if self.ground_point == "bottom" else (y1 + y2) / 2)

	def to_dict(self):
		return {
			"camera_id": self.camera_id,
			"image_points": self.image_points,
			"map_points": self.map_points,
			"ground_point": self.ground_point,
			"error_m": round(self.error_m, 3),
		}
