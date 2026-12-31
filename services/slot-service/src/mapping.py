"""Camera pixel -> parking-lot map. The map is in metres with y growing downwards, like the map canvas."""

import math

import cv2
import numpy as np

MAX_ABS_M = 1000.0  # no real lot is larger; also guards against typos
MIN_POINTS = 6  # with 4, the fit is exact and a wrong click cannot be noticed
MAX_ERROR_M = 0.5  # a point this far off, predicted from all the others, is a wrong click
MAX_DISTORTION = 0.5
MAX_PICTURE_PX = 10000
FIT_DISTORTION_MIN_POINTS = 8  # 9 unknowns (8 for the view, 1 for the lens) need spare points
NOTICEABLE_BEND_M = 0.005  # below this residual there is nothing for a lens term to explain
LENS_MUST_HELP = 0.6  # use the lens term only if it cuts the residual to this fraction or less
GROUND_POINTS = ("bottom", "center")


def _points(raw, name):
	try:
		array = np.array(raw, dtype=np.float64)
	except (TypeError, ValueError, OverflowError) as exc:
		raise ValueError(f"{name} must be a list of [x, y] pairs") from exc
	if array.ndim != 2 or array.shape[1] != 2 or len(array) > 50:
		raise ValueError(f"{name} must be at most 50 [x, y] pairs")
	if not np.isfinite(array).all():
		raise ValueError(f"{name} contains a value that is not a number")
	return array


def _picture_size(value, name):
	try:
		size = int(value or 0)
	except (TypeError, ValueError, OverflowError) as exc:
		raise ValueError(f"{name} must be a whole number of pixels") from exc
	if not 0 <= size <= MAX_PICTURE_PX:
		raise ValueError(f"{name} must be between 1 and {MAX_PICTURE_PX} pixels")
	return size


def _has_duplicates(points, resolution):
	return len({tuple(np.round(p / resolution)) for p in points}) != len(points)


def _undistort(points, k1, centre, half_diagonal):
	"""One-term radial lens model: positive k1 straightens barrel distortion (lines bowing outwards)."""
	q = (points - centre) / half_diagonal
	return centre + half_diagonal * q * (1 + k1 * (q * q).sum(axis=-1, keepdims=True))


def _fit(image, ground):
	matrix, _ = cv2.findHomography(image, ground, method=0)
	if matrix is None or not np.isfinite(matrix).all() or np.linalg.cond(matrix) > 1e8:
		return None
	return matrix


def _apply(matrix, points):
	with np.errstate(all="ignore"):
		h = np.hstack([points, np.ones((len(points), 1))]) @ matrix.T
		return h[:, :2] / h[:, 2:3], h[:, 2]


def _residuals(image, ground):
	matrix = _fit(image, ground)
	if matrix is None:
		return None
	mapped, _ = _apply(matrix, image)
	return np.linalg.norm(mapped - ground, axis=1)


def _fit_distortion(image, ground, centre, half_diagonal):
	def cost(k1):
		residuals = _residuals(_undistort(image, k1, centre, half_diagonal), ground)
		return math.inf if residuals is None else float(math.sqrt((residuals**2).mean()))

	grid = np.linspace(-0.4, 0.4, 81)
	costs = [cost(k) for k in grid]
	best = int(np.argmin(costs))
	low, high = grid[max(best - 1, 0)], grid[min(best + 1, len(grid) - 1)]
	for _ in range(30):  # ternary search between the neighbours of the best grid value
		a, b = low + (high - low) / 3, high - (high - low) / 3
		low, high = (low, b) if cost(a) < cost(b) else (a, high)
	k1 = (low + high) / 2
	if cost(0.0) < NOTICEABLE_BEND_M or cost(k1) > LENS_MUST_HELP * cost(0.0):
		return 0.0  # a lens term that does not clearly help would only fit the clicks' noise
	return float(k1)


