# Shared RabbitMQ code used by all three prototypes.

from __future__ import annotations

import json
import logging
import signal
import threading
import time
from typing import Callable, Iterable

import pika
from pika.exceptions import AMQPError

log = logging.getLogger(__name__)

# silence pika's long connection error reports; we raise MiddlewareError instead
logging.getLogger("pika").setLevel(logging.CRITICAL)

DEFAULT_HOST = "localhost"
DEFAULT_PORT = 5672


class MiddlewareError(Exception):
    pass


# --- Helpers ---


def parse_endpoint(endpoint: str) -> tuple[str, int]:
    if endpoint is None or not str(endpoint).strip():
        raise ValueError("endpoint must not be empty (expected host:port)")
    endpoint = str(endpoint).strip()

    if endpoint.startswith("amqp://"):
        endpoint = endpoint[len("amqp://") :]

    if ":" in endpoint:
        host, _colon, port_text = endpoint.rpartition(":")
        if not host:
            host = DEFAULT_HOST
    else:
        host = DEFAULT_HOST
        port_text = endpoint

    try:
        port = int(port_text)
    except ValueError:
        raise ValueError(f"invalid port in endpoint '{endpoint}'") from None
    if port < 1 or port > 65535:
        raise ValueError(f"port {port} out of range (1-65535)")

    return host, port


def encode(payload: dict) -> bytes:
    json_text = json.dumps(payload, separators=(",", ":"))
    return json_text.encode("utf-8")


def decode(body: bytes) -> dict:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MiddlewareError(f"message is not valid JSON: {exc}") from None

    if not isinstance(payload, dict):
        raise MiddlewareError("message must be a JSON object")
    return payload


def _connection_params(endpoint: str, heartbeat: int) -> pika.ConnectionParameters:
    host, port = parse_endpoint(endpoint)
    return pika.ConnectionParameters(
        host=host,
        port=port,
        heartbeat=heartbeat,
        blocked_connection_timeout=10,
        connection_attempts=3,
        retry_delay=1,
    )


def connect(endpoint: str, heartbeat: int = 30) -> pika.BlockingConnection:
    try:
        return pika.BlockingConnection(_connection_params(endpoint, heartbeat))
    except AMQPError as exc:
        host, port = parse_endpoint(endpoint)
        raise MiddlewareError(
            f"cannot connect to RabbitMQ at {host}:{port} "
            f"({type(exc).__name__}). Is the broker running?"
        ) from None


def declare_exchange(channel, exchange: str, exchange_type: str = "topic") -> None:
    channel.exchange_declare(exchange=exchange, exchange_type=exchange_type, durable=True)


# --- Publisher: sending messages ---


class Publisher:
    def __init__(self, endpoint: str, exchange: str, exchange_type: str = "topic") -> None:
        self.endpoint = endpoint
        self.exchange = exchange
        self.exchange_type = exchange_type
        self._lock = threading.Lock()
        self._connection = None
        self._channel = None
        self._open()

    def _open(self) -> None:
        # Heartbeats are off: an idle BlockingConnection can't answer them, so
        # RabbitMQ would drop it after ~60 s. A dead connection is instead
        # detected on the next publish, which reconnects.
        self._connection = connect(self.endpoint, heartbeat=0)
        self._channel = self._connection.channel()
        declare_exchange(self._channel, self.exchange, self.exchange_type)

    def declare_queue(self, queue: str, bindings: Iterable[str], durable: bool = True) -> None:
        with self._lock:
            self._channel.queue_declare(queue=queue, durable=durable)
            for routing_key in bindings:
                self._channel.queue_bind(
                    queue=queue, exchange=self.exchange, routing_key=routing_key
                )

    def publish(self, routing_key: str, payload: dict, persistent: bool = False) -> None:
        body = encode(payload)
        if persistent:
            delivery_mode = 2
        else:
            delivery_mode = 1
        properties = pika.BasicProperties(
            content_type="application/json",
            delivery_mode=delivery_mode,
        )

        with self._lock:
            # retry once after reconnecting
            for attempt in (1, 2):
                try:
                    self._channel.basic_publish(
                        exchange=self.exchange,
                        routing_key=routing_key,
                        body=body,
                        properties=properties,
                    )
                    return
                except AMQPError:
                    if attempt == 2:
                        raise MiddlewareError("publish failed after reconnecting") from None
                    log.warning("publisher connection lost; reconnecting")
                    self._safe_close()
                    self._open()

    def _safe_close(self) -> None:
        try:
            if self._connection and self._connection.is_open:
                self._connection.close()
        except AMQPError:
            pass

    def close(self) -> None:
        with self._lock:
            self._safe_close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


