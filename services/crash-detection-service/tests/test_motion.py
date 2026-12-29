import math

from motion_analyzer import MotionAnalyzer

W, H = 100, 60  # every car is a 100 x 60 box in a 640 x 360 picture


def car(track_id, x, y, cls="car"):
	return {"track_id": track_id, "class": cls, "bbox": [x - W / 2, y - H / 2, x + W / 2, y + H / 2]}


def run(analyzer, frames, camera="cam", step=0.1, start=1000.0):
	"""`frames` is a list of vehicle lists, one every `step` seconds. Returns every alert with its frame time."""
	alerts = []
	for i, vehicles in enumerate(frames):
		for alert in analyzer.update(camera, vehicles, start + i * step):
			alerts.append((round(i * step, 2), alert))
	return alerts


def reasons(alerts):
	return [(a["reason"], a["severity"], a["track_ids"]) for _, a in alerts]


def test_two_cars_that_run_into_each_other_raise_one_high_alert():
	frames = [[car(1, 300, 200), car(2, 700 - 40 * i, 200)] for i in range(40)]  # car 2 drives into parked car 1
	alerts = run(MotionAnalyzer(), frames)
	assert reasons(alerts) == [("overlap", "high", [1, 2])]
	x, y = alerts[0][1]["location"]
	assert 250 <= x <= 350 and 170 <= y <= 230  # inside the overlapping area


def test_parked_cars_next_to_each_other_or_seen_already_overlapping_do_not_alert():
	assert run(MotionAnalyzer(), [[car(1, 100, 200), car(2, 210, 200)]] * 30) == []
	assert run(MotionAnalyzer(), [[car(1, 100, 200), car(2, 130, 205)]] * 30) == []  # a picture where one hides the other


def test_a_moving_car_passing_behind_a_parked_one_is_not_a_crash_when_it_never_overlaps_enough():
	frames = [[car(1, 300, 200), car(2, 700 - 60 * i, 120)] for i in range(40)]  # a lane further back
	assert run(MotionAnalyzer(), frames) == []


def test_a_car_that_stops_dead_raises_a_medium_alert():
	frames = [[car(1, 100 + 30 * i, 200)] for i in range(20)] + [[car(1, 100 + 30 * 19, 200)]] * 20  # 300 px/s, then still
	alerts = run(MotionAnalyzer(), frames)
	assert reasons(alerts) == [("velocity", "medium", [1])]
	assert 1.9 <= alerts[0][0] <= 2.8  # soon after it stopped, not before


def test_a_car_that_brakes_gradually_does_not_alert():
	speeds = [max(0.0, 30 - 1.5 * i) for i in range(40)]  # slows over 2 seconds
	x, frames = 100.0, []
	for speed in speeds:
		x += speed
		frames.append([car(1, x, 200)])
	assert run(MotionAnalyzer(), frames + [[car(1, x, 200)]] * 20) == []


def test_a_sharp_turn_at_speed_raises_a_low_alert_and_a_gentle_curve_does_not():
	turn = [[car(1, 100 + 30 * i, 200)] for i in range(20)] + [[car(1, 100 + 30 * 19, 200 + 30 * (i + 1))] for i in range(20)]
	assert reasons(run(MotionAnalyzer(), turn)) == [("trajectory", "low", [1])]
	angle, x, y, curve = 0.0, 100.0, 200.0, []
	for _ in range(60):
		angle += math.radians(2)  # 20 degrees a second
		x, y = x + 30 * math.cos(angle), y + 30 * math.sin(angle)
		curve.append([car(1, x, y)])
	assert run(MotionAnalyzer(), curve) == []


