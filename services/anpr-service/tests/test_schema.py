import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

SCHEMA_PATH = (
	Path(__file__).resolve().parents[3]
	/ "shared"
	/ "events"
	/ "plate.detected.v1.json"
)


@pytest.fixture(scope="module")
def validator():
	with open(SCHEMA_PATH, "r", encoding="utf-8") as handle:
		return Draft202012Validator(json.load(handle))


def _valid_payload():
	return {
		"event_id": "4c1a1a1a-1a1a-4a1a-8a1a-1a1a1a1a1a1a",
		"timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
		"frame_id": 42,
		"camera_id": "cam_overhead",
		"track_id": 7,
		"bbox": [10, 20, 60, 40],
		"plate_text": "ABC123",
		"confidence": 0.91,
	}


def test_valid_payload(validator):
	assert validator.is_valid(_valid_payload())


def test_missing_required_fields(validator):
	for field in ("plate_text", "track_id", "bbox", "event_id"):
		payload = _valid_payload()
		del payload[field]
		assert not validator.is_valid(payload), field


def test_rejects_empty_plate_text(validator):
	payload = _valid_payload()
	payload["plate_text"] = ""
	assert not validator.is_valid(payload)


def test_rejects_confidence_out_of_range(validator):
	payload = _valid_payload()
	payload["confidence"] = 1.5
	assert not validator.is_valid(payload)


def test_rejects_additional_properties(validator):
	payload = _valid_payload()
	payload["unknown_field"] = True
	assert not validator.is_valid(payload)


def test_optional_fields_accepted(validator):
	payload = _valid_payload()
	payload["vehicle_bbox"] = [0, 0, 100, 200]
	payload["ocr_engine"] = "easyocr"
	payload["is_verified"] = True
	assert validator.is_valid(payload)
