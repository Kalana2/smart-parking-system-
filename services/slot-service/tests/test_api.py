import sys
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient


SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.append(str(SRC_DIR))
sys.path.append(str(Path(__file__).resolve().parent))

import main

CAM = {
	"image_points": [[0, 0], [100, 0], [100, 100], [0, 100], [60, 30], [30, 70]],
	"map_points": [[0, 0], [10, 0], [10, 10], [0, 10], [6, 3], [3, 7]],
}
SLOT = {"slot_id": "A1", "polygon": [[0, 0], [10, 0], [10, 10], [0, 10]], "label": "bay"}


class Publisher:
	def __init__(self):
		self.sent = []

	def publish(self, event):
		self.sent.append(event)


@pytest.fixture
def api(tmp_path, monkeypatch):
	config = SimpleNamespace(
		map_path=str(tmp_path / "map.json"),
		learner_path=str(tmp_path / "learner.json"),
		state_path=str(tmp_path / "state.json"),
		camera_urls={"cam": "http://camera:8001"},
		camera_timeout_sec=10,
		park_min_sec=180,
		vacancy_sec=60,
		min_visits=3,
		confirm_frames=1,
		smooth_frames=1,
		max_m_per_px=0.25,
		outbox_path=str(tmp_path / "outbox.json"),
	)
	publisher = Publisher()
	app = main.create_app(config, publisher, start_consumer=False)
	jpeg = cv2.imencode(".jpg", np.full((100, 100, 3), 200, np.uint8))[1].tobytes()
	monkeypatch.setattr(main.httpx, "get", lambda url, **kw: SimpleNamespace(status_code=200, content=jpeg))
	return SimpleNamespace(client=TestClient(app), publisher=publisher, app=app)


def test_calibrate_a_camera_and_draw_slots(api):
	assert api.client.put("/api/map/cameras/cam", json=CAM).json()["error_m"] < 0.01
	assert api.client.put("/api/map/slots", json={"slots": [SLOT]}).status_code == 200
	lot = api.client.get("/api/map").json()
	assert [c["camera_id"] for c in lot["cameras"]] == ["cam"]
	assert lot["slots"][0]["label"] == "bay"
	assert lot["bounds"] == [-2.0, -2.0, 12.0, 12.0]
	assert lot["configured_cameras"] == ["cam"]


def test_bad_input_is_a_422_not_a_crash(api):
	assert api.client.put("/api/map/cameras/cam", json={**CAM, "map_points": CAM["map_points"][:5]}).status_code == 422
	assert api.client.put("/api/map/cameras/bad id!", json=CAM).status_code == 422
	assert api.client.put("/api/map/slots", json={"slots": "nope"}).status_code == 422
	assert api.client.put("/api/map/slots", json={"slots": [5]}).status_code == 422
	assert api.client.put("/api/map/cameras/cam", json=["x"]).status_code == 422


def test_removing_an_occupied_slot_queues_free_without_blocking_the_request(api):
	api.client.put("/api/map/cameras/cam", json=CAM)
	api.client.put("/api/map/slots", json={"slots": [SLOT]})
	api.app.state.manager.process_vehicles([{"track_id": 4, "class": "car", "bbox": [45, 40, 55, 50]}], "cam")
	api.client.put("/api/map/slots", json={"slots": []})
	assert api.publisher.sent == []  # the request did not publish; the background sender does
	api.app.state.outbox.flush(api.publisher.publish)
	assert [(e["slot_id"], e["status"], e["track_id"]) for e in api.publisher.sent] == [("A1", "occupied", 4), ("A1", "free", 4)]


def test_deleting_a_camera_queues_free_for_its_slots(api):
	api.client.put("/api/map/cameras/cam", json=CAM)
	api.client.put("/api/map/slots", json={"slots": [SLOT]})
	api.app.state.manager.process_vehicles([{"track_id": 4, "class": "car", "bbox": [45, 40, 55, 50]}], "cam")
	assert api.client.delete("/api/map/cameras/cam").status_code == 200
	api.app.state.outbox.flush(api.publisher.publish)
	assert [(e["slot_id"], e["status"]) for e in api.publisher.sent] == [("A1", "occupied"), ("A1", "free")]


def test_background_and_camera_snapshot_only_for_configured_cameras(api):
	api.client.put("/api/map/cameras/cam", json=CAM)
	assert api.client.get("/api/map/background.png").headers["content-type"] == "image/png"
	assert api.client.get("/api/map/cameras/cam/snapshot").status_code == 200
	assert api.client.get("/api/map/cameras/elsewhere/snapshot").status_code == 404


