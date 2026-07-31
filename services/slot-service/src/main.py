import os
import threading
import time
import uuid
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI, Response
from fastapi.responses import HTMLResponse

from config import load_config
from consumer import Consumer
from publisher import Publisher
from slot_manager import SlotManager


class AppState:
	def __init__(self):
		self.ready_event = threading.Event()
		self.stop_event = threading.Event()
		self.last_error = None
		self.consumer = None


def _utc_now():
	return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _consumer_loop(state, config, slot_manager, publisher):
	consumer = Consumer(config, slot_manager, publisher)
	state.consumer = consumer

	try:
		state.ready_event.set()
		consumer.run()
	except Exception as exc:
		state.last_error = str(exc)
	finally:
		consumer.close()


app = FastAPI(title="Slot Service", version="1.0")
state = AppState()
config = load_config()
slot_manager = SlotManager(
	slot_defs_path=config.slot_defs_path,
	iou_threshold=config.iou_threshold,
	camera_id=config.camera_id,
)
publisher = Publisher(config)


@app.on_event("startup")
def on_startup():
	worker = threading.Thread(
		target=_consumer_loop, args=(state, config, slot_manager, publisher), daemon=True
	)
	worker.start()


@app.on_event("shutdown")
def on_shutdown():
	state.stop_event.set()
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


@app.get("/api/slots/definitions")
def get_slot_definitions():
	return slot_manager.get_definitions()


@app.put("/api/slots/definitions")
def update_slot_definitions(data: dict):
	return slot_manager.update_definitions(data)


@app.get("/api/slots/status")
def get_slot_status():
	return {"camera_id": config.camera_id, "slots": slot_manager.get_states()}


@app.get("/api/slots/calibrate/background")
def calibrate_background():
	try:
		url = config.detection_service_url.rstrip("/") + "/snapshot"
		resp = httpx.get(url, timeout=10.0)
		if resp.status_code != 200:
			return Response(
				content="background not available", status_code=503
			)
		return Response(content=resp.content, media_type="image/jpeg")
	except Exception as exc:
		return Response(
			content=f"failed to fetch background: {exc}", status_code=503
		)


@app.get("/calibrate", response_class=HTMLResponse)
def calibrate_page():
	html_path = os.path.join(
		os.path.dirname(__file__), "..", "static", "calibrate.html"
	)
	try:
		with open(html_path, "r", encoding="utf-8") as f:
			return f.read()
	except FileNotFoundError:
		return HTMLResponse(
			content="<h1>Calibration page not found</h1>", status_code=404
		)


if __name__ == "__main__":
	import uvicorn

	uvicorn.run(app, host="0.0.0.0", port=config.port)
