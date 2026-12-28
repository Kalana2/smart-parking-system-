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


def test_pending_events_survive_a_restart(tmp_path):
	path = str(tmp_path / "outbox.json")
	first = Outbox(path=path)
	first.add([{"n": 1}, {"n": 2}])
	first.flush(lambda event: None if event["n"] == 1 else (_ for _ in ()).throw(RuntimeError("down")))
	again, sent = Outbox(path=path), []
	again.flush(sent.append)
	assert sent == [{"n": 2}]
	assert Outbox(path=path).pending() == 0


def test_a_damaged_outbox_file_starts_empty_instead_of_stopping_the_service(tmp_path):
	(tmp_path / "outbox.json").write_text("{oops", encoding="utf-8")
	assert Outbox(path=str(tmp_path / "outbox.json")).pending() == 0
	assert Outbox(path=str(tmp_path / "missing" / "dir" / "outbox.json")).pending() == 0


def test_an_event_that_can_never_be_valid_is_dropped_not_retried_forever():
	outbox, sent = Outbox(), []

	def picky(event):
		if event["n"] == 2:
			raise ValueError("Event schema validation failed")
		sent.append(event)

	outbox.add([{"n": 1}, {"n": 2}, {"n": 3}])
	outbox.flush(picky)
	assert sent == [{"n": 1}, {"n": 3}] and outbox.pending() == 0


def test_overflow_while_publishing_loses_only_what_the_limit_requires():
	outbox, sent = Outbox(limit=3), []

	def publish(event):
		if event["n"] == 0:
			outbox.add([{"n": 3}, {"n": 4}])  # arrives while event 0 is going out
		sent.append(event["n"])

	outbox.add([{"n": 0}, {"n": 1}, {"n": 2}])
	outbox.flush(publish)
	assert sent == [0, 2, 3, 4]
