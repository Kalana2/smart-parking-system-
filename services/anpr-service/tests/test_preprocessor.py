import numpy as np
import pytest

from preprocessor import clamp_bbox, crop, prepare_for_ocr


def _frame(width=640, height=480):
	return np.zeros((height, width, 3), dtype=np.uint8)


def test_clamp_bbox_clips_out_of_bounds():
	frame = _frame(640, 480)
	result = clamp_bbox([-10, -20, 700, 500], *frame.shape[:2][::-1])
	assert result == [0.0, 0.0, 640.0, 480.0]


def test_clamp_bbox_swaps_inverted_coords():
	frame = _frame(640, 480)
	result = clamp_bbox([100, 100, 50, 50], *frame.shape[:2][::-1])
	assert result == [50.0, 50.0, 100.0, 100.0]


def test_crop_returns_region():
	frame = _frame(640, 480)
	frame[10:20, 30:40] = 255
	cropped = crop(frame, [30, 10, 40, 20])
	assert cropped is not None
	assert cropped.shape == (10, 10, 3)
	assert cropped[0, 0, 0] == 255


def test_crop_rejects_tiny_region():
	frame = _frame(640, 480)
	assert crop(frame, [10, 10, 14, 14], min_size=8) is None


def test_crop_rejects_empty():
	frame = _frame(640, 480)
	assert crop(frame, [10, 10, 10, 20]) is None


def test_prepare_for_ocr_upscales_small_crop():
	crop_img = np.zeros((10, 20, 3), dtype=np.uint8)
	prepared = prepare_for_ocr(crop_img, min_width=128)
	assert prepared.shape[1] >= 128
	assert prepared.ndim == 3


def test_prepare_for_ocr_caps_width():
	crop_img = np.zeros((100, 800, 3), dtype=np.uint8)
	prepared = prepare_for_ocr(crop_img, max_width=640)
	assert prepared.shape[1] <= 640
