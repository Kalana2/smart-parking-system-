"""Parking slots on the lot map, and which vehicle (seen by which camera) occupies each."""

import json
import math
import os
import re
import statistics
import tempfile
import threading
import time
from collections import deque
from datetime import datetime, timezone

from shapely import Point, Polygon

from background import map_bounds
from mapping import MAX_ABS_M, CameraMap

VEHICLE_CLASSES = {"car", "motorcycle", "bus", "truck", "bicycle"}
NAME = re.compile(r"[A-Za-z0-9_.-]{1,50}")
MAX_SLOTS = 500
LATEST = 253402300799  # 9999-12-31T23:59:59Z: the last time an event can carry


def _new_state():
	return {"status": "free", "track_id": -1, "camera_id": "", "updated": 0, "streaks": {}, "absent": 0, "absent_since": 0, "switch": None}


def _iso(epoch):
	return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def _slot(raw):
	"""Validate one slot; return it in storage form with its shapely polygon."""
	if not isinstance(raw, dict):
		raise ValueError("each slot must be an object")
	slot_id, label, points = raw.get("slot_id"), raw.get("label", ""), raw.get("polygon")
	if not isinstance(slot_id, str) or not NAME.fullmatch(slot_id):
		raise ValueError("slot_id must be 1-50 letters, digits, '_', '.' or '-'")
	if not isinstance(label, str) or len(label) > 100:
		raise ValueError("label must be text of at most 100 characters")
	try:
		label.encode("utf-8")  # a lone surrogate cannot be stored or sent
	except UnicodeEncodeError as exc:
		raise ValueError("label contains characters that cannot be stored") from exc
	try:
		polygon = [[float(x), float(y)] for x, y in points]
	except (TypeError, ValueError) as exc:
		raise ValueError(f"slot {slot_id}: polygon must be a list of [x, y] pairs") from exc
	if not 3 <= len(polygon) <= 50 or not all(math.isfinite(v) and abs(v) <= MAX_ABS_M for p in polygon for v in p):
		raise ValueError(f"slot {slot_id}: polygon needs 3-50 finite points within {MAX_ABS_M} m")
	shape = Polygon(polygon)
	if not shape.is_valid or shape.area < 0.01:
		raise ValueError(f"slot {slot_id}: polygon crosses itself or has no area")
	return {"slot_id": slot_id, "polygon": polygon, "label": label}, shape