class CameraMap:
	def __init__(
		self,
		camera_id,
		image_points,
		map_points,
		ground_point="bottom",
		image_width=0,
		image_height=0,
		distortion=None,
	):
		if ground_point not in GROUND_POINTS:
			raise ValueError(f"ground_point must be one of {GROUND_POINTS}")
		image = _points(image_points, "image_points")
		ground = _points(map_points, "map_points")
		if len(image) < MIN_POINTS or len(image) != len(ground):
			raise ValueError(f"need at least {MIN_POINTS} image points and the same number of map points")
		if np.abs(ground).max() > MAX_ABS_M:
			raise ValueError(f"map points must be within {MAX_ABS_M} m of the zero point")
		if _has_duplicates(image, 1.0) or _has_duplicates(ground, 0.01):
			raise ValueError("points must all be different")
		for name, points in (("image", image), ("map", ground)):
			if cv2.contourArea(cv2.convexHull(points.astype(np.float32))) < 1e-3 * max(1.0, np.ptp(points, axis=0).max()) ** 2:
				raise ValueError(f"{name} points are in a line; spread them over the area")

		self.camera_id = camera_id
		self.image_points = image.tolist()
		self.map_points = ground.tolist()
		self.ground_point = ground_point
		self.image_width, self.image_height = _picture_size(image_width, "image_width"), _picture_size(image_height, "image_height")
		if bool(self.image_width) != bool(self.image_height):
			raise ValueError("give both image_width and image_height, or neither")
		known_size = self.image_width > 0 and self.image_height > 0
		self._centre = np.array([self.image_width / 2, self.image_height / 2]) if known_size else np.zeros(2)
		self._half_diagonal = math.hypot(self.image_width, self.image_height) / 2 if known_size else 1.0

		if distortion is not None:
			try:
				distortion = float(distortion)
			except (TypeError, ValueError, OverflowError) as exc:
				raise ValueError("distortion must be a number") from exc
			if not math.isfinite(distortion) or abs(distortion) > MAX_DISTORTION or (distortion and not known_size):
				raise ValueError(f"distortion must be within +-{MAX_DISTORTION} and needs the picture size")
			self.distortion = distortion
		elif known_size and len(image) >= FIT_DISTORTION_MIN_POINTS:
			self.distortion = _fit_distortion(image, ground, self._centre, self._half_diagonal)
		else:
			self.distortion = 0.0

		flat = _undistort(image, self.distortion, self._centre, self._half_diagonal)
		self.matrix = _fit(flat, ground)
		if self.matrix is None:
			raise ValueError("these points do not define a usable view; check they are in the same order")
		w = _apply(self.matrix, flat)[1]
		if not (w > 0).all() and not (w < 0).all():
			raise ValueError("the points are inconsistent: some are on the wrong side of the horizon")
		self.w_sign = 1.0 if w[0] > 0 else -1.0

		# How well is each point predicted by all the others? A wrong click shows up here.
		errors, leftover = [], []
		for i in range(len(image)):
			others = np.arange(len(image)) != i
			matrix = _fit(flat[others], ground[others])
			if matrix is None:
				errors.append(math.inf)
				leftover.append(math.inf)
				continue
			mapped, _ = _apply(matrix, flat)
			errors.append(float(np.linalg.norm(mapped[i] - ground[i])))
			leftover.append(float(np.sqrt((np.linalg.norm(mapped - ground, axis=1)[others] ** 2).mean())))
		self.point_errors_m = errors
		self.error_m = max(errors)
		if not self.error_m <= MAX_ERROR_M:
			culprit = int(np.argmin(leftover))  # the point whose removal leaves the others agreeing best
			raise ValueError(
				f"the points disagree by up to {self.error_m:.2f} m (limit {MAX_ERROR_M} m); "
				f"point {culprit + 1} is the most likely wrong click, or the points are in a different order"
			)

	def project_many(self, pixels):
		"""Map positions (metres) for an (N, 2) array of pixels, and a mask of those that are on the ground."""
		points = _undistort(np.asarray(pixels, dtype=np.float64).reshape(-1, 2), self.distortion, self._centre, self._half_diagonal)
		mapped, w = _apply(self.matrix, points)
		valid = (w * self.w_sign > 1e-9) & np.isfinite(mapped).all(axis=1) & (np.abs(mapped) <= MAX_ABS_M).all(axis=1)
		return mapped, valid

	def project(self, x, y):
		"""Map position in metres, or None for a pixel that is not on the ground (beyond the horizon)."""
		mapped, valid = self.project_many([[x, y]])
		return (float(mapped[0, 0]), float(mapped[0, 1])) if valid[0] else None

	def source_pixels(self, ground):
		"""For (N, 2) ground points in metres: the picture pixels that show them, and a mask of those in front of the camera."""
		undistorted, _ = _apply(np.linalg.inv(self.matrix), np.asarray(ground, dtype=np.float64).reshape(-1, 2))
		finite = np.isfinite(undistorted).all(axis=1)
		target = np.where(finite[:, None], undistorted, 0.0)
		in_front = finite & (_apply(self.matrix, target)[1] * self.w_sign > 1e-3)
		pixels = target.copy()
		for _ in range(40 if self.distortion else 0):  # invert the lens model: find d with undistort(d) == target
			q = (pixels - self._centre) / self._half_diagonal
			moved = self._centre + (target - self._centre) / (1 + self.distortion * (q * q).sum(axis=1, keepdims=True))
			settled = np.abs(moved - pixels).max() < 1e-3
			pixels = moved
			if settled:
				break
		return pixels, in_front

	def metres_per_pixel_many(self, pixels):
		"""For (N, 2) pixels: how much ground one pixel step covers there (inf off the ground). Bigger means less trustworthy."""
		pixels = np.asarray(pixels, dtype=np.float64).reshape(-1, 2)
		base, ok = self.project_many(pixels)
		right, ok_x = self.project_many(pixels + [1.0, 0.0])
		down, ok_y = self.project_many(pixels + [0.0, 1.0])
		a, b = right - base, down - base  # the columns of the 2x2 Jacobian
		total = (a * a).sum(axis=1) + (b * b).sum(axis=1)
		det = a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]
		with np.errstate(all="ignore"):
			largest = np.sqrt((total + np.sqrt(np.maximum(total**2 - 4 * det**2, 0))) / 2)  # largest singular value
		return np.where(ok & ok_x & ok_y, largest, np.inf)

	def metres_per_pixel(self, x, y):
		return float(self.metres_per_pixel_many([[x, y]])[0])

	def ground_point_of(self, bbox):
		x1, y1, x2, y2 = bbox
		return ((x1 + x2) / 2, y2 if self.ground_point == "bottom" else (y1 + y2) / 2)

	def to_dict(self):
		return {
			"camera_id": self.camera_id,
			"image_points": self.image_points,
			"map_points": self.map_points,
			"ground_point": self.ground_point,
			"image_width": self.image_width,
			"image_height": self.image_height,
			"distortion": self.distortion,  # exact: a rounded value could fail the point check when the map is reloaded
			"error_m": round(self.error_m, 3),
			"point_errors_m": [round(e, 3) for e in self.point_errors_m],
		}
