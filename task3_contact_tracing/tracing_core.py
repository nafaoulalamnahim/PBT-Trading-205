# the board and the contact rules for task 3
# people move one square at a time (like a chess king) and can't leave the board
# two people on the same square at the same time is a contact

import collections
import random
import re
import threading
import time
import uuid

EXCHANGE = "tracing"
POSITION_KEY = "position"
QUERY_KEY = "query"
QUERY_RESPONSE_KEY = "query-response"

DEFAULT_SIZE = 10
MAX_SIZE = 1000
MAX_CONTACTS_PER_PERSON = 10_000

KING_MOVES = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]

SPEED_PRESETS = {"slow": 2.0, "normal": 1.0, "fast": 0.3}

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


# ---------- checking the input ----------

def validate_person(name):
    name = str(name or "").strip()
    if not NAME_RE.match(name):
        raise ValueError(f"invalid person identifier '{name}' (1-32 letters, digits, _ or -)")
    return name


def validate_size(value, what="board size"):
    try:
        size = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be an integer, got '{value}'") from None
    if size < 1 or size > MAX_SIZE:
        raise ValueError(f"{what} must be between 1 and {MAX_SIZE}")
    return size


# seconds between moves, or slow / normal / fast
def parse_speed(value):
    text = str(value).strip().lower()
    if text in SPEED_PRESETS:
        return SPEED_PRESETS[text]
    try:
        seconds = float(text)
    except ValueError:
        raise ValueError(f"speed must be seconds per move (e.g. 1 or 0.5) or one of "
                        f"{', '.join(SPEED_PRESETS)}; got '{value}'") from None
    if seconds < 0.05 or seconds > 3600:
        raise ValueError("speed must be between 0.05 and 3600 seconds per move")
    return seconds


# ---------- moving on the board ----------
# squares start at 0, so on a 10x10 board x and y go from 0 to 9

def in_bounds(x, y, width, height):
    return 0 <= x < width and 0 <= y < height


def random_start(width, height, rng=None):
    rng = rng or random
    return rng.randrange(width), rng.randrange(height)


def valid_moves(x, y, width, height):
    moves = []
    for dx, dy in KING_MOVES:
        new_x, new_y = x + dx, y + dy
        if in_bounds(new_x, new_y, width, height):
            moves.append((new_x, new_y))
    return moves


# one random move; on a 1x1 board you stay put
def next_position(x, y, width, height, rng=None):
    rng = rng or random
    options = valid_moves(x, y, width, height)
    if not options:
        return (x, y)
    return rng.choice(options)


def make_position(person, session, status, x, y, width, height, seq):
    return {
        "person": person,
        "session": session,
        "status": status,
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "seq": seq,
        "timestamp": time.time(),
    }


# request_id lets query.py pick out its own answer
def make_query(person):
    return {
        "request_id": uuid.uuid4().hex,
        "person": validate_person(person),
        "timestamp": time.time(),
    }


# one person walking the board, used by person.py and the website
class PersonWalker:

    def __init__(self, person, width=DEFAULT_SIZE, height=DEFAULT_SIZE, start=None, rng=None):
        self.person = validate_person(person)
        self.width = validate_size(width, "board width")
        self.height = validate_size(height, "board height")
        self.rng = rng or random.Random()   # tests pass a seeded one
        self.session = uuid.uuid4().hex[:12]   # new each time the program starts
        self.seq = 0

        if start is None:
            self.x, self.y = random_start(self.width, self.height, self.rng)
        else:
            self.x, self.y = int(start[0]), int(start[1])
            if not in_bounds(self.x, self.y, self.width, self.height):
                raise ValueError(f"start ({self.x},{self.y}) is outside the "
                                f"{self.width}x{self.height} board")

    def _message(self, status):
        self.seq += 1
        return make_position(self.person, self.session, status,
                            self.x, self.y, self.width, self.height, self.seq)

    def start_message(self):
        return self._message("start")

    def step(self):
        self.x, self.y = next_position(self.x, self.y, self.width, self.height, self.rng)
        return self._message("move")

    def leave_message(self):
        return self._message("leave")


# ---------- the tracker ----------

