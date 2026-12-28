from collections import deque

MAX_POINTS = 512  # a hard cap; the real limit is `horizon_sec`, which suits any frame rate


class TrackHistory:
	"""Recent positions of each camera's vehicles. Everything is in that camera's picture pixels and event time."""

	def __init__(self, stale_sec=5.0, horizon_sec=3.0, max_jump_px_s=3000.0):
		self._stale_sec = stale_sec
		self._horizon_sec = horizon_sec  # older points are never needed
		self._max_jump = max_jump_px_s  # faster than any vehicle: the id now belongs to another one
		self._tracks = {}  # (camera_id, track_id) -> deque of (t, x, y)

	def add(self, camera_id, track_id, t, x, y):
		points = self._tracks.get((camera_id, track_id))
		if points is None:
			points = self._tracks[(camera_id, track_id)] = deque(maxlen=MAX_POINTS)
		elif t - points[-1][0] > self._stale_sec or self._jumped(points[-1], t, x, y):
			points.clear()  # the same id long afterwards, or far away at once, is a different vehicle: no speed across that
		points.append((t, x, y))
		while points[0][0] < t - self._horizon_sec:
			points.popleft()

	def _jumped(self, last, t, x, y):
		return t > last[0] and ((x - last[1]) ** 2 + (y - last[2]) ** 2) ** 0.5 / (t - last[0]) > self._max_jump

	def forget_camera(self, camera_id):
		for key in [k for k in self._tracks if k[0] == camera_id]:
			del self._tracks[key]

	def forget_unseen(self, camera_id, t):
		for key in [k for k, points in self._tracks.items() if k[0] == camera_id and t - points[-1][0] > self._stale_sec]:
			del self._tracks[key]

	def at(self, camera_id, track_id, t):
		"""The latest recorded point at or before `t`, or None."""
		for point in reversed(self._tracks.get((camera_id, track_id), ())):
			if point[0] <= t:
				return point
		return None

	def length(self, camera_id, track_id):
		return len(self._tracks.get((camera_id, track_id), ()))

	def __len__(self):
		return len(self._tracks)
