import threading
from collections import OrderedDict


class FrameStore:
	"""The last few processed frames as clean JPEGs, so a consumer can fetch the exact one an event describes."""

	def __init__(self, max_frames=100):
		self._max_frames = max_frames
		self._frames = OrderedDict()  # frame_id -> jpeg bytes
		self._lock = threading.Lock()

	def add(self, frame_id, jpeg):
		with self._lock:
			self._frames[frame_id] = jpeg
			while len(self._frames) > self._max_frames:
				self._frames.popitem(last=False)

	def get(self, frame_id=None):
		"""The given frame, or the newest one when no id is given."""
		with self._lock:
			if frame_id is None:
				frame_id = next(reversed(self._frames), None)
			return self._frames.get(frame_id)