def test_the_same_event_does_not_repeat_during_the_cooldown_but_may_after_it():
	def stop_and_go(x0):
		move = [[car(1, x0 + 30 * i, 200)] for i in range(20)]
		return move + [[car(1, x0 + 30 * 19, 200)]] * 10  # stops, and a second later is still

	stops = [[car(1, 100 + 30 * i, 200)] for i in range(20)] + [[car(1, 670, 200)]] * 15  # stop 1
	again = [[car(1, 670 - 30 * (i + 1), 200)] for i in range(20)] + [[car(1, 70, 200)]] * 15  # drives back, stop 2 at 3.5 s later
	assert len(run(MotionAnalyzer(cooldown_sec=10), stops + again)) == 1
	assert len(run(MotionAnalyzer(cooldown_sec=1), stops + again)) == 2


def test_an_overlap_replaces_the_velocity_alerts_for_the_same_cars():
	# car 2 hits car 1 and both stop dead in the same frames: one alert, the most serious
	frames = [[car(1, 300, 200), car(2, 700 - 30 * i, 200)] for i in range(14)] + [[car(1, 300, 200), car(2, 310, 200)]] * 15
	assert [a["reason"] for _, a in run(MotionAnalyzer(), frames)] == ["overlap"]


def test_only_vehicles_count():
	frames = [[car(1, 300, 200, cls="person"), car(2, 700 - 120 * i, 200, cls="person")] for i in range(40)]
	assert run(MotionAnalyzer(), frames) == []
	assert run(MotionAnalyzer(), [[car(1, 100 + 30 * i, 200, cls="dog")] for i in range(20)] + [[car(1, 670, 200, cls="dog")]] * 20) == []


def test_cameras_are_kept_apart():
	analyzer = MotionAnalyzer()
	both = []
	for i in range(40):
		both += analyzer.update("cam_a", [car(1, 300, 200)], 1000 + i * 0.1)
		both += analyzer.update("cam_b", [car(1, 700 - 120 * i, 200)], 1000 + i * 0.1)  # same ids, different cameras
	assert both == []  # one car on each camera never meets the other


def test_a_track_id_reused_after_a_long_gap_is_a_new_vehicle():
	analyzer = MotionAnalyzer()
	run(analyzer, [[car(5, 100 + 30 * i, 200)] for i in range(20)], start=1000)
	late = run(analyzer, [[car(5, 600, 50)]] * 20, start=1100)  # the same id 100 s later, somewhere else, still
	assert late == []


def test_frames_out_of_order_or_repeated_are_ignored():
	analyzer = MotionAnalyzer()
	assert analyzer.update("cam", [car(1, 100, 200)], 1000.0) == []
	assert analyzer.update("cam", [car(1, 400, 200)], 999.0) == []  # earlier than the last frame: skipped, no negative speed
	assert analyzer.update("cam", [car(1, 400, 200)], 1000.0) == []


def test_broken_boxes_are_skipped_not_fatal():
	frames = [
		[
			{"track_id": 1, "class": "car", "bbox": [10, 10, 10, 10]},
			{"track_id": 2, "class": "car", "bbox": [50, 50, 20, 20]},
			car(3, 300, 200),
		]
	] * 5
	assert run(MotionAnalyzer(), frames) == []


def test_the_history_of_a_track_is_bounded():
	analyzer = MotionAnalyzer()
	run(analyzer, [[car(1, 100 + (i % 5), 200)] for i in range(5000)], step=0.1)
	assert analyzer.tracked() <= 1
	assert analyzer.history_length("cam", 1) <= 64


def crash_frames(n=40):
	return [[car(1, 300, 200), car(2, 700 - 40 * i, 200)] for i in range(n)]


def test_one_wrong_clock_value_does_not_blind_the_camera():
	analyzer = MotionAnalyzer()
	analyzer.update("cam", [car(1, 100, 200)], 1000.0 + 3600)  # a stamp an hour ahead
	assert reasons(run(analyzer, crash_frames(), start=1000.0)) == [("overlap", "high", [1, 2])]
	stepped_back = MotionAnalyzer()
	run(stepped_back, [[car(9, 50, 50)]] * 5, start=5000.0)
	assert reasons(run(stepped_back, crash_frames(), start=1000.0)) == [("overlap", "high", [1, 2])]  # clock set back hours


