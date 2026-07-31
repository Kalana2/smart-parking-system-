import cv2
import numpy as np


def clamp_bbox(bbox, frame_width, frame_height):
	x1, y1, x2, y2 = bbox
	x1 = max(0.0, min(float(x1), float(frame_width)))
	y1 = max(0.0, min(float(y1), float(frame_height)))
	x2 = max(0.0, min(float(x2), float(frame_width)))
	y2 = max(0.0, min(float(y2), float(frame_height)))
	if x2 < x1:
		x1, x2 = x2, x1
	if y2 < y1:
		y1, y2 = y2, y1
	return [x1, y1, x2, y2]


def crop(frame, bbox, min_size=8):
	frame_height, frame_width = frame.shape[:2]
	x1, y1, x2, y2 = clamp_bbox(bbox, frame_width, frame_height)
	if (x2 - x1) < min_size or (y2 - y1) < min_size:
		return None
	crop = frame[int(y1) : int(y2), int(x1) : int(x2)]
	if crop.size == 0:
		return None
	return crop


def prepare_for_ocr(crop, min_width=128, max_width=640):
	"""Upscale, grayscale, and CLAHE-enhance a plate crop for OCR."""
	img = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
	height, width = img.shape[:2]
	scale = 1.0
	if width < min_width:
		scale = min_width / width
	if width * scale > max_width:
		scale = max_width / width
	if scale != 1.0:
		img = cv2.resize(
			img,
			(int(width * scale), int(height * scale)),
			interpolation=cv2.INTER_CUBIC,
		)
	clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
	img = clahe.apply(img)
	return cv2.cvtColor(img, cv2.COLOR_GRAY2RGB)
