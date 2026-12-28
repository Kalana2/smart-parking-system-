import threading
from collections import deque

from fastapi import FastAPI, Query, Response

from config import load_config
from consumer import Consumer
from publisher import Publisher


class AppState:
	def __init__(self):
		self.ready_event = threading.Event()
		self.stop_event = threading.Event()
		self.last_error = None
		self.consumer = None
		self.recent_changes = deque(maxlen=50)

	def record_change(self, payload):
		self.recent_changes.appendleft(payload)


def _consumer_loop(state, config, publisher):
	consumer = Consumer(config, publisher, on_change=state.record_change)
	state.consumer = consumer

	try:
		state.ready_event.set()
		consumer.run()
	except Exception as exc:
		state.last_error = str(exc)
	finally:
		consumer.close()


app = FastAPI(title="Dynamic Slot Service", version="1.0")
state = AppState()
config = load_config()
publisher = Publisher(config)


@app.on_event("startup")
def on_startup():
	worker = threading.Thread(
		target=_consumer_loop, args=(state, config, publisher), daemon=True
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


@app.get("/api/dynamic-slots/latest")
def latest_changes(limit: int = Query(10, ge=1, le=50)):
	return {"changes": list(state.recent_changes)[:limit]}


if __name__ == "__main__":
	import uvicorn

	uvicorn.run(app, host="0.0.0.0", port=config.port)
