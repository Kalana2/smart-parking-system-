import time


class OcrDedup:
	"""Suppress repeated OCR results for the same track within an interval."""

	def __init__(self, interval_sec):
		self.interval_sec = interval_sec
		self._last = {}  # track_id -> (timestamp, text)

	def should_process(self, track_id, text):
		now = time.time()
		last = self._last.get(track_id)
		if last is None:
			self._last[track_id] = (now, text)
			return True
		last_ts, last_text = last
		if text != last_text or now - last_ts >= self.interval_sec:
			self._last[track_id] = (now, text)
			return True
		return False

	def reset(self):
		self._last.clear()
