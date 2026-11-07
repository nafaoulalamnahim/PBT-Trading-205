# tests for the shared RabbitMQ helpers (common/mq.py)
# no RabbitMQ needed

import pytest

from common.mq import MiddlewareError, decode, encode, parse_endpoint


# different ways of typing the broker address all work
@pytest.mark.parametrize(
    "text, expected",
    [
        ("localhost:5672", ("localhost", 5672)),
        ("5672", ("localhost", 5672)),            # just the port
        (":5673", ("localhost", 5673)),
        ("10.0.0.5:5672", ("10.0.0.5", 5672)),    # ip address
        ("amqp://rabbit:5672", ("rabbit", 5672)),
    ],
)
def test_good_addresses(text, expected):
    assert parse_endpoint(text) == expected


# wrong addresses give an error (empty, letters as port, port out of range)
@pytest.mark.parametrize("text", ["", "localhost:abc", "localhost:0", "localhost:70000", "host:"])
def test_bad_addresses(text):
    with pytest.raises(ValueError):
        parse_endpoint(text)


# turning a message into json and back gives the same message
def test_json_round_trip():
    msg = {"a": 1, "b": "héllo", "c": [1.5, None]}
    assert decode(encode(msg)) == msg


# broken messages are rejected (not json, a list, bad bytes)
@pytest.mark.parametrize("body", [b"not json", b"[1,2,3]", b"\xff\xfe"])
def test_bad_messages_rejected(body):
    with pytest.raises(MiddlewareError):
        decode(body)