class ContactTracker:
    # positions: {"alice": (3, 7)}
    # cells: {(3, 7): {"alice", "bob"}}, only squares with someone on them
    # contacts: who each person met

    def __init__(self):
        self._lock = threading.Lock()
        self.positions = {}
        self.cells = collections.defaultdict(set)
        self.contacts = {}
        self._last_seq = {}
        self._sessions = {}
        self._boards = {}
        self.width = DEFAULT_SIZE    # board size when nobody is on it
        self.height = DEFAULT_SIZE
        self.warnings = []

    # handles one position message, returns any new contacts
    def apply(self, msg, now=None):
        person = validate_person(msg.get("person"))
        status = msg.get("status", "move")
        if status not in ("start", "move", "leave"):
            raise ValueError(f"unknown status '{status}'")
        try:
            seq = int(msg.get("seq", 0))
        except (TypeError, ValueError):
            raise ValueError("seq must be an integer") from None
        session = str(msg.get("session", ""))
        if now is None:
            now = time.time()

        x = y = width = height = 0
        if status != "leave":   # leave messages have no square
            width = validate_size(msg.get("width", self.width), "board width")
            height = validate_size(msg.get("height", self.height), "board height")
            try:
                x, y = int(msg["x"]), int(msg["y"])
            except (KeyError, TypeError, ValueError):
                raise ValueError("position needs integer x and y") from None
            if not in_bounds(x, y, width, height):
                raise ValueError(f"({x},{y}) is off the {width}x{height} board")

        with self._lock:
            # a restarted person program starts its message numbers again
            old_session = self._sessions.get(person)
            if status == "start" or old_session != session:
                someone_else = old_session not in (None, session)
                if status == "start" and person in self.positions and someone_else:
                    self.warnings.append(f"identifier '{person}' restarted or is used by two "
                                        "processes; identifiers must be unique")
                self._sessions[person] = session
                self._last_seq[person] = -1

            # skip old or repeated messages
            if seq <= self._last_seq.get(person, -1):
                return []
            self._last_seq[person] = seq

            if status == "leave":
                self._remove(person)
                return []

            self._boards[person] = (width, height)

            old_square = self.positions.get(person)
            if old_square == (x, y):
                return []
            if old_square is not None:
                self._leave_cell(person, old_square)
            self.positions[person] = (x, y)

            # everyone already on the square is a new contact
            already_there = sorted(self.cells[(x, y)])
            self.cells[(x, y)].add(person)

            new_contacts = []
            for other in already_there:
                self._log(person, other, x, y, now)
                self._log(other, person, x, y, now)
                new_contacts.append((person, other, x, y))
            return new_contacts

    def _log(self, person, other, x, y, now):
        if person not in self.contacts:
            self.contacts[person] = collections.deque(maxlen=MAX_CONTACTS_PER_PERSON)
        self.contacts[person].append((now, other, x, y))

    def _leave_cell(self, person, cell):
        occupants = self.cells.get(cell)
        if occupants:
            occupants.discard(person)
            if not occupants:
                del self.cells[cell]

    def _remove(self, person):
        self._boards.pop(person, None)
        cell = self.positions.pop(person, None)
        if cell is not None:
            self._leave_cell(person, cell)

    # everyone this person met, newest first
    def query(self, person):
        with self._lock:
            known = person in self._sessions or person in self.contacts
            events = list(self.contacts.get(person, ()))

        events.reverse()

        names = []
        for _, other, _, _ in events:
            if other not in names:
                names.append(other)

        contact_list = []
        for when, other, x, y in events:
            contact_list.append({"name": other, "x": x, "y": y, "timestamp": when})

        return {"person": person, "known": known, "names": names, "contacts": contact_list}

    # the biggest board anyone is using
    def board_size(self):
        if not self._boards:
            return self.width, self.height
        widths = [w for w, _ in self._boards.values()]
        heights = [h for _, h in self._boards.values()]
        return max(widths), max(heights)

    # what the website needs to draw the board
    def snapshot(self):
        with self._lock:
            width, height = self.board_size()

            people = []
            for name, (x, y) in sorted(self.positions.items()):
                people.append({"person": name, "x": x, "y": y,
                            "contacts": len(self.contacts.get(name, ()))})

            shared_cells = []
            for (x, y), occupants in self.cells.items():
                if len(occupants) > 1:
                    shared_cells.append({"x": x, "y": y, "people": sorted(occupants)})

            return {
                "width": width,
                "height": height,
                "people": people,
                "shared_cells": shared_cells,
            }
