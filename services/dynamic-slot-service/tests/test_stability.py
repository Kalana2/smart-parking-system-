from datetime import datetime, timedelta, timezone

from stability import GapTracker

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
GAP = [100, 100, 200, 250]


def at(seconds):
	return T0 + timedelta(seconds=seconds)


def make():
	return GapTracker(stable_sec=5, missing_sec=2, tolerance_px=30)


def run(tracker, frames):
	"""Feed a frame every second, holding each entry's gaps until the next one."""
	changes, previous = [], None
	for second, gaps in frames:
		if previous:
			for between in range(int(previous[0]) + 1, int(second)):
				changes += tracker.update(previous[1], at(between))
		changes += tracker.update(gaps, at(second))
		previous = (second, gaps)
	return changes


def test_free_is_published_once_after_the_gap_is_stable():
	tracker = make()
	assert run(tracker, [(0, [GAP]), (4, [GAP])]) == []
	[change] = run(tracker, [(4, [GAP]), (5, [GAP])])[-1:]
	assert (change["status"], change["vehicle_fit"], change["location"]) == ("free", "car", GAP)
	assert change["stable_since"] == T0
	assert tracker.update([GAP], at(6)) == []


def test_jitter_within_tolerance_keeps_the_same_gap():
	changes = run(make(), [(0, [GAP]), (3, [[118, 92, 185, 260]]), (5, [[84, 104, 214, 244]])])
	assert [c["status"] for c in changes] == ["free"]


def test_published_gap_that_disappears_is_taken_once():
	tracker = make()
	[free] = run(tracker, [(0, [GAP]), (5, [GAP])])
	assert tracker.update([], at(6)) == []  # inside the grace period
	[taken] = tracker.update([], at(8))
	assert (taken["status"], taken["slot_id"]) == ("taken", free["slot_id"])
	assert tracker.update([], at(20)) == []


def test_one_missed_frame_does_not_restart_the_timer():
	changes = run(make(), [(0, [GAP]), (3, [GAP]), (4, []), (4.5, [GAP]), (5, [GAP])])
	assert [c["status"] for c in changes] == ["free"]


def test_short_lived_and_too_small_gaps_are_never_reported():
	assert run(make(), [(0, [GAP]), (3, []), (9, [])]) == []
	small = [0, 0, 20, 20]
	assert run(make(), [(0, [small]), (10, [small])]) == []


def test_a_gap_unseen_too_long_starts_again():
	tracker = make()
	tracker.update([GAP], at(0))
	assert tracker.update([GAP], at(100)) == []


def test_width_wobbling_under_the_smallest_fit_is_not_taken():
	narrow, wide = [0, 0, 58, 100], [0, 0, 62, 100]
	changes = run(make(), [(0, [wide]), (6, [narrow]), (12, [wide])])
	assert [c["status"] for c in changes] == ["free"]


def test_fit_and_location_are_the_current_ones():
	[change] = run(make(), [(0, [[0, 0, 160, 250]]), (1, [[0, 0, 131, 250]]), (6, [[0, 0, 131, 250]])])
	assert (change["vehicle_fit"], change["location"]) == ("motorcycle", [0, 0, 131, 250])
