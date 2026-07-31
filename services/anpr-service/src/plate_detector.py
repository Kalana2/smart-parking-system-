import os


def _heuristic_plate_bbox(vehicle_bbox, frame_width, frame_height):
	"""Crop the bottom-center region of the vehicle bbox where plates usually sit."""
	x1, y1, x2, y2 = vehicle_bbox
	width = x2 - x1
	height = y2 - y1

	plate_x1 = x1 + width * 0.2
	plate_x2 = x2 - width * 0.2
	plate_y1 = y2 - height * 0.35
	plate_y2 = y2 - height * 0.05

	return [
		max(0.0, plate_x1),
		max(0.0, plate_y1),
		min(float(frame_width), plate_x2),
		min(float(frame_height), plate_y2),
	]


class PlateDetector:
	def __init__(self, config):
		self.config = config
		self._model = None

	def _load_model(self):
		path = self.config.plate_model_path
		if not path or not os.path.exists(path):
			return None
		from ultralytics import YOLO

		return YOLO(path)

	def detect(self, frame, vehicle_bbox):
		frame_height, frame_width = frame.shape[:2]

		if self._model is None:
			self._model = self._load_model()

		if self._model is None:
			return _heuristic_plate_bbox(vehicle_bbox, frame_width, frame_height)

		results = self._model.predict(frame, verbose=False)
		if not results or results[0].boxes is None or len(results[0].boxes) == 0:
			return _heuristic_plate_bbox(vehicle_bbox, frame_width, frame_height)

		best = None
		for box in results[0].boxes:
			x1, y1, x2, y2 = [float(v) for v in box.xyxy[0]]
			vx1, vy1, vx2, vy2 = vehicle_bbox
			cx = (x1 + x2) / 2
			cy = (y1 + y2) / 2
			inside = (
				vx1 <= cx <= vx2
				and vy1 <= cy <= vy2
			)
			if not inside:
				continue
			area = (x2 - x1) * (y2 - y1)
			if best is None or area > best[0]:
				best = (area, [x1, y1, x2, y2])

		if best is None:
			return _heuristic_plate_bbox(vehicle_bbox, frame_width, frame_height)

		return best[1]
