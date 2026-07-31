#!/usr/bin/env python3
"""Generate a synthetic parking-lot video with readable license plates.

Overlays a real car crop (extracted from a sample video via YOLOv8) on a real
background frame and draws a readable plate on it, so the detection -> slot ->
ANPR pipeline can be exercised end to end.

The real background keeps YOLO detection reliable, and the upscaled car keeps
the plate large enough for EasyOCR to read.

Requirements:
  - models/yolov8n.pt
  - videos/sample.mp4  (run scripts/download-sample-video.sh first)

Usage:
  python scripts/gen_plate_samples.py
  python scripts/gen_plate_samples.py --out videos/plates.mp4 --seconds 8
  python scripts/gen_plate_samples.py --cars 2

Tip: run the detection service with CONFIDENCE_THRESHOLD=0.4 so the primary
car is always detected while it drifts across the frame.
"""

import argparse
import random
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
MODEL_PATH = ROOT / "models" / "yolov8n.pt"
SAMPLE_VIDEO = ROOT / "videos" / "sample.mp4"
TEMPLATE_CACHE = ROOT / "videos" / "car_templates"

FRAME_WIDTH = 640
FRAME_HEIGHT = 480
FPS = 20
GROUND_Y = 330
PLATES = ["ABC-1234", "KL7-4451", "XYZ-9876", "MNO-2468"]


def _require_model():
	if not MODEL_PATH.exists():
		sys.exit(f"missing model: {MODEL_PATH} (download into models/)")


def find_car_templates(model, count, min_conf=0.6, sample_every=15):
	cap = cv2.VideoCapture(str(SAMPLE_VIDEO))
	if not cap.isOpened():
		sys.exit(
			f"cannot open {SAMPLE_VIDEO}; run scripts/download-sample-video.sh first"
		)

	templates = []
	frame_index = 0
	while len(templates) < count:
		ok, frame = cap.read()
		if not ok:
			break
		if frame_index % sample_every != 0:
			frame_index += 1
			continue
		frame_index += 1

		results = model.predict(frame, verbose=False)[0]
		candidates = []
		for box in results.boxes:
			cls = results.names[int(box.cls)]
			conf = float(box.conf)
			if cls not in ("car", "truck") or conf < min_conf:
				continue
			x1, y1, x2, y2 = [int(v) for v in box.xyxy[0]]
			pad = 5
			crop = frame[max(0, y1 - pad) : y2 + pad, max(0, x1 - pad) : x2 + pad]
			if crop.shape[0] < 40 or crop.shape[1] < 80:
				continue
			candidates.append((conf, crop))
		candidates.sort(reverse=True)
		if candidates:
			templates.append(candidates[0][1])
			if len(templates) >= count:
				break

	cap.release()
	return templates


def load_or_extract_templates(model, count):
	TEMPLATE_CACHE.mkdir(parents=True, exist_ok=True)
	cached = sorted(TEMPLATE_CACHE.glob("*.png"))
	if len(cached) >= count:
		return [cv2.imread(str(path)) for path in cached[:count]]

	templates = find_car_templates(model, count)
	for i, template in enumerate(templates):
		cv2.imwrite(str(TEMPLATE_CACHE / f"car_{i}.png"), template)
	return templates


def find_background(model, max_cars=4):
	"""Return a real frame from the sample video with few detected cars."""
	cap = cv2.VideoCapture(str(SAMPLE_VIDEO))
	if not cap.isOpened():
		return None

	best = None
	frame_index = 0
	while True:
		ok, frame = cap.read()
		if not ok:
			break
		if frame_index % 5 != 0:
			frame_index += 1
			continue
		frame_index += 1

		results = model.predict(frame, verbose=False)[0]
		ncars = sum(
			1
			for box in results.boxes
			if float(box.conf) > 0.4
			and results.names[int(box.cls)] in ("car", "truck")
		)
		if ncars <= max_cars:
			best = frame
			break

	cap.release()
	if best is None:
		return None
	return cv2.resize(best, (FRAME_WIDTH, FRAME_HEIGHT))


def draw_plate(frame, x1, y1, x2, y2, text):
	"""Draw a dark plate (black background, white text) on the frame."""
	frame[y1:y2, x1:x2] = (25, 25, 25)

	font = cv2.FONT_HERSHEY_SIMPLEX
	height = y2 - y1
	scale = height / 48.0
	thickness = max(1, int(height / 12))
	(text_w, text_h), _ = cv2.getTextSize(text, font, scale, thickness)
	tx = x1 + ((x2 - x1) - text_w) // 2
	ty = y1 + ((y2 - y1) + text_h) // 2
	cv2.putText(
		frame, text, (tx, ty), font, scale, (250, 250, 250), thickness, cv2.LINE_AA
	)


