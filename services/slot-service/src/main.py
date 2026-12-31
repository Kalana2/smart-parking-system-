import os
import threading
import time

import cv2
import httpx
import numpy as np
from fastapi import FastAPI, HTTPException, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from shapely import Polygon

from background import map_bounds, pixels_per_metre, render_background
from config import load_config
from consumer import Consumer
from mapping import CameraMap
from outbox import Outbox
from publisher import Publisher
from slot_learner import SlotLearner
from slot_manager import SlotManager

CAMERA_FIELDS = ("camera_id", "image_points", "map_points", "ground_point", "image_width", "image_height", "distortion")
INPUT_ERRORS = (ValueError, TypeError, KeyError, AttributeError, OverflowError)


class AppState:
	def __init__(self):
		self.ready_event = threading.Event()
		self.stop_event = threading.Event()
		self.last_error = None
		self.consumer = None


def _consumer_loop(state, consumer):
	state.consumer = consumer
	try:
		state.ready_event.set()
		consumer.run()
	except Exception as exc:
		state.last_error = str(exc)
	finally:
		consumer.close()


def maybe_snapshot(outbox, publisher, manager, last, now, interval):
	"""Publish a slot.snapshot.v1 if none went out for `interval` seconds; return when the last one went out.

	Not while changes still wait in the outbox: they would follow it anyway, and while the broker is down snapshots
	must not pile up. A failed snapshot is simply tried again on the next call."""
	if outbox.pending() or (last is not None and now - last < interval):
		return last
	try:
		publisher.publish_snapshot(manager.snapshot())
	except ValueError as exc:  # invalid: it will be just as invalid in a second, so wait a whole interval
		print(f"[slots] snapshot is invalid, next try in {interval:g} s: {str(exc)[:200]}")
		return now
	except Exception as exc:
		print(f"[slots] snapshot not sent, will retry: {str(exc)[:200]}")
		return last
	return now


def _flush_loop(state, outbox, publisher, manager, snapshot_interval):
	"""Sends events the API queued (a deleted slot or camera), even while no camera frames arrive, and the periodic
	snapshot that lets a reader that started later know every slot."""
	# Not at once: if the saved state is lost every slot starts free, and saying so would end the stays of cars still parked.
	last_snapshot = time.monotonic()
	while not state.stop_event.is_set():
		outbox.flush(publisher.publish)
		last_snapshot = maybe_snapshot(outbox, publisher, manager, last_snapshot, time.monotonic(), snapshot_interval)
		state.stop_event.wait(1.0)


