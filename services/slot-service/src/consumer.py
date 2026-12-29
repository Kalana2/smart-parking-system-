import json
import time
from datetime import datetime

import pika
from jsonschema import Draft202012Validator

from outbox import Outbox

EARLIEST = 946684800  # 2000-01-01: no camera frame is older
MAX_AHEAD_SEC = 300  # clocks may drift this far; a frame dated further ahead would outrank every real one after it


class Consumer:
	def __init__(self, config, slot_manager, publisher, learner, outbox=None):
		self.config = config
		self.slot_manager = slot_manager
		self.publisher = publisher
		self.learner = learner
		self.validators = {
			config.rabbitmq_consume_key: self._load_schema(config.consume_schema_path),
			config.rabbitmq_plate_key: self._load_schema(config.plate_schema_path),
		}
		self.outbox = outbox or Outbox()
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
		for key in self.validators:
			self.channel.queue_bind(
				exchange=self.config.rabbitmq_exchange, queue=queue_name, routing_key=key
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

	def _callback(self, ch, method, properties, body):
		try:
			payload = json.loads(body.decode("utf-8"))
			errors = sorted(self.validators[method.routing_key].iter_errors(payload), key=lambda e: e.path)
			if errors:
				raise ValueError("; ".join(err.message for err in errors))
			self.handle(method.routing_key, payload)
		except Exception as exc:
			print(f"[consumer] processing failed: {exc}")

	def handle(self, routing_key, payload):
		camera_id = payload["camera_id"]
		if routing_key == self.config.rabbitmq_plate_key:
			# A plate only labels a vehicle; it never changes a slot, so a misread cannot free one.
			self.slot_manager.note_plate(camera_id, payload["track_id"], payload["plate_text"])
			return
		now = datetime.fromisoformat(payload["timestamp"]).timestamp()
		if not EARLIEST <= now <= time.time() + MAX_AHEAD_SEC:
			raise ValueError("frame time out of range")
		changes = self.slot_manager.process_vehicles(payload["vehicles"], camera_id, now)
		# the manager has already queued `changes` in the outbox, before anything below could fail
		try:
			self.learner.observe(self.slot_manager.outside_slots(camera_id), now)
			for change in changes:
				self.learner.slot_used(change["slot_id"], now)  # in use until the moment it emptied, too
		except Exception as exc:
			print(f"[consumer] learner failed (slot events are unaffected): {exc}")
		self.flush()

	def flush(self):
		self.outbox.flush(self.publisher.publish)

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
