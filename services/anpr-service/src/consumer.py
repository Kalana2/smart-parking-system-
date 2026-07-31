import json
import time
from collections import OrderedDict
from datetime import datetime, timezone

import cv2
import httpx
import numpy as np
import pika
from jsonschema import Draft202012Validator

from dedup import OcrDedup
from ocr import OcrEngine
from plate_detector import PlateDetector
from preprocessor import crop, prepare_for_ocr


def _utc_now():
	return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class Consumer:
	def __init__(self, config, publisher, on_plate=None):
		self.config = config
		self.publisher = publisher
		self.on_plate = on_plate
		self.validator = self._load_schema(config.consume_schema_path)
		self.plate_detector = PlateDetector(config)
		self.ocr = OcrEngine(config)
		self.dedup = OcrDedup(config.ocr_interval_sec)
		self._frame_cache = OrderedDict()  # frame_id -> np.ndarray
		self._frame_cache_max = 3
		self.connection = None
		self.channel = None
		self._should_stop = False

	def _load_schema(self, schema_path):
		with open(schema_path, "r", encoding="utf-8") as handle:
			schema = json.load(handle)
		return Draft202012Validator(schema)

	def connect(self):
		credentials = pika.PlainCredentials(
			self.config.rabbitmq_user, self.config.rabbitmq_password
		)
		parameters = pika.ConnectionParameters(
			host=self.config.rabbitmq_host,
			port=self.config.rabbitmq_port,
			credentials=credentials,
			heartbeat=30,
			blocked_connection_timeout=30,
		)
		self.connection = pika.BlockingConnection(parameters)
		self.channel = self.connection.channel()
		self.channel.exchange_declare(
			exchange=self.config.rabbitmq_exchange,
			exchange_type="topic",
			durable=True,
		)
		result = self.channel.queue_declare(queue="", exclusive=True)
		queue_name = result.method.queue
		self.channel.queue_bind(
			exchange=self.config.rabbitmq_exchange,
			queue=queue_name,
			routing_key=self.config.rabbitmq_consume_key,
		)
		self.channel.basic_consume(
			queue=queue_name, on_message_callback=self._callback, auto_ack=True
		)

	def close(self):
		self._should_stop = True
		if self.channel and self.channel.is_open:
			self.channel.close()
		if self.connection and self.connection.is_open:
			self.connection.close()
		self.channel = None
		self.connection = None

	def _validate(self, payload):
		errors = sorted(self.validator.iter_errors(payload), key=lambda e: e.path)
		if errors:
			message = "; ".join(err.message for err in errors)
			raise ValueError(f"Event schema validation failed: {message}")

	def _fetch_frame(self, frame_id):
		if frame_id in self._frame_cache:
			self._frame_cache.move_to_end(frame_id)
			return self._frame_cache[frame_id]

		url = self.config.detection_service_url.rstrip("/") + "/snapshot"
		resp = httpx.get(url, timeout=self.config.snapshot_timeout_sec)
		if resp.status_code != 200:
			return None
		data = np.frombuffer(resp.content, dtype=np.uint8)
		frame = cv2.imdecode(data, cv2.IMREAD_COLOR)
		if frame is None:
			return None

		self._frame_cache[frame_id] = frame
		while len(self._frame_cache) > self._frame_cache_max:
			self._frame_cache.popitem(last=False)
		return frame

	def _process_vehicle(self, frame, camera_id, frame_id, vehicle):
		track_id = vehicle["track_id"]
		vehicle_bbox = vehicle["bbox"]

		plate_bbox = self.plate_detector.detect(frame, vehicle_bbox)
		plate_crop = crop(frame, plate_bbox)
		if plate_crop is None:
			return

		prepared = prepare_for_ocr(plate_crop)
		text, confidence = self.ocr.read(prepared)
		if text is None:
			return
		if not self.dedup.should_process(track_id, text):
			return

		payload = {
			"event_id": "",
			"timestamp": _utc_now(),
			"frame_id": frame_id,
			"camera_id": camera_id,
			"track_id": track_id,
			"bbox": [round(v, 2) for v in plate_bbox],
			"plate_text": text,
			"confidence": confidence,
			"vehicle_bbox": [round(v, 2) for v in vehicle_bbox],
			"ocr_engine": "easyocr",
			"is_verified": False,
		}

		try:
			self.publisher.publish(payload)
		except Exception as exc:
			print(f"[consumer] publish failed: {exc}")
			return

		if self.on_plate:
			self.on_plate(payload)

	def _callback(self, ch, method, properties, body):
		try:
			payload = json.loads(body.decode("utf-8"))
			self._validate(payload)

			camera_id = payload.get("camera_id", self.config.camera_id)
			frame_id = payload.get("frame_id", 0)
			vehicles = payload.get("vehicles", [])

			frame = self._fetch_frame(frame_id)
			if frame is None:
				print(
					f"[consumer] frame {frame_id} unavailable, skipping"
				)
				return

			for vehicle in vehicles:
				try:
					self._process_vehicle(frame, camera_id, frame_id, vehicle)
				except Exception as exc:
					print(f"[consumer] vehicle {vehicle.get('track_id')} failed: {exc}")

		except Exception as exc:
			print(f"[consumer] processing failed: {exc}")

	def run(self):
		while not self._should_stop:
			try:
				self.connect()
				self.channel.basic_qos(prefetch_count=1)
				self.channel.start_consuming()
			except Exception as exc:
				print(f"[consumer] connection error: {exc}")
				if self._should_stop:
					break
				time.sleep(5)
