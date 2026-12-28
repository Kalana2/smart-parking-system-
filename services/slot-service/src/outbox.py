import json
import os
import tempfile
import threading

MAX_PENDING = 10000


class Outbox:
	"""Slot events waiting to be published, in order. Any thread may add; whichever thread flushes publishes.

	With a `path`, the queue is kept on disk, so a restart does not lose what the broker has not yet received.
	"""

	def __init__(self, limit=MAX_PENDING, path=None):
		self._limit = limit
		self._path = path
		self._lock = threading.Lock()
		self._flushing = threading.Lock()
		self._events = self._load()

	def _load(self):
		if not self._path:
			return []
		try:
			with open(self._path, "r", encoding="utf-8") as handle:
				events = json.load(handle)
			return events if isinstance(events, list) else []
		except FileNotFoundError:
			return []
		except (ValueError, OSError) as exc:
			print(f"[outbox] ignoring unreadable {self._path}: {exc}")
			return []

	def _save(self):
		"""Best effort, called with the lock held: a failed write only means a restart may lose what is queued."""
		if not self._path:
			return
		try:
			directory = os.path.dirname(os.path.abspath(self._path))
			with tempfile.NamedTemporaryFile("w", dir=directory, delete=False, encoding="utf-8", suffix=".tmp") as handle:
				json.dump(self._events, handle)
			os.replace(handle.name, self._path)
		except OSError as exc:
			print(f"[outbox] could not save {self._path}: {exc}")

	def add(self, events):
		with self._lock:
			self._events.extend(events)
			if len(self._events) > self._limit:
				print(f"[outbox] broker unreachable for too long: dropping {len(self._events) - self._limit} oldest events")
				del self._events[: len(self._events) - self._limit]
			self._save()

	def pending(self):
		with self._lock:
			return len(self._events)

	def _done(self, event):
		with self._lock:
			if self._events and self._events[0] is event:  # not if overflow already dropped it
				self._events.pop(0)
				self._save()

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
				except ValueError as exc:
					print(f"[outbox] dropping an event that can never be valid: {exc}")  # retrying would block everything behind it
				except Exception as exc:
					print(f"[outbox] publish failed, will retry: {exc}")
					return
				self._done(event)
		finally:
			self._flushing.release()
