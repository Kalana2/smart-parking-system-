import sys
from pathlib import Path

from shapely import Polygon


SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.append(str(SRC_DIR))

from slot_learner import SlotLearner

DAY = 86400


def make(tmp_path):
	return SlotLearner(str(tmp_path / "learner.json"), park_min_sec=180, vacancy_sec=60, min_visits=3)


def park(learner, spot, start, minutes=5, step=10, key="cam:1"):
	"""A car sits at `spot` for a while, seen every `step` seconds, then drives off."""
	t = start
	while t <= start + minutes * 60:
		learner.observe([(spot[0], spot[1], key)], t)
		t += step
	learner.observe([], t + 70)  # empty for longer than the vacancy gap
	return t + 70


def test_three_separate_visits_suggest_a_slot(tmp_path):
	learner = make(tmp_path)
	t = 0
	for i, jitter in enumerate((0, 0.3, -0.4)):
		t = park(learner, (20 + jitter, 30), t + DAY, key=f"cam:{i}")
	[suggestion] = learner.suggestions({}, now=t)
	assert suggestion["visits"] == 3
	assert Polygon(suggestion["polygon"]).area == 12.5
	assert Polygon(suggestion["polygon"]).contains(Polygon([(19.5, 29), (20.5, 29), (20.5, 31), (19.5, 31)]))


def test_one_long_stay_is_one_visit(tmp_path):
	learner = make(tmp_path)
	for t in range(0, 2 * DAY, 30):
		learner.observe([(20, 30, "cam:1")], t)
	assert learner.visit_count() == 1
	assert learner.suggestions({}, now=2 * DAY) == []


def test_a_passing_or_briefly_stopped_car_is_not_a_visit(tmp_path):
	learner = make(tmp_path)
	for round_ in range(5):
		park(learner, (20, 30), round_ * DAY, minutes=2, key=f"cam:{round_}")
	assert learner.visit_count() == 0


def test_a_moving_car_is_not_a_visit(tmp_path):
	learner = make(tmp_path)
	for t in range(0, 600, 10):
		learner.observe([(20 + t / 60, 30, "cam:1")], t)  # 1 m every 60 s: never stays within 0.5 m
	assert learner.visit_count() == 0


def test_restart_mid_stay_does_not_count_the_stay_twice(tmp_path):
	learner = make(tmp_path)
	for t in range(0, 100, 10):
		learner.observe([(20, 30, "cam:1")], t)
	learner.flush()
	restarted = make(tmp_path)
	for t in range(110, 400, 10):
		restarted.observe([(20, 30, "cam:1")], t)
	assert restarted.visit_count() == 1


def test_known_slots_and_rejected_spots_get_no_suggestion(tmp_path):
	learner = make(tmp_path)
	t = 0
	for i in range(3):
		t = park(learner, (20, 30), t + DAY, key=f"cam:{i}")
	existing = {"A1": Polygon([(18.7, 27.5), (21.3, 27.5), (21.3, 32.5), (18.7, 32.5)])}
	assert learner.suggestions(existing, now=t) == []
	[suggestion] = learner.suggestions({}, now=t)
	learner.reject(suggestion["id"])
	for i in range(3):
		t = park(learner, (20, 30), t + DAY, key=f"cam:{10 + i}")
	assert learner.suggestions({}, now=t) == []


def test_suggestion_ids_stay_the_same_as_visits_accumulate(tmp_path):
	learner = make(tmp_path)
	t = 0
	for i in range(3):
		t = park(learner, (20, 30), t + DAY, key=f"cam:{i}")
	[first] = learner.suggestions({}, now=t)
	t = park(learner, (20.4, 30.2), t + DAY, key="cam:9")
	[second] = learner.suggestions({}, now=t)
	assert first["id"] == second["id"] and second["visits"] == 4


def test_suggested_slot_is_turned_like_the_nearest_slot(tmp_path):
	learner = make(tmp_path)
	t = 0
	for i in range(3):
		t = park(learner, (40, 10), t + DAY, key=f"cam:{i}")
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


def test_a_camera_that_goes_blind_for_a_minute_does_not_split_one_parking(tmp_path):
	learner = make(tmp_path)
	for t in range(0, 4000, 10):
		if 600 <= t < 670 or 1500 <= t < 1570:
			continue  # nothing seen for 70 s, twice
		learner.observe([(20, 30, "cam:1")], t)
	assert learner.visit_count() == 1


