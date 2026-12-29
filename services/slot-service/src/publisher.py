import json
import threading
import time
import uuid

import pika
from jsonschema import Draft202012Validator


class Publisher:
	def __init__(self, config):
		self.config = config
		self.validator = self._load_schema(config.publish_schema_path)
		self.snapshot_validator = self._load_schema(config.snapshot_schema_path)
		self.connection = None
		self.channel = None
		self._lock = threading.Lock()  # the consumer thread and the API both publish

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

	def close(self):
		if self.channel and self.channel.is_open:
			self.channel.close()
		if self.connection and self.connection.is_open:
			self.connection.close()

	def _validate(self, payload, validator):
		errors = sorted(validator.iter_errors(payload), key=lambda e: e.path)
		if errors:
			message = "; ".join(err.message for err in errors)
			raise ValueError(f"Event schema validation failed: {message}")

	def publish(self, payload):
		with self._lock:
			self._publish(payload, self.validator, self.config.rabbitmq_publish_key)

	def publish_snapshot(self, payload):
		# One try only: the next one is due soon anyway, and retrying here would hold the lock the slot events need.
		with self._lock:
			self._publish(payload, self.snapshot_validator, self.config.rabbitmq_snapshot_key, retries=0)

	def _publish(self, payload, validator, routing_key, retries=None):
		retries = self.config.rabbitmq_retry_max if retries is None else retries
		payload["event_id"] = str(uuid.uuid4())
		self._validate(payload, validator)
		body = json.dumps(payload).encode("utf-8")
		properties = pika.BasicProperties(
			content_type="application/json",
			delivery_mode=2,
		)
		attempt = 0
		while True:
			try:
				if not self.connection or self.connection.is_closed:
					self.connect()
				self.channel.basic_publish(
					exchange=self.config.rabbitmq_exchange,
					routing_key=routing_key,
					body=body,
					properties=properties,
				)
				return
			except Exception as exc:
				attempt += 1
				if attempt > retries:
					raise RuntimeError(
						"RabbitMQ publish failed after retries"
					) from exc
				delay = self.config.rabbitmq_retry_base_sec * (2 ** (attempt - 1))
				time.sleep(delay)
