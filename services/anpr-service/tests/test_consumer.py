from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

import consumer as consumer_module
from config import parse_camera_urls

SCHEMA = Path(__file__).resolve().parents[3] / "shared" / "events" / "vehicle.detected.v1.json"


@pytest.fixture
def anpr(monkeypatch):
	monkeypatch.setattr(consumer_module, "PlateDetector", lambda config: None)
	monkeypatch.setattr(consumer_module, "OcrEngine", lambda config: None)
	requests = []

	def fake_get(url, params, timeout):
		requests.append((url, params))
		ok = params["frame_id"] == 7
		jpeg = cv2.imencode(".jpg", np.zeros((8, 8, 3), np.uint8))[1].tobytes()
		return SimpleNamespace(status_code=200 if ok else 404, content=jpeg)

	monkeypatch.setattr(consumer_module.httpx, "get", fake_get)
	config = SimpleNamespace(
		consume_schema_path=str(SCHEMA),
		ocr_interval_sec=3.0,
		snapshot_timeout_sec=1.0,
		camera_urls={"cam_01": "http://one:8001", "cam_02": "http://two:8001"},
	)
	return SimpleNamespace(consumer=consumer_module.Consumer(config, None), requests=requests)


def test_fetches_the_exact_frame_from_the_right_camera(anpr):
	assert anpr.consumer._fetch_frame("cam_02", 7).shape == (8, 8, 3)
	assert anpr.requests == [("http://two:8001/snapshot", {"frame_id": 7})]


def test_missing_frame_or_unknown_camera_gives_nothing(anpr):
	assert anpr.consumer._fetch_frame("cam_01", 8) is None
	assert anpr.consumer._fetch_frame("cam_99", 7) is None
	assert len(anpr.requests) == 1  # the unknown camera was never guessed


def test_parse_camera_urls():
	assert parse_camera_urls("a=http://x:1/, b=https://y") == {"a": "http://x:1", "b": "https://y"}
	for bad in ("", "a", "a=ftp://x", "=http://x"):
		with pytest.raises(ValueError):
			parse_camera_urls(bad)