class Car:
	def __init__(self, template, plate, lane_y, target_width, speed, rng):
		self.plate = plate
		self.lane_y = lane_y
		self.speed = speed
		self.direction = rng.choice([-1, 1])

		th, tw = template.shape[:2]
		scale = target_width / tw
		self.width = int(tw * scale)
		self.height = int(th * scale)
		self.image = cv2.resize(
			template, (self.width, self.height), interpolation=cv2.INTER_CUBIC
		)
		self.x = rng.randint(0, FRAME_WIDTH - self.width)

	def draw(self, frame):
		y = min(self.lane_y - self.height, FRAME_HEIGHT - self.height)

		# ground shadow anchors the car and improves YOLO detection
		cv2.ellipse(
			frame,
			(int(self.x + self.width / 2), y + self.height + 6),
			(int(self.width * 0.75), int(self.height * 0.06)),
			0, 0, 360,
			(40, 46, 52),
			-1,
		)

		x_int = int(self.x)
		dst_x1 = x_int
		dst_x2 = x_int + self.width
		src_x1, src_x2 = 0, self.width
		if dst_x1 < 0:
			src_x1 = -dst_x1
			dst_x1 = 0
		if dst_x2 > FRAME_WIDTH:
			src_x2 -= dst_x2 - FRAME_WIDTH
			dst_x2 = FRAME_WIDTH
		if dst_x1 >= FRAME_WIDTH or dst_x2 <= dst_x1 or src_x2 <= src_x1:
			return
		frame[y : y + self.height, dst_x1:dst_x2] = self.image[:, src_x1:src_x2]

		# plate hangs near the car bottom, within the ANPR heuristic crop zone
		plate_w = min(int(self.width * 0.5), 160)
		plate_h = max(22, int(self.height * 0.16))
		px = x_int + (self.width - plate_w) // 2
		py = y + int(self.height * 0.88) - plate_h
		draw_plate(frame, px, py, px + plate_w, py + plate_h, self.plate)

	def step(self):
		self.x += self.direction * self.speed
		if self.direction > 0 and self.x > FRAME_WIDTH:
			self.x = -self.width
		elif self.direction < 0 and self.x + self.width < 0:
			self.x = FRAME_WIDTH


def build_frame(cars, background=None):
	if background is not None:
		frame = background.copy()
	else:
		frame = np.zeros((FRAME_HEIGHT, FRAME_WIDTH, 3), dtype=np.uint8)
		frame[:] = (108, 118, 128)  # sky
		cv2.rectangle(
			frame, (0, GROUND_Y), (FRAME_WIDTH, FRAME_HEIGHT), (78, 88, 98), -1
		)

		for lane_x in (160, 320, 480):
			cv2.line(
				frame,
				(lane_x, GROUND_Y),
				(lane_x, FRAME_HEIGHT),
				(120, 128, 134),
				2,
			)

	for car in cars:
		car.draw(frame)
	return frame


def main():
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--out", default=str(ROOT / "videos" / "plates.mp4"))
	parser.add_argument("--seconds", type=int, default=8)
	parser.add_argument("--cars", type=int, default=1)
	parser.add_argument("--fps", type=int, default=FPS)
	parser.add_argument("--seed", type=int, default=42)
	args = parser.parse_args()

	_require_model()

	from ultralytics import YOLO

	model = YOLO(str(MODEL_PATH))
	templates = load_or_extract_templates(model, max(args.cars, 1))
	background = find_background(model)
	# the first extracted template is the most reliably detected car
	primary = templates[0]

	rng = random.Random(args.seed)
	cars = []
	for i in range(args.cars):
		if i == 0:
			# primary car: large and low so its plate is readable and detected
			lane_y = 470
			target_width = 260
		else:
			# decorative cars: smaller, higher in frame (less reliable detection)
			lane_y = rng.randint(350, 420)
			target_width = rng.randint(100, 140)
		speed = rng.choice([0.8, 1.0, 1.4, 1.8])
		cars.append(
			Car(primary, PLATES[i % len(PLATES)], lane_y, target_width, speed, rng)
		)

	out_path = Path(args.out)
	out_path.parent.mkdir(parents=True, exist_ok=True)
	writer = cv2.VideoWriter(
		str(out_path),
		cv2.VideoWriter_fourcc(*"mp4v"),
		args.fps,
		(FRAME_WIDTH, FRAME_HEIGHT),
	)

	total_frames = args.seconds * args.fps
	for _ in range(total_frames):
		for car in cars:
			car.step()
		writer.write(build_frame(cars, background))

	writer.release()
	print(
		f"wrote {out_path} ({total_frames} frames @ {args.fps}fps, "
		f"background={'real' if background is not None else 'synthetic'})"
	)


if __name__ == "__main__":
	main()
