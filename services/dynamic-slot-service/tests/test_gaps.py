from classifier import classify
from gap_analyzer import find_gaps


def test_gap_between_neighbours_in_a_row():
	assert find_gaps([[400, 110, 500, 300], [0, 100, 100, 300]]) == [[100, 100, 300, 200]]


def test_vehicles_in_different_rows_make_no_gap():
	assert find_gaps([[0, 0, 100, 100], [400, 500, 500, 600]]) == []


def test_touching_or_overlapping_vehicles_make_no_gap():
	assert find_gaps([[0, 0, 100, 100], [100, 0, 200, 100], [150, 0, 250, 100]]) == []


def test_a_wide_vehicle_covers_the_space_behind_it():
	assert find_gaps([[0, 0, 500, 100], [50, 0, 100, 100], [300, 0, 400, 100]]) == []


def test_fewer_than_two_vehicles():
	assert find_gaps([]) == []
	assert find_gaps([[0, 0, 10, 10]]) == []


def test_classify_picks_the_largest_type_that_fits():
	assert classify(250, 300) == "van"
	assert classify(249, 300) == "car"
	assert classify(60, 80) == "motorcycle"
	assert classify(59, 300) is None


def test_a_vehicle_partly_inside_a_gap_cancels_it():
	assert find_gaps([[0, 0, 100, 200], [300, 0, 400, 200], [150, 110, 250, 310]]) == []


def test_a_tall_vehicle_does_not_hide_gaps_elsewhere():
	cars = [[0, 0, 100, 180], [300, 0, 400, 180], [100, 220, 300, 400], [800, 0, 950, 400]]
	assert [100, 0, 200, 180] in find_gaps(cars)