def create_app(config, publisher, start_consumer=True):
	app = FastAPI(title="Slot Service", version="2.0")
	state = AppState()
	outbox = Outbox(path=config.outbox_path)
	manager = SlotManager(
		config.map_path,
		config.camera_timeout_sec,
		config.confirm_frames,
		config.smooth_frames,
		config.max_m_per_px,
		config.state_path,
		outbox,
	)
	learner = SlotLearner(config.learner_path, config.park_min_sec, config.vacancy_sec, config.min_visits)
	app.state.manager, app.state.learner, app.state.outbox = manager, learner, outbox

	@app.exception_handler(RequestValidationError)
	async def bad_body(request, exc):
		# The default answer echoes the input back, which cannot be sent if it holds NaN or a lone surrogate.
		return JSONResponse({"detail": "the request body is not valid"}, status_code=422)

	def invalid(exc):
		return HTTPException(status_code=422, detail=str(exc))

	def lot():
		current = manager.get_map()
		return {**current, "bounds": map_bounds(current), "configured_cameras": list(config.camera_urls)}

	@app.on_event("startup")
	def on_startup():
		if start_consumer:
			consumer = Consumer(config, manager, publisher, learner, outbox)
			threading.Thread(target=_consumer_loop, args=(state, consumer), daemon=True).start()
			threading.Thread(
				target=_flush_loop,
				args=(state, outbox, publisher, manager, config.snapshot_interval_sec),
				daemon=True,
			).start()

	@app.on_event("shutdown")
	def on_shutdown():
		state.stop_event.set()
		learner.flush()
		outbox.flush(publisher.publish)  # a last try; whatever is left is saved and sent after the restart
		if state.consumer:
			state.consumer.close()

	@app.get("/healthz")
	def healthz():
		payload = {"status": "ok"}
		if state.last_error:
			payload["error"] = state.last_error
		return payload

	@app.get("/readyz")
	def readyz(response: Response):
		if state.ready_event.is_set():
			return {"status": "ready"}
		response.status_code = 503
		return {"status": "starting"}

	@app.get("/api/map")
	def get_map():
		try:
			return lot()
		except ValueError as exc:
			raise invalid(exc) from exc

	@app.put("/api/map/cameras/{camera_id}")
	def put_camera(camera_id: str, data: dict):
		try:
			return manager.set_camera(
				camera_id,
				data["image_points"],
				data["map_points"],
				data.get("ground_point", "bottom"),
				data.get("image_width", 0),
				data.get("image_height", 0),
				data.get("distortion"),
			)
		except INPUT_ERRORS as exc:
			raise invalid(exc) from exc

	@app.delete("/api/map/cameras/{camera_id}")
	def delete_camera(camera_id: str):
		manager.delete_camera(camera_id)
		return {"status": "ok"}

	@app.put("/api/map/slots")
	def put_slots(data: dict):
		try:
			manager.set_slots(data["slots"])
		except INPUT_ERRORS as exc:
			raise invalid(exc) from exc
		return lot()

	@app.get("/api/map/live")
	def live():
		return manager.live()

	@app.get("/api/map/suggestions")
	def suggestions():
		now = time.time()
		existing = {s["slot_id"]: Polygon(s["polygon"]) for s in manager.get_map()["slots"]}
		return {
			"suggestions": learner.suggestions(existing, now),
			"unused_slots": learner.unused(list(existing), now, [x["slot_id"] for x in manager.get_states() if x["status"] == "occupied"]),
		}

	@app.post("/api/map/suggestions/{suggestion_id}/accept")
	def accept(suggestion_id: str, data: dict):
		existing = {s["slot_id"]: Polygon(s["polygon"]) for s in manager.get_map()["slots"]}
		found = next((s for s in learner.suggestions(existing, time.time()) if s["id"] == suggestion_id), None)
		if found is None:
			raise HTTPException(status_code=404, detail="suggestion no longer exists")
		try:
			manager.add_slot({"slot_id": data["slot_id"], "label": data.get("label", ""), "polygon": data.get("polygon", found["polygon"])})
		except INPUT_ERRORS as exc:
			raise invalid(exc) from exc
		return lot()

	@app.post("/api/map/suggestions/{suggestion_id}/reject")
	def reject(suggestion_id: str):
		if not learner.reject(suggestion_id):
			raise HTTPException(status_code=404, detail="suggestion no longer exists")
		return {"status": "ok"}

	def fetch_picture(camera_id):
		"""The camera's current clean picture, or None. Only cameras named in CAMERA_URLS are ever contacted."""
		base_url = config.camera_urls.get(camera_id)
		if base_url is None:
			return None
		try:
			resp = httpx.get(f"{base_url}/snapshot", timeout=3.0)
		except httpx.HTTPError:
			return None
		return resp.content if resp.status_code == 200 else None

	@app.get("/api/map/cameras/{camera_id}/snapshot")
	def camera_snapshot(camera_id: str):
		jpeg = fetch_picture(camera_id)
		if jpeg is None:
			raise HTTPException(status_code=404, detail="no picture from this camera")
		return Response(content=jpeg, media_type="image/jpeg")

	@app.get("/api/map/background.png")
	def background():
		current = manager.get_map()
		try:
			bounds = map_bounds(current)
		except ValueError as exc:
			raise invalid(exc) from exc
		layers = []
		for entry in current["cameras"]:
			jpeg = fetch_picture(entry["camera_id"])  # outside any lock; a dead camera just leaves a blank patch
			picture = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR) if jpeg else None
			if picture is None:
				continue
			camera = CameraMap(**{k: entry[k] for k in CAMERA_FIELDS})
			size = (camera.image_width, camera.image_height)
			if all(size) and picture.shape[1::-1] != size:
				picture = cv2.resize(picture, size)  # the calibration was clicked at this size
			layers.append((camera, picture))
		image, _ = render_background(layers, bounds, pixels_per_metre(bounds), config.max_m_per_px)
		return Response(content=cv2.imencode(".png", image)[1].tobytes(), media_type="image/png")

	@app.get("/map", response_class=HTMLResponse)
	def map_page():
		path = os.path.join(os.path.dirname(__file__), "..", "static", "map.html")
		try:
			with open(path, "r", encoding="utf-8") as handle:
				return handle.read()
		except FileNotFoundError:
			return HTMLResponse(content="<h1>Map page not found</h1>", status_code=404)

	return app


def build_app():
	"""Entry point for uvicorn --factory."""
	config = load_config()
	return create_app(config, Publisher(config))


if __name__ == "__main__":
	import uvicorn

	uvicorn.run(build_app(), host="0.0.0.0", port=load_config().port)
