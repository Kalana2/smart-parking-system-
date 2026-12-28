import sys
from pathlib import Path

from shapely import Polygon


SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.append(str(SRC_DIR))

from slot_learner import SlotLearner

DAY = 86400


def make(tmp_path):
	return SlotLearner(str(tmp_path / "learner.json"), park_min_sec=180, vacancy_sec=60, min_visits=3)


def park(learner, spot, start, minutes=5, step=10):
	"""A car sits at `spot` for a while, seen every `step` seconds, then drives off."""
	t = start
	while t <= start + minutes * 60:
		learner.observe([spot], t)
		t += step
	learner.observe([], t + 70)  # empty for longer than the vacancy gap
	return t + 70


def test_three_separate_visits_suggest_a_slot(tmp_path):
	learner = make(tmp_path)
	t = 0
	for i, jitter in enumerate((0, 0.3, -0.4)):
		t = park(learner, (20 + jitter, 30), t + DAY)
	[suggestion] = learner.suggestions({}, now=t)
	assert suggestion["visits"] == 3
	assert Polygon(suggestion["polygon"]).area == 12.5
	assert Polygon(suggestion["polygon"]).contains(Polygon([(19.5, 29), (20.5, 29), (20.5, 31), (19.5, 31)]))


def test_one_long_stay_is_one_visit(tmp_path):
	learner = make(tmp_path)
	for t in range(0, 2 * DAY, 30):
		learner.observe([(20, 30)], t)
	assert learner.visit_count() == 1
	assert learner.suggestions({}, now=2 * DAY) == []


def test_a_passing_or_briefly_stopped_car_is_not_a_visit(tmp_path):
	learner = make(tmp_path)
	for round_ in range(5):
		park(learner, (20, 30), round_ * DAY, minutes=2)
	assert learner.visit_count() == 0


def test_a_moving_car_is_not_a_visit(tmp_path):
	learner = make(tmp_path)
	for t in range(0, 600, 10):
		learner.observe([(20 + t / 60, 30)], t)  # 1 m every 60 s: never stays within 0.5 m
	assert learner.visit_count() == 0


def test_restart_mid_stay_does_not_count_the_stay_twice(tmp_path):
	learner = make(tmp_path)
	for t in range(0, 100, 10):
		learner.observe([(20, 30)], t)
	learner.flush()
	restarted = make(tmp_path)
	for t in range(110, 400, 10):
		restarted.observe([(20, 30)], t)
	assert restarted.visit_count() == 1


def test_known_slots_and_rejected_spots_get_no_suggestion(tmp_path):
	learner = make(tmp_path)
	t = 0
	for _ in range(3):
		t = park(learner, (20, 30), t + DAY)
	existing = {"A1": Polygon([(18.7, 27.5), (21.3, 27.5), (21.3, 32.5), (18.7, 32.5)])}
	assert learner.suggestions(existing, now=t) == []
	[suggestion] = learner.suggestions({}, now=t)
	learner.reject(suggestion["id"])
	for _ in range(3):
		t = park(learner, (20, 30), t + DAY)
	assert learner.suggestions({}, now=t) == []


def test_suggestion_ids_stay_the_same_as_visits_accumulate(tmp_path):
	learner = make(tmp_path)
	t = 0
	for _ in range(3):
		t = park(learner, (20, 30), t + DAY)
	[first] = learner.suggestions({}, now=t)
	t = park(learner, (20.4, 30.2), t + DAY)
	[second] = learner.suggestions({}, now=t)
	assert first["id"] == second["id"] and second["visits"] == 4


def test_suggested_slot_is_turned_like_the_nearest_slot(tmp_path):
	learner = make(tmp_path)
	t = 0
	for _ in range(3):
		t = park(learner, (40, 10), t + DAY)
	wide = Polygon([(0, 0), (5, 0), (5, 2.5), (0, 2.5)])  # lies along x
	[suggestion] = learner.suggestions({"A1": wide}, now=t)
	x1, y1, x2, y2 = Polygon(suggestion["polygon"]).bounds
	assert (round(x2 - x1, 2), round(y2 - y1, 2)) == (5.0, 2.5)


def test_slots_unused_for_a_month_are_flagged_not_removed(tmp_path):
	learner = make(tmp_path)
	learner.slot_used("A1", 0)
	assert learner.unused(["A1", "B1"], now=10 * DAY) == []
	assert learner.unused(["A1", "B1"], now=31 * DAY) == ["A1"]  # B1's clock started on day 10
	assert learner.unused(["A1", "B1"], now=41 * DAY) == ["A1", "B1"]
	learner.slot_used("A1", 41 * DAY)
	assert learner.unused(["A1", "B1"], now=42 * DAY) == ["B1"]


def test_damaged_file_is_not_overwritten(tmp_path):
	path = tmp_path / "learner.json"
	path.write_text("oops", encoding="utf-8")
	try:
		SlotLearner(str(path), 180, 60, 3)
	except ValueError:
		pass
	else:
		raise AssertionError("loaded a damaged file")
	assert path.read_text(encoding="utf-8") == "oops"