def test_two_cameras_placing_one_car_slightly_apart_count_once(tmp_path):
	learner = make(tmp_path)
	for day in (1, 2):
		for t in range(day * DAY, day * DAY + 600, 10):
			learner.observe([(20, 30, "cam_a:3"), (20.6, 30, "cam_b:8")], t)
		learner.observe([], day * DAY + 700)
	assert learner.visit_count() == 2  # two parkings, not four


def test_position_jitter_around_the_stay_radius_counts_once(tmp_path):
	learner = make(tmp_path)
	for i, t in enumerate(range(0, 900, 10)):
		learner.observe([(20 + (0.55 if i % 2 else 0.45), 30, "cam:1")], t)
	assert learner.visit_count() == 1


def test_traffic_passing_the_same_spot_is_not_a_parked_car(tmp_path):
	learner = make(tmp_path)
	for i, start in enumerate(range(0, 3 * 3600, 50)):  # a new car every 50 s, each in view for 15 s
		for t in range(start, start + 15, 5):
			learner.observe([(20, 30, f"cam:{i}")], t)
	assert learner.visit_count() == 0


def test_rejecting_a_spot_removes_every_visit_that_made_it(tmp_path):
	learner = make(tmp_path)
	t = 0
	for i, x in enumerate((0, 0.9, 1.1, 1.2, 1.3, 1.4)):
		t = park(learner, (x, 0), t + DAY, key=f"cam:{i}")
	suggestions = learner.suggestions({}, now=t)
	assert suggestions
	assert learner.reject(suggestions[0]["id"])
	assert learner.suggestions({}, now=t) == []


def test_a_slot_that_has_been_occupied_all_month_is_not_unused(tmp_path):
	learner = make(tmp_path)
	learner.slot_used("A1", 0)
	assert learner.unused(["A1"], now=40 * DAY, occupied=["A1"]) == []
	assert learner.unused(["A1"], now=41 * DAY) == []  # occupied a moment ago, so its clock restarted
	assert learner.unused(["A1"], now=75 * DAY) == ["A1"]


def test_a_deleted_slot_does_not_leave_a_clock_behind_for_a_reused_id(tmp_path):
	learner = make(tmp_path)
	learner.slot_used("A1", 0)
	learner.unused(["B1"], now=10 * DAY)  # A1 is gone from the map
	assert learner.unused(["A1"], now=40 * DAY) == []  # a new A1: its clock starts now


def test_one_car_parked_all_day_with_two_blind_minutes_is_one_visit(tmp_path):
	learner = make(tmp_path)
	for t in range(0, 8 * 3600, 10):
		if 7200 <= t < 7270 or 18000 <= t < 18070:
			continue  # the camera saw nothing for 70 s, twice
		learner.observe([(20, 30, "cam:1")], t)
	assert learner.visit_count() == 1
	assert learner.suggestions({}, now=8 * 3600) == []


def test_a_tracker_that_renumbers_a_parked_car_does_not_split_or_lose_its_stay(tmp_path):
	for hours, every_sec in ((4, 2400), (4, 120)):
		learner = SlotLearner(str(tmp_path / f"{every_sec}.json"), 180, 60, 3)
		for t in range(0, hours * 3600, 5):
			learner.observe([(20, 30, f"cam:{t // every_sec}")], t)  # a new id every `every_sec`, with no gap between them
		assert learner.visit_count() == 1, every_sec


def test_back_to_back_cars_each_count(tmp_path):
	learner = make(tmp_path)
	for car_number in range(20):  # twenty cars, 20 minutes each, two minutes between them
		start = car_number * 22 * 60
		for t in range(start, start + 20 * 60, 10):
			learner.observe([(20, 30, f"cam:{car_number}")], t)
	assert learner.visit_count() == 20


def test_cars_arriving_at_the_same_second_a_stay_ends_are_not_one_stay(tmp_path):
	learner = make(tmp_path)
	for t in range(0, 600, 10):  # a car sits for 10 minutes
		learner.observe([(20, 30, "cam:1")], t)
	for t in range(600, 640, 5):  # then a different car is there for only 40 s: nothing parked
		learner.observe([(20, 30, "cam:2"), (21.5, 30, "cam:1")], t)
	assert learner.visit_count() == 1