# --- Subscriber: receiving messages ---

Handler = Callable[[str, dict], None]


class Subscriber(threading.Thread):
    def __init__(
        self,
        endpoint: str,
        exchange: str,
        bindings: Iterable[str],
        handler: Handler,
        queue: str | None = None,
        durable: bool = False,
        exchange_type: str = "topic",
        name: str | None = None,
        exclusive_consumer: bool = False,
    ) -> None:
        super().__init__(daemon=True, name=name or f"sub-{exchange}")
        self.endpoint = endpoint
        self.exchange = exchange
        self.exchange_type = exchange_type
        self.bindings = list(bindings)
        self.handler = handler
        self.queue_name = queue
        self.durable = durable
        self.exclusive_consumer = exclusive_consumer
        self.ready = threading.Event()
        self.error: Exception | None = None
        self._connection = None
        self._channel = None
        self._stopping = False

    def _setup(self) -> None:
        # runs inside the thread: pika connections must stay in the thread that made them
        self._connection = connect(self.endpoint)
        self._channel = self._connection.channel()
        declare_exchange(self._channel, self.exchange, self.exchange_type)

        if self.queue_name:
            result = self._channel.queue_declare(queue=self.queue_name, durable=self.durable)
        else:
            result = self._channel.queue_declare(queue="", exclusive=True, auto_delete=True)
        self.queue_name = result.method.queue

        for routing_key in self.bindings:
            self._channel.queue_bind(
                queue=self.queue_name, exchange=self.exchange, routing_key=routing_key
            )

        self._channel.basic_qos(prefetch_count=50)
        self._channel.basic_consume(
            queue=self.queue_name,
            on_message_callback=self._on_message,
            auto_ack=False,
            exclusive=self.exclusive_consumer,
        )

    def _on_message(self, channel, method, _properties, body) -> None:
        # malformed messages are acked and dropped so they aren't redelivered forever
        try:
            payload = decode(body)
        except MiddlewareError as exc:
            log.warning("discarding malformed message on %s: %s", method.routing_key, exc)
            channel.basic_ack(method.delivery_tag)
            return

        # a failing handler must not stop the subscriber
        try:
            self.handler(method.routing_key, payload)
        except Exception:
            log.exception("handler failed for message on %s", method.routing_key)

        channel.basic_ack(method.delivery_tag)

    def run(self) -> None:
        try:
            self._setup()
        except Exception as exc:
            self.error = exc
            self.ready.set()
            return
        self.ready.set()

        try:
            self._channel.start_consuming()
        except AMQPError as exc:
            if not self._stopping:
                self.error = exc
                log.error("subscriber connection lost: %s", exc)
        finally:
            try:
                if self._connection and self._connection.is_open:
                    self._connection.close()
            except AMQPError:
                pass

    def start_and_wait(self, timeout: float = 10.0) -> "Subscriber":
        self.start()
        if not self.ready.wait(timeout):
            raise MiddlewareError("timed out waiting for subscriber to start")
        if self.error:
            raise MiddlewareError(str(self.error))
        return self

    def stop(self) -> None:
        self._stopping = True
        connection = self._connection
        if connection and connection.is_open:
            try:
                connection.add_callback_threadsafe(self._channel.stop_consuming)
            except AMQPError:
                pass


# --- Helpers for the command-line programs ---


def install_sigterm_handler() -> None:
    def raise_keyboard_interrupt(_signum, _frame):
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGTERM, raise_keyboard_interrupt)
    except ValueError:  # only allowed in the main thread
        pass


def wait_forever(*subscribers: Subscriber) -> None:
    try:
        while all(sub.is_alive() for sub in subscribers):
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        for sub in subscribers:
            sub.stop()
        for sub in subscribers:
            sub.join(timeout=3)

    for sub in subscribers:
        if sub.error:
            raise MiddlewareError(f"lost connection to broker: {sub.error}")