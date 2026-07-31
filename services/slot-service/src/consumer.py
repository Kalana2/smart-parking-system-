import json
import time

import pika
from jsonschema import Draft202012Validator


class Consumer:
	def __init__(self, config, slot_manager, publisher):
		self.config = config
		self.slot_manager = slot_manager
		self.publisher = publisher
		self.validator = self._load_schema(config.consume_schema_path)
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

	def _callback(self, ch, method, properties, body):
		try:
			payload = json.loads(body.decode("utf-8"))
			self._validate(payload)

			camera_id = payload.get("camera_id", self.config.camera_id)
			vehicles = payload.get("vehicles", [])

			changes = self.slot_manager.process_vehicles(vehicles, camera_id)

			for change in changes:
				try:
					self.publisher.publish(change)
				except Exception as exc:
					print(f"[consumer] publish failed: {exc}")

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