def test_suggestion_can_be_accepted_or_rejected(api):
	learner = api.app.state.learner
	for visit in range(3):  # three different cars on three different days
		start = (visit + 1) * 86400
		for t in range(start, start + 300, 10):
			learner.observe([(20, 30, f"cam:{visit}")], t)
		learner.observe([], start + 400)
	[suggestion] = api.client.get("/api/map/suggestions").json()["suggestions"]
	accepted = api.client.post(f"/api/map/suggestions/{suggestion['id']}/accept", json={"slot_id": "L1"})
	assert accepted.status_code == 200
	assert [s["slot_id"] for s in api.client.get("/api/map").json()["slots"]] == ["L1"]
	assert api.client.post("/api/map/suggestions/nothing/reject").status_code == 404


def test_map_page_is_served(api):
	assert api.client.get("/map").status_code == 200


def test_calibration_reports_per_point_errors_and_keeps_picture_size_and_lens(api):
	import scene

	camera = scene.make(k1=-0.12)
	body = {"image_points": camera.image_points, "map_points": camera.map_points, "image_width": 640, "image_height": 360}
	saved = api.client.put("/api/map/cameras/cam", json=body).json()
	assert len(saved["point_errors_m"]) == len(camera.image_points)
	assert saved["distortion"] != 0
	stored = api.client.get("/api/map").json()["cameras"][0]
	assert (stored["image_width"], stored["distortion"]) == (640, saved["distortion"])


def test_background_resizes_a_picture_taken_at_another_size(api, monkeypatch):
	import scene

	camera = scene.make()
	body = {"image_points": camera.image_points, "map_points": camera.map_points, "image_width": 640, "image_height": 360}
	api.client.put("/api/map/cameras/cam", json=body)
	small = cv2.imencode(".jpg", np.full((90, 160, 3), 200, np.uint8))[1].tobytes()  # a quarter-size snapshot
	monkeypatch.setattr(main.httpx, "get", lambda url, **kw: SimpleNamespace(status_code=200, content=small))
	assert api.client.get("/api/map/background.png").status_code == 200


TRIANGLE = [[0, 0], [5, 0], [5, 5]]


def test_a_far_off_corner_is_refused_and_the_map_stays_readable(api):
	api.client.put("/api/map/cameras/cam", json=CAM)
	api.client.put("/api/map/slots", json={"slots": [SLOT]})
	wide = {"slot_id": "W", "polygon": [[0, 0], [500, 0], [500, 5], [0, 5]]}
	assert api.client.put("/api/map/slots", json={"slots": [SLOT, wide]}).status_code == 422
	assert api.client.get("/api/map").status_code == 200
	assert [s["slot_id"] for s in api.client.get("/api/map").json()["slots"]] == ["A1"]
	far = {**CAM, "map_points": [[x * 40, y * 40] for x, y in CAM["map_points"]]}
	assert api.client.put("/api/map/cameras/cam", json=far).status_code == 422
	assert api.client.get("/api/map").status_code == 200


def test_text_that_cannot_be_stored_is_a_422(api):
	raw = r'{"slots": [{"slot_id": "A1", "label": "\ud800", "polygon": [[0, 0], [5, 0], [5, 5]]}]}'  # JSON escape of a lone surrogate
	resp = api.client.put("/api/map/slots", content=raw, headers={"Content-Type": "application/json"})
	assert resp.status_code == 422
	assert api.client.get("/api/map").status_code == 200


def test_bad_bodies_are_a_422_that_can_be_sent(api):
	for raw in ("[NaN]", "NaN", '"\\ud800"', '{"slots": NaN}', "null"):
		for url, method in (("/api/map/slots", api.client.put), ("/api/map/cameras/cam", api.client.put)):
			resp = method(url, content=raw, headers={"Content-Type": "application/json"})
			assert resp.status_code == 422, (raw, url, resp.status_code)


def test_numbers_too_big_or_picture_sizes_that_make_no_sense_are_a_422(api):
	for key, value in (("image_width", 1e999), ("image_width", 10**400), ("distortion", 10**400)):
		body = {**CAM, "image_width": 640, "image_height": 360, key: value}
		resp = api.client.put("/api/map/cameras/cam", content=__import__("json").dumps(body), headers={"Content-Type": "application/json"})
		assert resp.status_code == 422, (key, resp.status_code)
	for width, height in ((-5, 100), (100000, 100000), (640, 0), (0, 360)):
		resp = api.client.put("/api/map/cameras/cam", json={**CAM, "image_width": width, "image_height": height})
		assert resp.status_code == 422, (width, height)
	assert api.client.get("/api/map").json()["cameras"] == []