class SlotManager:
	def __init__(self, map_path, camera_timeout_sec, confirm_frames=1, smooth_frames=1, max_m_per_px=None, state_path=None, outbox=None):
		self._outbox = outbox  # events are queued here while the lock is held, so they leave in the order things changed
		self._path = map_path
		self._state_path = state_path  # which slots are occupied, so a restart can free the ones whose car left
		self._unknown_cameras = set()
		self._camera_timeout = camera_timeout_sec
		self._confirm = confirm_frames  # consecutive frames that must agree before a slot changes
		self._smooth = smooth_frames  # a vehicle's position is the median of this many recent frames
		self._max_m_per_px = max_m_per_px  # ignore vehicles where one pixel covers more ground than this
		self._history = {}  # (camera_id, track_id) -> recent map positions
		self._lock = threading.RLock()
		self._cameras = {}  # camera_id -> CameraMap
		self._slots = {}  # slot_id -> {"slot_id", "polygon", "label"}
		self._shapes = {}  # slot_id -> shapely Polygon
		self._states = {}  # slot_id -> {"status", "track_id", "camera_id", "updated"}
		self._seen = {}  # camera_id -> {"at": epoch, "vehicles": [map dots of the latest frame]}
		self._plates = {}  # (camera_id, track_id) -> plate text
		self._load()

	# --- storage -------------------------------------------------------------

	def _load(self):
		try:
			with open(self._path, "r", encoding="utf-8") as handle:
				raw = json.load(handle)
		except FileNotFoundError:
			return
		except json.JSONDecodeError as exc:
			# Never replace a damaged map with an empty one: someone spent time drawing it.
			raise ValueError(f"{self._path} is not valid JSON ({exc}); fix or remove it") from exc
		for camera in raw.get("cameras", []):
			self._cameras[camera["camera_id"]] = CameraMap(**camera)
		if len(raw.get("slots", [])) > MAX_SLOTS:
			raise ValueError(f"{self._path} has more than the allowed {MAX_SLOTS} slots; it holds at most {MAX_SLOTS}")
		for entry in raw.get("slots", []):
			slot, shape = _slot(entry)
			self._slots[slot["slot_id"]], self._shapes[slot["slot_id"]] = slot, shape
			self._states[slot["slot_id"]] = _new_state()
		self._load_state()

	def _load_state(self):
		if not self._state_path:
			return
		try:
			with open(self._state_path, "r", encoding="utf-8") as handle:
				saved = json.load(handle)
			for slot_id, held in saved.items():
				try:
					track_id, camera_id, updated = int(held["track_id"]), str(held["camera_id"]), float(held["updated"])
					if slot_id not in self._states:
						continue
					if track_id < 0 or not camera_id or not math.isfinite(updated) or not 0 <= updated <= LATEST:
						raise ValueError("not a vehicle that could have been seen")
				except (ValueError, KeyError, TypeError, OverflowError) as exc:
					print(f"[slots] ignoring saved state of {slot_id}: {exc}")  # one bad entry must not block the others
					continue
				# the holding camera is silent until its first frame, so it counts as stale
				self._states[slot_id].update(status="occupied", track_id=track_id, camera_id=camera_id, updated=updated)
		except FileNotFoundError:
			pass
		except (ValueError, KeyError, TypeError, AttributeError) as exc:
			print(f"[slots] ignoring damaged {self._state_path}: {exc}")  # derived data: not worth stopping for

	def _emit(self, changes):
		if self._outbox and changes:
			self._outbox.add(changes)

	def _save_state(self):
		"""Best effort: losing this only means a restart cannot free a slot whose car left meanwhile."""
		if not self._state_path:
			return
		held = {
			i: {"track_id": s["track_id"], "camera_id": s["camera_id"], "updated": s["updated"]}
			for i, s in self._states.items()
			if s["status"] == "occupied"
		}
		try:
			directory = os.path.dirname(os.path.abspath(self._state_path))
			with tempfile.NamedTemporaryFile("w", dir=directory, delete=False, encoding="utf-8", suffix=".tmp") as handle:
				json.dump(held, handle)
			os.replace(handle.name, self._state_path)
		except OSError as exc:
			print(f"[slots] could not save {self._state_path}: {exc}")

	def _write(self, cameras, slots):
		"""Check that the map is sane, then save it. Raises before anything has changed in memory."""
		map_bounds({"cameras": [{"map_points": c.map_points} for c in cameras.values()], "slots": list(slots.values())})
		raw = {
			"cameras": [
				{
					"camera_id": c.camera_id,
					"image_points": c.image_points,
					"map_points": c.map_points,
					"ground_point": c.ground_point,
					"image_width": c.image_width,
					"image_height": c.image_height,
					"distortion": c.distortion,  # unrounded: a rounded value could fail the check on reload
				}
				for c in cameras.values()
			],
			"slots": list(slots.values()),
		}
		directory = os.path.dirname(os.path.abspath(self._path))
		with tempfile.NamedTemporaryFile("w", dir=directory, delete=False, encoding="utf-8", suffix=".tmp") as handle:
			json.dump(raw, handle, indent=2)
		os.replace(handle.name, self._path)  # a crash mid-write must not leave a half-written map

	# --- the map -------------------------------------------------------------

	def get_map(self):
		with self._lock:
			return {"cameras": [c.to_dict() for c in self._cameras.values()], "slots": list(self._slots.values())}

	def set_camera(self, camera_id, image_points, map_points, ground_point="bottom", image_width=0, image_height=0, distortion=None):
		if not isinstance(camera_id, str) or not NAME.fullmatch(camera_id):
			raise ValueError("camera_id must be 1-50 letters, digits, '_', '.' or '-'")
		camera = CameraMap(camera_id, image_points, map_points, ground_point, image_width, image_height, distortion)
		with self._lock:
			self._write({**self._cameras, camera_id: camera}, self._slots)
			self._cameras[camera_id] = camera
			self._forget_camera(camera_id)  # old dots were projected with the old calibration
		return camera.to_dict()

	def _forget_camera(self, camera_id):
		self._seen.pop(camera_id, None)
		for table in (self._history, self._plates):
			for key in [k for k in table if k[0] == camera_id]:
				del table[key]

	def delete_camera(self, camera_id, now=None):
		"""Remove a camera. Returns the `free` events for slots it was holding occupied."""
		now = time.time() if now is None else now
		with self._lock:
			if camera_id not in self._cameras:
				return []
			remaining = {k: v for k, v in self._cameras.items() if k != camera_id}
			self._write(remaining, self._slots)
			self._cameras = remaining
			self._forget_camera(camera_id)
			freed = [
				self._free(slot_id, state, now)
				for slot_id, state in self._states.items()
				if state["status"] == "occupied" and state["camera_id"] == camera_id
			]
			if freed:
				self._save_state()
				self._emit(freed)
			return freed

	def add_slot(self, raw, now=None):
		"""Add one slot without losing a change made at the same moment by someone else."""
		with self._lock:
			if isinstance(raw, dict) and raw.get("slot_id") in self._slots:
				raise ValueError(f"there is already a slot {raw['slot_id']}")
			return self.set_slots(list(self._slots.values()) + [raw], now)

	def set_slots(self, slots, now=None):
		"""Replace all slots. Returns the `free` events for occupied slots that were removed."""
		now = time.time() if now is None else now
		if not isinstance(slots, list) or len(slots) > MAX_SLOTS:
			raise ValueError(f"slots must be a list of at most {MAX_SLOTS}")
		parsed = [_slot(raw) for raw in slots]
		if len({s["slot_id"] for s, _ in parsed}) != len(parsed):
			raise ValueError("slot_id values must be unique")
		new_slots = {s["slot_id"]: s for s, _ in parsed}
		with self._lock:
			self._write(self._cameras, new_slots)
			changes = [
				self._free(slot_id, state, now)
				for slot_id, state in self._states.items()
				if state["status"] == "occupied" and slot_id not in new_slots
			]
			self._slots = new_slots
			self._shapes = {s["slot_id"]: shape for s, shape in parsed}
			self._states = {slot_id: self._states.get(slot_id) or _new_state() for slot_id in self._slots}
			if changes:
				self._save_state()
				self._emit(changes)
		return changes

	# --- live state ----------------------------------------------------------

	def _stale(self, camera_id, now):
		seen = self._seen.get(camera_id)
		return seen is None or now - seen["at"] > self._camera_timeout

	def _event(self, slot_id, state, status, now):
		return {
			"event_id": "",
			"timestamp": _iso(now),
			"camera_id": state["camera_id"],
			"slot_id": slot_id,
			"status": status,
			"track_id": state["track_id"],
			"iou_score": 1.0 if status == "occupied" else 0.0,
		}

	def _free(self, slot_id, state, now):
		event = self._event(slot_id, state, "free", now)  # names the vehicle that left; raises before any change
		state.update(status="free", track_id=-1, camera_id="", updated=now, streaks={}, absent=0, absent_since=0, switch=None)
		return event

	def _occupy(self, slot_id, state, camera_id, track_id, now):
		_iso(now)  # a time no event can carry raises here, before the slot changes without being announced
		state.update(
			status="occupied", track_id=track_id, camera_id=camera_id, updated=now, streaks={}, absent=0, absent_since=0, switch=None
		)
		return self._event(slot_id, state, "occupied", now)

	def process_vehicles(self, vehicles, camera_id, now=None):
		"""Feed one camera frame; return the slot changes it caused."""
		now = time.time() if now is None else now
		with self._lock:
			camera = self._cameras.get(camera_id)
			if camera is None:
				if camera_id not in self._unknown_cameras:
					self._unknown_cameras.add(camera_id)
					print(f"[slots] frames from {camera_id}, which has no calibration: ignoring them (calibrate it on /map)")
				return []
			dots = []
			for vehicle in vehicles:
				if vehicle["class"] not in VEHICLE_CLASSES:
					continue
				pixel = camera.ground_point_of(vehicle["bbox"])
				if self._max_m_per_px is not None and camera.metres_per_pixel(*pixel) > self._max_m_per_px:
					continue  # too far away to place on the map reliably
				point = camera.project(*pixel)
				if point is None:
					continue
				history = self._history.setdefault((camera_id, vehicle["track_id"]), deque(maxlen=self._smooth))
				history.append(point)
				x, y = statistics.median(p[0] for p in history), statistics.median(p[1] for p in history)
				dots.append({"track_id": vehicle["track_id"], "class": vehicle["class"], "x": x, "y": y})
			self._seen[camera_id] = {"at": now, "vehicles": dots}
			in_frame = {v["track_id"] for v in vehicles}
			# Track ids restart (video loop, restart), so nothing may outlive its track in this camera.
			for key in [k for k in self._plates if k[0] == camera_id and k[1] not in in_frame]:
				del self._plates[key]
			for key in [k for k in self._history if k[0] == camera_id and k[1] not in in_frame]:
				del self._history[key]

			changes = []
			for slot_id, shape in self._shapes.items():
				inside = sorted(d["track_id"] for d in dots if shape.covers(Point(d["x"], d["y"])))
				state = self._states[slot_id]
				if state["status"] == "free":
					# Count this camera's consecutive frames with a vehicle inside; other cameras' frames do not reset it.
					streak = state["streaks"][camera_id] = state["streaks"].get(camera_id, 0) + 1 if inside else 0
					if streak >= self._confirm:
						state["streaks"].clear()
						changes.append(self._occupy(slot_id, state, camera_id, inside[0], now))
				elif state["camera_id"] == camera_id:
					if inside:
						state["absent"] = 0
						if state["track_id"] in inside:
							state["switch"] = None
						else:  # another vehicle is there; believe it only when it stays
							candidate = inside[0]
							seen_for = state["switch"][1] + 1 if state["switch"] and state["switch"][0] == candidate else 1
							state["switch"] = (candidate, seen_for)
							if seen_for >= self._confirm:
								changes.append(self._occupy(slot_id, state, camera_id, candidate, now))
					else:
						state["switch"] = None
						if state["absent"] == 0:
							state["absent_since"] = now
						state["absent"] += 1
						# This camera lost the car. Free the slot only if no other live camera is looking at a vehicle in it
						# right now; if one is, wait for it to confirm (handover below) or to stop seeing it.
						if state["absent"] >= self._confirm and not self._watched_by_another(state, camera_id, now):
							changes.append(self._free(slot_id, state, now))
				elif inside:
					streak = state["streaks"][camera_id] = state["streaks"].get(camera_id, 0) + 1
					holder_quiet = self._stale(state["camera_id"], now)  # silent: proves nothing about the car
					holder_lost_it = state["absent"] >= self._confirm  # live, but no longer sees it
					if streak >= self._confirm and (holder_quiet or holder_lost_it):
						changes.append(self._occupy(slot_id, state, camera_id, inside[0], now))
				else:
					state["streaks"].pop(camera_id, None)
			if changes:
				self._save_state()
				self._emit(changes)
			return changes

	def _watched_by_another(self, state, camera_id, now):
		"""Does a live camera other than `camera_id` see a vehicle in this slot in its latest frame, newer than the holder's first empty one?"""
		return any(
			other != camera_id and streak > 0 and not self._stale(other, now) and self._seen[other]["at"] >= state["absent_since"]
			for other, streak in state["streaks"].items()
		)

	def outside_slots(self, camera_id):
		"""(x, y, "camera:track") of the latest frame's vehicles that are in no slot."""
		with self._lock:
			dots = self._seen.get(camera_id, {}).get("vehicles", [])
			return [
				(d["x"], d["y"], f"{camera_id}:{d['track_id']}")
				for d in dots
				if not any(shape.covers(Point(d["x"], d["y"])) for shape in self._shapes.values())
			]

	def note_plate(self, camera_id, track_id, plate):
		with self._lock:
			if camera_id not in self._cameras:
				return  # nothing will ever clear it
			self._plates[(camera_id, track_id)] = plate

	def _public_state(self, slot_id, state, now):
		plate = self._plates.get((state["camera_id"], state["track_id"]), "")
		return {
			"slot_id": slot_id,
			"status": state["status"],
			"track_id": state["track_id"],
			"camera_id": state["camera_id"],
			"plate": plate,
			"stale": state["status"] == "occupied" and self._stale(state["camera_id"], now),
			"last_updated": _iso(state["updated"]) if state["updated"] else "",
		}

	def get_state(self, slot_id, now=None):
		now = time.time() if now is None else now
		with self._lock:
			state = self._states.get(slot_id)
			return self._public_state(slot_id, state, now) if state else None

	def snapshot(self, now=None):
		"""Every slot and its status, as a slot.snapshot.v1 payload (the publisher adds event_id). Each slot carries the
		time of its own last change, not the snapshot's, so a snapshot can never outrank a real change sent after it."""
		now = time.time() if now is None else now
		with self._lock:
			slots = [
				{
					"slot_id": slot_id,
					"status": state["status"],
					"camera_id": state["camera_id"] if state["status"] == "occupied" else None,
					"updated": _iso(state["updated"]),
				}
				for slot_id, state in self._states.items()
			]
		return {"event_id": "", "timestamp": _iso(now), "slots": slots}

	def get_states(self, now=None):
		now = time.time() if now is None else now
		with self._lock:
			return [self._public_state(slot_id, state, now) for slot_id, state in self._states.items()]

	def live(self, now=None):
		"""What the map page shows: cameras, vehicle dots from live cameras, slot states."""
		now = time.time() if now is None else now
		with self._lock:
			cameras, vehicles = [], []
			for camera_id in self._cameras:
				seen = self._seen.get(camera_id)
				cameras.append(
					{
						"camera_id": camera_id,
						"active": not self._stale(camera_id, now),
						"age_sec": None if seen is None else round(now - seen["at"], 1),
					}
				)
				if seen is None or self._stale(camera_id, now):
					continue
				for dot in seen["vehicles"]:
					plate = self._plates.get((camera_id, dot["track_id"]), "")
					vehicles.append({**dot, "camera_id": camera_id, "plate": plate, "_at": seen["at"]})
			# The same plate on two cameras is one car: show its latest sighting.
			newest = {}
			for dot in vehicles:
				if dot["plate"] and dot["_at"] >= newest.get(dot["plate"], -1):
					newest[dot["plate"]] = dot["_at"]
			vehicles = [d for d in vehicles if not d["plate"] or newest[d["plate"]] == d["_at"]]
			for dot in vehicles:
				del dot["_at"]
			return {"cameras": cameras, "vehicles": vehicles, "slots": self.get_states(now)}
