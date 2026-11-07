# tests for the chat (task1_chat/chat_core.py)
# no RabbitMQ needed

import pytest

from task1_chat.chat_core import (
    format_message,
    make_message,
    parse_message,
    room_key,
    validate_name,
)


# each room gets its own routing key
def test_room_key_is_per_room():
    assert room_key("general") == "room.general"
    assert room_key("study") == "room.study"


# names with spaces, dots, * or # would break RabbitMQ routing
# also too long (more than 32 letters)
@pytest.mark.parametrize("bad", ["", "has space", "a.b", "wild*", "hash#", "x" * 33])
def test_bad_names_are_rejected(bad):
    with pytest.raises(ValueError):
        validate_name(bad)


# a new message has all the right fields
def test_make_message_fields():
    m = make_message("general", "alice", "c1", "hello\n")

    assert m["type"] == "message"
    assert m["text"] == "hello"          # the \n is removed
    assert m["username"] == "alice"
    assert m["room"] == "general"
    assert isinstance(m["timestamp"], float)


# empty messages or messages over 1000 letters are not allowed
@pytest.mark.parametrize("text", ["", "   ", "x" * 1001])
def test_empty_or_too_long_messages_rejected(text):
    with pytest.raises(ValueError):
        make_message("general", "alice", "c1", text)


# join and leave messages don't need any text
def test_join_message_can_be_empty():
    m = make_message("general", "a", "c", msg_type="join")
    assert m["text"] == ""


# messages coming in are checked
def test_parse_message_checks_the_message():
    # missing fields
    with pytest.raises(ValueError):
        parse_message({"type": "message"})

    # "shout" is not a real message type
    with pytest.raises(ValueError):
        parse_message({"type": "shout", "room": "r", "username": "u", "timestamp": 0})


# the printed message shows who sent it
def test_format_shows_username():
    m = make_message("general", "bob", "c", "hi there")
    assert "bob: hi there" in format_message(m)
