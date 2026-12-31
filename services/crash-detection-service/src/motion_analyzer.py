"""Three rules over vehicles tracked on one camera: boxes that newly overlap, a sudden stop, and a sharp turn."""

import math

from velocity_tracker import TrackHistory

VEHICLE_CLASSES = {"car", "motorcycle", "bus", "truck", "bicycle"}
SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3}
STEADY = 0.8  # the speed before a sudden stop is within this factor of the speed before that (steady, not starting or slowing)
SAME_EVENT_SEC = 2.0  # a lesser alert is held back only this long after a more serious one for the same vehicle


def _valid_box(box):
	try:
		x1, y1, x2, y2 = (float(v) for v in box)
	except (TypeError, ValueError, OverflowError):
		return False
	return all(math.isfinite(v) for v in (x1, y1, x2, y2)) and x2 > x1 and y2 > y1


def _intersection(a, b):
	x1, y1, x2, y2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
	return (x1, y1, x2, y2) if x2 > x1 and y2 > y1 else None


def _iou(a, b):
	inter = _intersection(a, b)
	if inter is None:
		return 0.0
	area = (inter[2] - inter[0]) * (inter[3] - inter[1])
	return area / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - area)


def _speed(a, b):
	return math.hypot(b[1] - a[1], b[2] - a[2]) / (b[0] - a[0])


def _heading_change(p0, p1, p2):
	before = math.atan2(p1[2] - p0[2], p1[1] - p0[1])
	after = math.atan2(p2[2] - p1[2], p2[1] - p1[1])
	return abs(math.degrees((after - before + math.pi) % (2 * math.pi) - math.pi))


