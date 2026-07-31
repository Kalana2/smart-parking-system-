import os

import numpy as np
import pytest

from ocr import OcrEngine


class _Config:
	ocr_language = "en"
	ocr_min_confidence = 0.3


def _render_plate(text, width=240, height=80):
	"""Render a synthetic plate image with readable text (RGB array)."""
	try:
		from PIL import Image, ImageDraw, ImageFont
	except ImportError:
		pytest.skip("Pillow not installed")

	img = Image.new("RGB", (width, height), "white")
	draw = ImageDraw.Draw(img)
	font = None
	try:
		font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 48)
	except Exception:
		font = ImageFont.load_default()
	bbox = draw.textbbox((0, 0), text, font=font)
	tw = bbox[2] - bbox[0]
	th = bbox[3] - bbox[1]
	draw.text(
		((width - tw) / 2 - bbox[0], (height - th) / 2 - bbox[1]),
		text,
		fill="black",
		font=font,
	)
	return np.array(img)


@pytest.mark.skipif(
	os.environ.get("ANPR_RUN_OCR_TESTS") != "1",
	reason="downloads EasyOCR models; set ANPR_RUN_OCR_TESTS=1 to run",
)
@pytest.mark.parametrize("plate", ["ABC123", "KL7 4451", "XYZ-9876"])
def test_ocr_reads_synthetic_plate(plate):
	engine = OcrEngine(_Config())
	text, confidence = engine.read(_render_plate(plate))
	assert text is not None
	assert confidence >= 0.3
	assert set(text) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
