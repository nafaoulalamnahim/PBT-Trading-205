# tests for contact tracing (task3_contact_tracing/tracing_core.py)
# no RabbitMQ needed

import random

import pytest

from task3_contact_tracing.tracing_core import (
    ContactTracker,
    PersonWalker,
    make_position,
    next_position,
    parse_speed,
    valid_moves,
    validate_size,
)


# helper to make a position message quickly
def pos(person, x, y, seq, status="move", size=10, session="s"):
    return make_position(person, session, status, x, y, size, size, seq)


# ================= moving on the board =================

# in the middle you can move to all 8 squares around you
def test_middle_square_has_8_moves():
    assert len(valid_moves(5, 5, 10, 10)) == 8


# at a corner you have 3 moves, on an edge 5
# and you never go off the board
@pytest.mark.parametrize("x, y, expected", [(0, 0, 3), (9, 9, 3), (0, 5, 5), (5, 9, 5)])
def test_edges_and_corners_have_less_moves(x, y, expected):
    moves = valid_moves(x, y, 10, 10)
    assert len(moves) == expected

    for mx, my in moves:
        assert 0 <= mx < 10
        assert 0 <= my < 10


# on a 1x1 board you can't move
def test_one_square_board_stays_put():
    assert next_position(0, 0, 1, 1) == (0, 0)


# walk 5000 random steps - never leave the board, always move 1 square
def test_random_walk_stays_on_board():
    rng = random.Random(42)   # fixed seed so the test is the same every time
    w = PersonWalker("alice", 3, 5, start=(0, 0), rng=rng)
    old_x, old_y = w.x, w.y

    for _ in range(5000):
        msg = w.step()
        assert 0 <= msg["x"] < 3
        assert 0 <= msg["y"] < 5

        # moved exactly 1 square (like a king in chess)
        distance = max(abs(msg["x"] - old_x), abs(msg["y"] - old_y))
        assert distance == 1

        old_x, old_y = msg["x"], msg["y"]


# board can be up to 1000, but not 0, 1001 or text
def test_board_size_limits():
    w = PersonWalker("p", 1000, 1000, rng=random.Random(1))
    assert 0 <= w.x < 1000

    for bad in (0, 1001, "ten"):
        with pytest.raises(ValueError):
            validate_size(bad)


# can't start outside the board
def test_start_outside_board_rejected():
    with pytest.raises(ValueError):
        PersonWalker("p", 5, 5, start=(5, 0))


# speed can be a number of seconds or a word
@pytest.mark.parametrize("text, secs", [("1", 1.0), ("0.5", 0.5), ("fast", 0.3), ("SLOW", 2.0)])
def test_speed(text, secs):
    assert parse_speed(text) == secs


# bad speeds give an error
@pytest.mark.parametrize("bad", ["zoom", "0", "-1"])
def test_bad_speed_rejected(bad):
    with pytest.raises(ValueError):
        parse_speed(bad)


# each message gets the next number (1, 2, 3)
def test_sequence_numbers_go_up():
    w = PersonWalker("p", rng=random.Random(0))

    assert w.start_message()["seq"] == 1
    assert w.step()["seq"] == 2
    assert w.leave_message()["seq"] == 3


# ================= finding contacts =================

# two people on the same square = contact (saved for both)
def test_contact_on_same_square():
    t = ContactTracker()
    t.apply(pos("alice", 1, 1, 1, "start"), now=100)
    new = t.apply(pos("bob", 1, 1, 1, "start"), now=101)

    assert new == [("bob", "alice", 1, 1)]
    assert t.query("alice")["names"] == ["bob"]
    assert t.query("bob")["names"] == ["alice"]


# different squares = no contact
def test_no_contact_on_different_squares():
    t = ContactTracker()
    t.apply(pos("alice", 1, 1, 1, "start"))
    new = t.apply(pos("bob", 2, 2, 1, "start"))

    assert new == []
    assert t.query("alice")["names"] == []


# 3 people on one square - c meets both a and b
def test_three_people_on_one_square():
    t = ContactTracker()
    t.apply(pos("a", 0, 0, 1, "start"))
    t.apply(pos("b", 0, 0, 1, "start"))
    new = t.apply(pos("c", 0, 0, 1, "start"))

    met = {other for _, other, _, _ in new}
    assert met == {"a", "b"}
    assert set(t.query("c")["names"]) == {"a", "b"}