class MotionAnalyzer:
	def __init__(
		self,
		min_moving_px_s=30.0,
		sudden_stop_min_speed_px_s=100.0,
		drop_ratio=0.7,
		window_sec=0.5,
		heading_change_deg=60.0,
		iou_threshold=0.5,
		cooldown_sec=10.0,
		stale_sec=5.0,
		max_jump_px_s=3000.0,
	):
		self.min_moving = min_moving_px_s
		self.min_braking_speed = sudden_stop_min_speed_px_s  # slowing to a stop from a crawl is parking, not a crash
		self.drop_ratio = drop_ratio
		self.window = window_sec
		self.heading_change = heading_change_deg
		self.iou_threshold = iou_threshold
		self.cooldown = cooldown_sec
		self._stale = stale_sec
		self._history = TrackHistory(stale_sec, max(3.0, 4 * window_sec), max_jump_px_s)
		self._last_frame = {}  # camera_id -> time of its latest frame
		self._prev_present = {}  # camera_id -> track ids in the previous frame
		self._prev_overlap = {}  # camera_id -> pairs that overlapped in the previous frame
		self._alerted = {}  # (camera_id, reason, track_ids) -> time, for the cooldown
		self._serious = {}  # (camera_id, track_id) -> (time, severity rank) of its latest alert

	def _reset(self, camera_id):
		self._history.forget_camera(camera_id)
		self._prev_present.pop(camera_id, None)
		self._prev_overlap.pop(camera_id, None)
		for table in (self._alerted, self._serious):
			for key in [k for k in table if k[0] == camera_id]:
				del table[key]

	def _forget_old_alerts(self, t):
		horizon = max(self.cooldown, SAME_EVENT_SEC)
		for table in (self._alerted, self._serious):
			for key in [k for k, v in table.items() if t - (v[0] if isinstance(v, tuple) else v) >= horizon]:
				del table[key]

	def remembered_alerts(self):
		return len(self._alerted) + len(self._serious)

	def tracked(self):
		return len(self._history)

	def history_length(self, camera_id, track_id):
		return self._history.length(camera_id, track_id)

	def update(self, camera_id, vehicles, t):
		"""One camera frame at event time `t` (seconds). Returns the alerts it raises."""
		last = self._last_frame.get(camera_id, -math.inf)
		if t <= last:
			if t > last - self._stale:
				return []  # repeated or slightly out of order: a speed over a negative or zero time means nothing
			self._reset(camera_id)  # the clock jumped (a bad stamp, or it was set back): start again instead of going blind
		self._last_frame[camera_id] = t

		boxes = {}
		for vehicle in vehicles:
			# Confidence 0 is a box the tracker only predicted for a car the detector lost: not something that was seen.
			if vehicle.get("class") in VEHICLE_CLASSES and vehicle.get("confidence", 1.0) > 0 and _valid_box(vehicle.get("bbox")):
				boxes[vehicle["track_id"]] = [float(v) for v in vehicle["bbox"]]
		for track_id, box in boxes.items():
			self._history.add(camera_id, track_id, t, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
		self._history.forget_unseen(camera_id, t)

		alerts = self._overlaps(camera_id, boxes, t)
		for track_id in sorted(boxes):
			alerts += self._motion(camera_id, track_id, t)
		self._prev_present[camera_id] = set(boxes)
		allowed = [alert for alert in alerts if self._allowed(camera_id, alert, t)]
		self._forget_old_alerts(t)
		return allowed

	def _recent_speed(self, camera_id, track_id, t):
		"""The faster of the speed now and the speed a moment ago: a crash slows a car, so either shows it was moving."""
		p2, p1, p0 = (self._history.at(camera_id, track_id, t - lag) for lag in (0, self.window, 2 * self.window))
		speeds = [_speed(a, b) for a, b in ((p1, p2), (p0, p1)) if a and b and b[0] > a[0]]
		return max(speeds, default=0.0)

	def _overlaps(self, camera_id, boxes, t):
		now, alerts = set(), []
		ids = sorted(boxes)
		for i, a in enumerate(ids):
			for b in ids[i + 1 :]:
				if _iou(boxes[a], boxes[b]) > self.iou_threshold:
					now.add((a, b))
		previous = self._prev_overlap.get(camera_id, set())
		for a, b in sorted(now):
			# Both were tracked before this frame and this pair was not already overlapping. A vehicle missed for a
			# frame is still tracked, so a dropout at the moment of impact does not lose the alert.
			newly = (a, b) not in previous and self._history.length(camera_id, a) > 1 and self._history.length(camera_id, b) > 1
			moving = max(self._recent_speed(camera_id, a, t), self._recent_speed(camera_id, b, t)) >= self.min_moving
			if newly and moving:
				x1, y1, x2, y2 = _intersection(boxes[a], boxes[b])
				alerts.append(self._alert(camera_id, [a, b], "high", [(x1 + x2) / 2, (y1 + y2) / 2], "overlap", t))
		carried = {
			pair
			for pair in previous
			if not (pair[0] in boxes and pair[1] in boxes)  # one of them was missed this frame: remember they overlapped
			and self._history.length(camera_id, pair[0]) > 0
			and self._history.length(camera_id, pair[1]) > 0
		}
		self._prev_overlap[camera_id] = now | carried
		return alerts

	def _motion(self, camera_id, track_id, t):
		p3, p2, p1, p0 = (self._history.at(camera_id, track_id, t - lag) for lag in (3 * self.window, 0, self.window, 2 * self.window))
		if not (p2 and p1 and p0 and p0[0] < p1[0] < p2[0]):
			return []  # not enough history yet
		before, now = _speed(p0, p1), _speed(p1, p2)
		location = [p2[1], p2[2]]
		# A crash stops a car that was running at a steady speed. A car already slowing is braking, however hard.
		steady = p3 is not None and p3[0] < p0[0] and STEADY * _speed(p3, p0) <= before <= _speed(p3, p0) / STEADY
		if steady and before >= self.min_braking_speed and now <= before * (1 - self.drop_ratio):
			return [self._alert(camera_id, [track_id], "medium", location, "velocity", t)]
		if before >= self.min_moving and now >= self.min_moving and _heading_change(p0, p1, p2) > self.heading_change:
			return [self._alert(camera_id, [track_id], "low", location, "trajectory", t)]
		return []

	def _alert(self, camera_id, track_ids, severity, location, reason, t):
		return {
			"camera_id": camera_id,
			"track_ids": track_ids,
			"severity": severity,
			"location": [round(location[0], 1), round(location[1], 1)],
			"reason": reason,
			"time": t,
		}

	def _allowed(self, camera_id, alert, t):
		"""Cooldown per event, and a lesser alert is not raised for a vehicle that has just had a more serious one."""
		rank = SEVERITY_RANK[alert["severity"]]
		key = (camera_id, alert["reason"], tuple(alert["track_ids"]))
		if t - self._alerted.get(key, -math.inf) < self.cooldown:
			return False
		for track_id in alert["track_ids"]:
			seen_at, seen_rank = self._serious.get((camera_id, track_id), (-math.inf, 0))
			if seen_rank > rank and t - seen_at < SAME_EVENT_SEC:
				return False
		self._alerted[key] = t
		for track_id in alert["track_ids"]:
			seen_at, seen_rank = self._serious.get((camera_id, track_id), (-math.inf, 0))
			if t - seen_at >= SAME_EVENT_SEC or rank >= seen_rank:
				self._serious[(camera_id, track_id)] = (t, rank)
		return True
