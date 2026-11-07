# shared setup for the tests
# run tests with: python3 -m pytest -v

import os
import socket
import sys

import pytest

# so the tests can find our project files
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# where RabbitMQ is running
BROKER = os.environ.get("PBT205_BROKER", "localhost:5672")


# check if RabbitMQ is on
def broker_available() -> bool:
    host, _, port = BROKER.rpartition(":")
    try:
        with socket.create_connection((host or "localhost", int(port)), 1):
            return True
    except OSError:
        return False


# skip the test if RabbitMQ is off
requires_broker = pytest.mark.skipif(
    not broker_available(),
    reason=f"RabbitMQ not running at {BROKER}",
)