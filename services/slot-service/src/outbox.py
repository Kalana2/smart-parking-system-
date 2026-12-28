import threading

MAX_PENDING = 10000


class Outbox:
	"""Slot events waiting to be published, in order. Any thread may add; whichever thread flushes publishes."""

	def __init__(self, limit=MAX_PENDING):
		self._limit = limit
		self._events = []
		self._lock = threading.Lock()
		self._flushing = threading.Lock()

	def add(self, events):
		with self._lock:
			self._events.extend(events)
			if len(self._events) > self._limit:
				print(f"[outbox] broker unreachable for too long: dropping {len(self._events) - self._limit} oldest events")
				del self._events[: len(self._events) - self._limit]

	def pending(self):
		with self._lock:
			return len(self._events)

	def flush(self, publish):
		"""Publish in order until one fails (that one and the rest stay queued). Does nothing if another thread is flushing."""
		if not self._flushing.acquire(blocking=False):
			return
		try:
			while True:
				with self._lock:
					event = self._events[0] if self._events else None
				if event is None:
					return
				try:
					publish(event)
				except Exception as exc:
					print(f"[outbox] publish failed, will retry: {exc}")
					return
				with self._lock:
					self._events.pop(0)
		finally:
			self._flushing.release()
