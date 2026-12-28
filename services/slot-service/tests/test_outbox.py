import sys
import threading
from pathlib import Path


SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.append(str(SRC_DIR))

from outbox import Outbox


def test_events_go_out_in_order_and_only_once():
	outbox, sent = Outbox(), []
	outbox.add([{"n": 1}, {"n": 2}])
	outbox.add([{"n": 3}])
	outbox.flush(sent.append)
	outbox.flush(sent.append)
	assert sent == [{"n": 1}, {"n": 2}, {"n": 3}]


def test_a_failure_keeps_that_event_and_everything_after_it():
	outbox, sent, calls = Outbox(), [], []

	def flaky(event):
		calls.append(event["n"])
		if event["n"] == 2 and calls.count(2) == 1:
			raise RuntimeError("broker down")
		sent.append(event)

	outbox.add([{"n": 1}, {"n": 2}, {"n": 3}])
	outbox.flush(flaky)
	assert sent == [{"n": 1}] and outbox.pending() == 2
	outbox.flush(flaky)
	assert sent == [{"n": 1}, {"n": 2}, {"n": 3}]


def test_a_second_thread_does_not_wait_for_a_flush_already_running():
	outbox, started, release, sent = Outbox(), threading.Event(), threading.Event(), []

	def slow(event):
		started.set()
		release.wait(5)
		sent.append(event)

	outbox.add([{"n": 1}])
	worker = threading.Thread(target=outbox.flush, args=(slow,))
	worker.start()
	assert started.wait(2)
	outbox.add([{"n": 2}])
	outbox.flush(sent.append)  # returns at once instead of publishing out of order
	assert sent == []
	release.set()
	worker.join(5)
	outbox.flush(sent.append)
	assert sent == [{"n": 1}, {"n": 2}]


def test_a_broker_that_stays_down_cannot_fill_memory():
	outbox = Outbox(limit=3)
	outbox.add([{"n": i} for i in range(10)])
	sent = []
	outbox.flush(sent.append)
	assert [e["n"] for e in sent] == [7, 8, 9]  # the oldest were dropped