# the query shows the newest contact first
def test_query_newest_first():
    t = ContactTracker()
    t.apply(pos("alice", 0, 0, 1, "start"), now=1)
    t.apply(pos("bob", 0, 0, 1, "start"), now=2)      # alice meets bob
    t.apply(pos("alice", 5, 5, 2), now=3)
    t.apply(pos("carol", 5, 5, 1, "start"), now=4)    # alice meets carol
    t.apply(pos("alice", 0, 0, 3), now=5)             # alice meets bob again

    r = t.query("alice")
    names = [c["name"] for c in r["contacts"]]
    times = [c["timestamp"] for c in r["contacts"]]

    assert names == ["bob", "carol", "bob"]
    assert times == [5, 4, 2]
    assert r["names"] == ["bob", "carol"]   # each name only once


# standing still together is only counted once
def test_staying_together_counted_once():
    t = ContactTracker()
    t.apply(pos("a", 0, 0, 1, "start"))
    t.apply(pos("b", 0, 0, 1, "start"))
    t.apply(pos("a", 0, 0, 2))   # a didn't move

    assert len(t.query("a")["contacts"]) == 1


# when someone leaves they are off the board but their contacts are kept
def test_leave_keeps_history():
    t = ContactTracker()
    t.apply(pos("a", 0, 0, 1, "start"))
    t.apply(pos("b", 0, 0, 1, "start"))
    t.apply(pos("a", 0, 0, 2, "leave"))

    assert "a" not in t.positions

    # c only meets b because a has left
    assert t.apply(pos("c", 0, 0, 1, "start")) == [("c", "b", 0, 0)]

    assert t.query("a")["names"] == ["b"]
    assert t.query("a")["known"]


# an old message that arrives late is ignored
def test_late_message_ignored():
    t = ContactTracker()
    t.apply(pos("a", 0, 0, 1, "start"))
    t.apply(pos("a", 1, 1, 3))
    t.apply(pos("a", 0, 1, 2))   # number 2 came after number 3

    assert t.positions["a"] == (1, 1)


# asking about someone who was never there
def test_unknown_person():
    r = ContactTracker().query("ghost")

    assert r["known"] is False
    assert r["contacts"] == []


# bad positions give an error
@pytest.mark.parametrize(
    "bad",
    [
        {"person": "a", "x": 10, "y": 0, "width": 10, "height": 10, "seq": 1},   # off the board
        {"person": "a", "x": -1, "y": 0, "seq": 1},                              # negative
        {"person": "a", "x": "q", "y": 0, "seq": 1},                             # not a number
        {"person": "bad name", "x": 0, "y": 0, "seq": 1},                        # space in name
        {"person": "a", "status": "teleport", "x": 0, "y": 0, "seq": 1},         # wrong status
    ],
)
def test_bad_positions_rejected(bad):
    with pytest.raises(ValueError):
        ContactTracker().apply(bad)


# bug we found: a rejected message used to "use up" its number
# so the next good message with the same number was ignored
def test_rejected_message_does_not_use_up_number():
    t = ContactTracker()

    with pytest.raises(ValueError):
        t.apply(pos("a", 50, 0, 1, "start"))   # 50 is off the board

    t.apply(pos("a", 2, 2, 1, "start"))
    assert t.positions["a"] == (2, 2)


# the board size changes with the people on it
def test_board_size_follows_people():
    t = ContactTracker()
    assert t.snapshot()["width"] == 10   # default size

    t.apply(pos("a", 40, 40, 1, "start", size=50))
    assert t.snapshot()["width"] == 50

    t.apply(pos("a", 40, 40, 2, "leave", size=50))
    assert t.snapshot()["width"] == 10   # back to default


# a 1000x1000 board works and only saves squares with people on them
def test_big_board_works():
    t = ContactTracker()
    t.apply(pos("a", 999, 999, 1, "start", size=1000))
    t.apply(pos("b", 999, 999, 1, "start", size=1000))

    assert t.query("a")["names"] == ["b"]
    assert len(t.cells) == 1
