from collections import deque

MAX_POINTS = 64


class TrackHistory:
	"""Recent positions of each camera's vehicles. Everything is in that camera's picture pixels and event time."""

	def __init__(self, stale_sec=5.0):
		self._stale_sec = stale_sec
		self._tracks = {}  # (camera_id, track_id) -> deque of (t, x, y)

	def add(self, camera_id, track_id, t, x, y):
		points = self._tracks.get((camera_id, track_id))
		if points is None:
			points = self._tracks[(camera_id, track_id)] = deque(maxlen=MAX_POINTS)
		elif t - points[-1][0] > self._stale_sec:
			points.clear()  # the same id long afterwards is a different vehicle: do not measure a speed across the gap
		points.append((t, x, y))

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
