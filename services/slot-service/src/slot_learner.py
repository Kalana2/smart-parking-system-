"""Learn where cars park outside known slots, and suggest slots there. The user decides; nothing is added by itself."""

import json
import math
import os
import tempfile
import threading

from shapely import Polygon

SLOT_LENGTH_M, SLOT_WIDTH_M = 5.0, 2.5
STAY_RADIUS_M = 0.5  # a parked car stays this close to where it stopped
CLUSTER_RADIUS_M = 1.0
SAVE_EVERY_SEC = 30
UNUSED_SEC = 30 * 86400
MAX_VISITS = 5000


def _rect(x, y, angle):
	"""SLOT_LENGTH_M x SLOT_WIDTH_M rectangle centred on (x, y), its long side along `angle` (radians)."""
	ux, uy = math.cos(angle), math.sin(angle)
	vx, vy = -uy, ux
	half_l, half_w = SLOT_LENGTH_M / 2, SLOT_WIDTH_M / 2
	corners = [(1, 1), (1, -1), (-1, -1), (-1, 1)]
	return [[round(x + sl * half_l * ux + sw * half_w * vx, 2), round(y + sl * half_l * uy + sw * half_w * vy, 2)] for sl, sw in corners]


def _long_axis(shape):
	"""Direction (radians) of the long side of a slot; 90 degrees (along y) for no slot."""
	corners = list(shape.minimum_rotated_rectangle.exterior.coords)
	edges = [(corners[i + 1][0] - corners[i][0], corners[i + 1][1] - corners[i][1]) for i in range(2)]
	dx, dy = max(edges, key=lambda e: math.hypot(*e))
	return math.atan2(dy, dx)


class SlotLearner:
	def __init__(self, path, park_min_sec, vacancy_sec, min_visits):
		self._path = path
		self._park_min = park_min_sec
		self._vacancy = vacancy_sec
		self._min_visits = min_visits
		self._lock = threading.Lock()
		self._stays = []  # cars currently stopped: {"x", "y", "start", "last", "counted"}
		self._visits = []  # finished parking visits: {"x", "y", "t"}
		self._rejected = []  # [x, y]
		self._used = {}  # slot_id -> epoch it was last occupied
		self._dirty = False
		self._last_save = 0.0
		self._load()

	def _load(self):
		try:
			with open(self._path, "r", encoding="utf-8") as handle:
				raw = json.load(handle)
		except FileNotFoundError:
			return
		except json.JSONDecodeError as exc:
			raise ValueError(f"{self._path} is not valid JSON ({exc}); fix or remove it") from exc
		self._stays = raw.get("stays", [])
		self._visits = raw.get("visits", [])
		self._rejected = raw.get("rejected", [])
		self._used = raw.get("used", {})

	def _save(self, now):
		raw = {"stays": self._stays, "visits": self._visits, "rejected": self._rejected, "used": self._used}
		directory = os.path.dirname(os.path.abspath(self._path))
		with tempfile.NamedTemporaryFile("w", dir=directory, delete=False, encoding="utf-8", suffix=".tmp") as handle:
			json.dump(raw, handle)
		os.replace(handle.name, self._path)
		self._dirty, self._last_save = False, now

	def flush(self):
		with self._lock:
			self._save(self._last_save)

	def _changed(self, now, urgent=False):
		self._dirty = True
		if urgent or now - self._last_save >= SAVE_EVERY_SEC:
			self._save(now)

	def observe(self, points, now):
		"""`points` are map positions of vehicles that are in no slot, from one camera frame."""
		with self._lock:
			# A stay ends once nothing has been near it for a while, whichever camera looked.
			self._stays = [s for s in self._stays if now - s["last"] <= self._vacancy]
			for x, y in points:
				stay = next((s for s in self._stays if math.dist((s["x"], s["y"]), (x, y)) <= STAY_RADIUS_M), None)
				if stay is None:
					self._stays.append({"x": x, "y": y, "start": now, "last": now, "counted": False})
					self._changed(now)
					continue
				stay["last"] = now
				if not stay["counted"] and now - stay["start"] >= self._park_min:
					stay["counted"] = True
					self._visits.append({"x": stay["x"], "y": stay["y"], "t": now})
					del self._visits[:-MAX_VISITS]
					self._changed(now, urgent=True)
				else:
					self._changed(now)

	def visit_count(self):
		with self._lock:
			return len(self._visits)

	def suggestions(self, existing, now):
		"""`existing` maps slot_id -> shapely polygon of the slots already on the map."""
		with self._lock:
			clusters = []  # each: {"x", "y", "id", "n"}, centre is the running mean
			for visit in self._visits:
				if any(math.dist(visit_xy, (visit["x"], visit["y"])) <= CLUSTER_RADIUS_M for visit_xy in self._rejected):
					continue
				near = next((c for c in clusters if math.dist((c["x"], c["y"]), (visit["x"], visit["y"])) <= CLUSTER_RADIUS_M), None)
				if near is None:
					clusters.append({"x": visit["x"], "y": visit["y"], "n": 1, "id": f"s{round(visit['x'] * 10)}_{round(visit['y'] * 10)}"})
				else:
					near["x"] += (visit["x"] - near["x"]) / (near["n"] + 1)
					near["y"] += (visit["y"] - near["y"]) / (near["n"] + 1)
					near["n"] += 1

			result = []
			for cluster in clusters:
				if cluster["n"] < self._min_visits:
					continue
				nearest = min(existing.values(), key=lambda shape: shape.distance(Polygon(_rect(cluster["x"], cluster["y"], 0))), default=None)
				polygon = _rect(cluster["x"], cluster["y"], _long_axis(nearest) if nearest else math.pi / 2)
				shape = Polygon(polygon)
				if any(shape.intersection(other).area > 0.3 * shape.area for other in existing.values()):
					continue
				result.append({"id": cluster["id"], "visits": cluster["n"], "polygon": polygon})
			return result

	def reject(self, suggestion_id):
		"""Never suggest this spot again, and forget the visits that led to it."""
		with self._lock:
			first = next(
				(v for v in self._visits if f"s{round(v['x'] * 10)}_{round(v['y'] * 10)}" == suggestion_id), None
			)
			if first is None:
				return False
			self._rejected.append([first["x"], first["y"]])
			self._visits = [v for v in self._visits if math.dist((v["x"], v["y"]), (first["x"], first["y"])) > CLUSTER_RADIUS_M]
			self._changed(self._last_save, urgent=True)
			return True

	def slot_used(self, slot_id, now):
		with self._lock:
			self._used[slot_id] = now
			self._changed(now)

	def unused(self, slot_ids, now):
		"""Slots nobody has used for 30 days. A slot never seen in use starts its clock on the first call."""
		with self._lock:
			flagged = []
			for slot_id in slot_ids:
				last = self._used.setdefault(slot_id, now)
				if now - last > UNUSED_SEC:
					flagged.append(slot_id)
			return flagged
