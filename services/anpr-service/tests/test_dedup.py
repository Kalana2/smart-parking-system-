import time

from dedup import OcrDedup


def test_first_result_always_processed():
	dedup = OcrDedup(interval_sec=3.0)
	assert dedup.should_process(1, "ABC123") is True


def test_duplicate_within_interval_suppressed():
	dedup = OcrDedup(interval_sec=3.0)
	assert dedup.should_process(1, "ABC123") is True
	assert dedup.should_process(1, "ABC123") is False


def test_new_text_processed_immediately():
	dedup = OcrDedup(interval_sec=3.0)
	assert dedup.should_process(1, "ABC123") is True
	assert dedup.should_process(1, "XYZ789") is True


def test_duplicate_after_interval_processed():
	dedup = OcrDedup(interval_sec=0.05)
	assert dedup.should_process(1, "ABC123") is True
	time.sleep(0.1)
	assert dedup.should_process(1, "ABC123") is True


def test_tracks_are_independent():
	dedup = OcrDedup(interval_sec=3.0)
	assert dedup.should_process(1, "ABC123") is True
	assert dedup.should_process(2, "ABC123") is True


def test_reset_clears_state():
	dedup = OcrDedup(interval_sec=3.0)
	assert dedup.should_process(1, "ABC123") is True
	assert dedup.should_process(1, "ABC123") is False
	dedup.reset()
	assert dedup.should_process(1, "ABC123") is True
