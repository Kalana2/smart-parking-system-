import sys
from pathlib import Path

import pytest


SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.append(str(SRC_DIR))

from config import load_config, parse_camera_urls


def test_defaults_are_the_accuracy_settings():
	config = load_config()
	assert (config.confirm_frames, config.smooth_frames, config.max_m_per_px) == (3, 5, 0.25)
	assert config.camera_urls == {"cam_01": "http://detection-service:8001"}


def test_camera_urls_must_be_http_and_named():
	assert parse_camera_urls("a=http://x:1/, b=https://y") == {"a": "http://x:1", "b": "https://y"}
	for bad in ("", "a", "a=ftp://x", "=http://x"):
		with pytest.raises(ValueError):
			parse_camera_urls(bad)


def test_bad_tuning_values_are_refused(monkeypatch):
	monkeypatch.setenv("CONFIRM_FRAMES", "0")
	with pytest.raises(ValueError):
		load_config()