def test_parked_cars_that_swap_ids_or_jump_do_not_look_like_a_stop():
	swap = [[car(1, 100, 200), car(2, 210, 200)]] * 20 + [[car(2, 100, 200), car(1, 210, 200)]] * 20
	assert run(MotionAnalyzer(), swap) == []
	shifted = [[car(1, 300, 200)]] * 20 + [[car(1, 350, 200)]] * 20  # half the car hidden: the box centre moves 50 px at once
	assert run(MotionAnalyzer(), shifted) == []
	reused = [[car(5, 100, 200)]] * 20 + [[car(5, 600, 200)]] * 20  # the id taken by another parked car
	assert run(MotionAnalyzer(), reused) == []


def test_a_car_creeping_for_half_a_second_then_stopping_is_not_a_crash():
	frames = [[car(1, 100, 200)]] * 20 + [[car(1, 100 + 12 * i, 200)] for i in range(5)] + [[car(1, 160, 200)]] * 20
	assert run(MotionAnalyzer(), frames) == []


def test_a_looped_video_is_not_a_vehicle_that_teleports():
	clip = [[car(1, 100 + 8 * i, 200)] for i in range(60)]  # a 6 s clip: one car at a steady 80 px/s
	assert run(MotionAnalyzer(), clip * 10) == []


def test_a_car_missing_for_one_frame_at_impact_still_raises_the_overlap():
	frames = [[car(1, 300, 200), car(2, 700 - 20 * i, 200)] for i in range(30)]  # 200 px/s: overlapping from frame 19 on
	del frames[19][1]  # car 2 is not detected in the first frame where the boxes overlap by more than half
	assert reasons(run(MotionAnalyzer(), frames)) == [("overlap", "high", [1, 2])]


def test_boxes_the_tracker_only_predicted_are_not_vehicles():
	parked = [car(1, 300, 200)]
	coasting = [dict(car(2, 700 - 40 * i, 200), confidence=0.0) for i in range(40)]  # the detector lost car 2; the tracker glides it on
	frames = [parked + [coasting[i]] for i in range(40)]
	assert run(MotionAnalyzer(), frames) == []


def test_a_harmless_pass_by_does_not_hide_a_real_stop_a_few_seconds_later():
	passing = [[car(1, 300, 200), car(3, 700 - 40 * i, 200)] for i in range(14)]  # car 3 slides across parked car 1 at 1.0 s
	moving = [[car(1, 300 + 30 * i, 200)] for i in range(30)]  # then car 1 drives off for 3 s...
	stopped = [[car(1, 300 + 30 * 29, 200)]] * 20  # ...and hits something
	got = reasons(run(MotionAnalyzer(), passing + moving + stopped))
	assert ("overlap", "high", [1, 3]) in got and ("velocity", "medium", [1]) in got


def test_old_alert_records_are_forgotten():
	analyzer = MotionAnalyzer(cooldown_sec=1)
	for track in range(50):
		run(
			analyzer, [[car(track * 2 + 1, 300, 200), car(track * 2 + 2, 700 - 40 * i, 200)] for i in range(25)], start=1000.0 + track * 100
		)
	assert analyzer.remembered_alerts() <= 4


def test_a_huge_number_in_a_box_skips_only_that_vehicle():
	broken = {"track_id": 9, "class": "car", "bbox": [0, 0, 10**400, 10]}
	frames = [[broken] + vehicles for vehicles in crash_frames()]
	assert reasons(run(MotionAnalyzer(), frames)) == [("overlap", "high", [1, 2])]


def test_history_is_kept_by_time_not_by_count():
	analyzer = MotionAnalyzer()
	run(analyzer, [[car(1, 100 + (i % 3), 200)] for i in range(1200)], step=1 / 60)  # 20 s at 60 fps
	assert analyzer.history_length("cam", 1) <= 200
