# this file has the rules for chat messages (task 1)
# chat.py and the website both use it
# a message looks like this:
# {"type": "message", "room": "general", "username": "alice",
#  "client_id": "3f2a...", "text": "hello!", "timestamp": 1760000000.5}

import re
import time
import uuid

EXCHANGE = "chat"
DEFAULT_ROOM = "general"
MAX_TEXT_LENGTH = 1000
MESSAGE_TYPES = {"message", "join", "leave"}

# names can only have letters, numbers, _ and -
# because . * and # mean special things in RabbitMQ routing keys
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def validate_name(value, what="name"):
    value = (value or "").strip()
    if not NAME_RE.match(value):
        raise ValueError(f"invalid {what} '{value}': use 1-32 letters, digits, '_' or '-'")
    return value


# gives the routing key for a room, for example room.general
def room_key(room):
    return f"room.{validate_name(room, 'room')}"


# makes a random id so we know which messages we sent ourselves
def new_client_id():
    return uuid.uuid4().hex


def make_message(room, username, client_id, text="", msg_type="message"):
    if msg_type not in MESSAGE_TYPES:
        raise ValueError(f"unknown message type {msg_type}")

    text = text.rstrip("\r\n")   # take away the new line at the end

    # only check the text for normal messages (join and leave have no text)
    if msg_type == "message":
        if not text.strip():
            raise ValueError("message text is empty")
        if len(text) > MAX_TEXT_LENGTH:
            raise ValueError(f"message longer than {MAX_TEXT_LENGTH} chars")

    return {
        "type": msg_type,
        "room": room,
        "username": username,
        "client_id": client_id,
        "text": text,
        "timestamp": time.time(),
    }


# checks a message we got from someone else
def parse_message(payload):
    for field in ("type", "room", "username", "timestamp"):
        if field not in payload:
            raise ValueError(f"missing field '{field}'")
    if payload["type"] not in MESSAGE_TYPES:
        raise ValueError(f"unknown message type {payload['type']}")

    payload.setdefault("text", "")
    payload.setdefault("client_id", "")
    return payload


# makes the message look nice to print, for example [14:05:09] alice: hello!
def format_message(payload):
    clock_time = time.strftime("%H:%M:%S", time.localtime(payload["timestamp"]))
    username = payload["username"]
    room = payload["room"]

    if payload["type"] == "join":
        return f"[{clock_time}] * {username} joined #{room}"
    if payload["type"] == "leave":
        return f"[{clock_time}] * {username} left #{room}"
    return f"[{clock_time}] {username}: {payload['text']}"
