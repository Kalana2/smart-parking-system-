import json
import time
import uuid
from datetime import datetime

import pika
from jsonschema import Draft202012Validator

from gap_analyzer import find_gaps
from stability import GapTracker

VEHICLE_CLASSES = {"car", "motorcycle", "bus", "truck", "bicycle"}


class Consumer:
	def __init__(self, config, publisher, on_change=None):
		self.config = config
		self.publisher = publisher
		self.on_change = on_change
		self._trackers = {}  # camera_id -> GapTracker
		self._unsent = []
		self.validator = self._load_schema(config.consume_schema_path)
		self.connection = None
		self.channel = None
		self._should_stop = False

	def _load_schema(self, schema_path):
		with open(schema_path, "r", encoding="utf-8") as handle:
			schema = json.load(handle)
		return Draft202012Validator(schema)

	def connect(self):
		credentials = pika.PlainCredentials(self.config.rabbitmq_user, self.config.rabbitmq_password)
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
		self.channel.basic_consume(queue=queue_name, on_message_callback=self._callback, auto_ack=True)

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

	def _callback(self, ch, method, properties, body):
		try:
			payload = json.loads(body.decode("utf-8"))
			self._validate(payload)
			self.process(payload)
		except Exception as exc:
			print(f"[consumer] processing failed: {exc}")

	def process(self, payload):
		camera_id = payload["camera_id"]
		tracker = self._trackers.get(camera_id)
		if tracker is None:
			tracker = self._trackers[camera_id] = GapTracker(
				self.config.stable_sec, self.config.missing_sec, self.config.match_tolerance_px
			)
		now = datetime.fromisoformat(payload["timestamp"])
		boxes = [v["bbox"] for v in payload["vehicles"] if v["class"] in VEHICLE_CLASSES]

		for change in tracker.update(find_gaps(boxes), now):
			self._unsent.append(
				{
					**change,
					"event_id": str(uuid.uuid4()),
					"timestamp": payload["timestamp"],
					"camera_id": camera_id,
					"stable_since": change["stable_since"].isoformat().replace("+00:00", "Z"),
				}
			)
		self._flush()

	def _flush(self):
		"""Publish in order; whatever fails is retried with the next frame."""
		while self._unsent:
			try:
				self.publisher.publish(self._unsent[0])
			except Exception as exc:
				print(f"[consumer] publish failed: {exc}")
				return
			event = self._unsent.pop(0)
			if self.on_change:
				self.on_change(event)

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
