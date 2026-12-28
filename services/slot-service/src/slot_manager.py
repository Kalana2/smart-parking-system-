import json
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone

from shapely import Polygon as ShapelyPolygon

from iou import match_vehicle_to_slot


@dataclass
class SlotDefinition:
	slot_id: str
	polygon: list  # list of [x, y] coords
	label: str = ""


@dataclass
class SlotState:
	slot_id: str
	status: str = "free"  # "occupied" | "free"
	track_id: int = -1
	iou_score: float = 0.0
	last_updated: str = ""


@dataclass
class SlotDefinitions:
	camera_id: str = ""
	image_width: int = 0
	image_height: int = 0
	slots: list = field(default_factory=list)  # list of SlotDefinition dicts


def _utc_now():
	return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class SlotManager:
	def __init__(self, slot_defs_path, iou_threshold, camera_id):
		self._path = slot_defs_path
		self._iou_threshold = iou_threshold
		self._camera_id = camera_id
		self._lock = threading.Lock()

		self._definitions = SlotDefinitions(camera_id=camera_id)
		self._polygons = {}  # slot_id -> Shapely Polygon
		self._states = {}  # slot_id -> SlotState

		self._load()

	def _load(self):
		try:
			with open(self._path, "r", encoding="utf-8") as f:
				raw = json.load(f)
			self._definitions = SlotDefinitions(
				camera_id=raw.get("camera_id", self._camera_id),
				image_width=raw.get("image_width", 0),
				image_height=raw.get("image_height", 0),
				slots=raw.get("slots", []),
			)
		except (FileNotFoundError, json.JSONDecodeError):
			self._definitions = SlotDefinitions(camera_id=self._camera_id)
			self._save()

		self._rebuild_index()

	def _save(self):
		raw = {
			"camera_id": self._definitions.camera_id,
			"image_width": self._definitions.image_width,
			"image_height": self._definitions.image_height,
			"slots": self._definitions.slots,
		}
		with open(self._path, "w", encoding="utf-8") as f:
			json.dump(raw, f, indent=2)

	def _rebuild_index(self):
		self._polygons = {}
		for slot in self._definitions.slots:
			slot_id = slot["slot_id"]
			coords = slot["polygon"]
			self._polygons[slot_id] = ShapelyPolygon(coords)
			if slot_id not in self._states:
				self._states[slot_id] = SlotState(slot_id=slot_id)

	def get_definitions(self):
		with self._lock:
			return {
				"camera_id": self._definitions.camera_id,
				"image_width": self._definitions.image_width,
				"image_height": self._definitions.image_height,
				"slots": list(self._definitions.slots),
			}

	def update_definitions(self, data):
		with self._lock:
			self._definitions = SlotDefinitions(
				camera_id=data.get("camera_id", self._camera_id),
				image_width=data.get("image_width", 0),
				image_height=data.get("image_height", 0),
				slots=data.get("slots", []),
			)
			self._rebuild_index()
			self._save()
			return self.get_definitions()

	def get_states(self):
		with self._lock:
			return [
				{
					"slot_id": s.slot_id,
					"status": s.status,
					"track_id": s.track_id,
					"iou_score": s.iou_score,
					"last_updated": s.last_updated,
				}
				for s in self._states.values()
			]

	def get_state(self, slot_id):
		with self._lock:
			s = self._states.get(slot_id)
			if not s:
				return None
			return {
				"slot_id": s.slot_id,
				"status": s.status,
				"track_id": s.track_id,
				"iou_score": s.iou_score,
				"last_updated": s.last_updated,
			}

	def process_vehicles(self, vehicles, camera_id):
		changes = []
		now = _utc_now()

		with self._lock:
			matched = set()

			for vehicle in vehicles:
				track_id = vehicle["track_id"]
				bbox = vehicle["bbox"]
				best_slot = None
				best_iou = 0.0

				for slot_id, polygon in self._polygons.items():
					iou = match_vehicle_to_slot(bbox, polygon)
					if iou > best_iou:
						best_iou = iou
						best_slot = slot_id

				if best_slot and best_iou >= self._iou_threshold:
					matched.add(best_slot)
					state = self._states[best_slot]
					if state.status != "occupied" or state.track_id != track_id:
						state.status = "occupied"
						state.track_id = track_id
						state.iou_score = round(best_iou, 4)
						state.last_updated = now
						changes.append({
							"event_id": "",
							"timestamp": now,
							"camera_id": camera_id,
							"slot_id": best_slot,
							"status": "occupied",
							"track_id": track_id,
							"iou_score": round(best_iou, 4),
						})

			for slot_id, state in self._states.items():
				if slot_id not in matched and state.status == "occupied":
					left_track_id = state.track_id
					state.status = "free"
					state.track_id = -1
					state.iou_score = 0.0
					state.last_updated = now
					changes.append({
						"event_id": "",
						"timestamp": now,
						"camera_id": camera_id,
						"slot_id": slot_id,
						"status": "free",
						"track_id": left_track_id,
						"iou_score": 0.0,
					})

		return changes
