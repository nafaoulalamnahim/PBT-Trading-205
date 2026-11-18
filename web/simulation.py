# simulation.py - demo traders, chat users and walking people; they publish through RabbitMQ
# like the real programs, so the exchange and tracker can't tell the difference

from __future__ import annotations

import logging
import random
import threading

from common.mq import MiddlewareError, Publisher
from task1_chat.chat_core import EXCHANGE as CHAT_EXCHANGE, make_message, room_key
from task2_trading.order_book import (
    EXCHANGE as TRADING_EXCHANGE,
    ORDER_QUEUE,
    make_order,
    orders_key,
)
from task3_contact_tracing.tracing_core import (
    EXCHANGE as TRACING_EXCHANGE,
    POSITION_KEY,
    PersonWalker,
)

log = logging.getLogger(__name__)

# buyers and sellers are separate so a bot never trades with itself
BUYERS = ["mm_alpha", "mm_gamma"]
SELLERS = ["mm_beta", "mm_delta"]
BOT_NAMES = BUYERS + SELLERS

WALK_STEP = 0.004     # random walk, about 0.4% per step
WALK_SPREAD = 0.006
LIVE_SPREAD = 0.0008  # tighter, so the exchange stays close to the real price


# ---- traders ----

# sends a random order every `interval` seconds
class MarketSimulator:
    # last_price(symbol) -> last trade price, or None
    # reference_price(symbol) -> fresh live price from the feed, or None
    def __init__(self, endpoint: str, last_price, reference_price=None) -> None:
        self.endpoint = endpoint
        self.last_price = last_price
        self.reference_price = reference_price
        self.sources: dict[str, str] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.symbols: list[str] = []
        self.interval = 0.8
        self.orders_sent = 0
        self.started_at: float | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def status(self) -> dict:
        return {
            "running": self.running,
            "symbols": self.symbols,
            "interval_seconds": self.interval,
            "orders_sent": self.orders_sent,
            "traders": BOT_NAMES,
            "price_source": {
                symbol: self.sources.get(symbol, "simulated") for symbol in self.symbols
            },
        }

    def start(self, symbols: list[str], interval: float) -> None:
        with self._lock:
            if self.running:
                self.stop()
            self.symbols = symbols
            self.interval = interval
            self.sources = {}
            self._stop.clear()
            # connect here so a missing broker fails the request, not the thread
            publisher = Publisher(self.endpoint, TRADING_EXCHANGE)
            publisher.declare_queue(ORDER_QUEUE, ["orders.*"])
            self._thread = threading.Thread(
                target=self._run, args=(publisher,), daemon=True, name="market-sim"
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        self._thread = None

    # the side and price of the next bot order
    def next_quote(self, rng, symbol: str, mids: dict) -> tuple[str, float]:
        live = self.reference_price(symbol) if self.reference_price else None
        if live is not None:
            # follow the real market
            mid = live
            spread = LIVE_SPREAD
            self.sources[symbol] = "live"
        else:
            # no fresh live price: random walk, floor at 0.50
            mid = self.last_price(symbol) or mids[symbol]
            mid = max(0.5, mid * (1 + rng.gauss(0, WALK_STEP)))
            spread = WALK_SPREAD
            self.sources[symbol] = "simulated"
        mids[symbol] = mid

        side = rng.choice(("BUY", "SELL"))
        offset = abs(rng.gauss(0, spread)) * mid

        # ~35% of orders cross the mid so trades happen
        aggressive = rng.random() < 0.35
        if side == "BUY":
            price = mid + offset if aggressive else mid - offset
        else:
            price = mid - offset if aggressive else mid + offset
        return side, round(max(0.01, price), 2)

    def _run(self, publisher: Publisher) -> None:
        rng = random.Random()
        mids = {symbol: self.last_price(symbol) or 10.0 for symbol in self.symbols}
        try:
            while not self._stop.wait(self.interval):
                symbol = rng.choice(self.symbols)
                side, price = self.next_quote(rng, symbol, mids)

                trader = rng.choice(BUYERS if side == "BUY" else SELLERS)
                order = make_order(trader, side, 100, price, symbol)
                publisher.publish(orders_key(symbol), order.to_message(), persistent=True)
                self.orders_sent += 1
        except MiddlewareError as exc:
            log.error("market simulator stopped: %s", exc)
        finally:
            publisher.close()


# ---- people ----

# person.py as a thread inside the web process
class _Walker(threading.Thread):
    def __init__(self, endpoint: str, walker: PersonWalker, interval: float) -> None:
        super().__init__(daemon=True, name=f"person-{walker.person}")
        self.walker = walker
        self.interval = interval
        self.publisher = Publisher(endpoint, TRACING_EXCHANGE)
        self.stop_event = threading.Event()

    def run(self) -> None:
        try:
            self.publisher.publish(POSITION_KEY, self.walker.start_message())
            while not self.stop_event.wait(self.interval):
                self.publisher.publish(POSITION_KEY, self.walker.step())
            self.publisher.publish(POSITION_KEY, self.walker.leave_message())
        except MiddlewareError as exc:
            log.error("simulated %s stopped: %s", self.walker.person, exc)
        finally:
            self.publisher.close()


class PeopleSimulator:
    def __init__(self, endpoint: str) -> None:
        self.endpoint = endpoint
        self._lock = threading.Lock()
        self._people: dict[str, tuple[_Walker, dict]] = {}

    # KeyError if that name is already walking
    def add(self, name: str, size: int, interval: float) -> dict:
        walker = PersonWalker(name, size, size)
        with self._lock:
            existing = self._people.get(walker.person)
            if existing and existing[0].is_alive():
                raise KeyError(walker.person)
            thread = _Walker(self.endpoint, walker, interval)
            info = {
                "person": walker.person,
                "board_size": size,
                "seconds_per_move": interval,
                "simulated": True,
            }
            self._people[walker.person] = (thread, info)
            thread.start()
        return info

    def remove(self, name: str) -> bool:
        with self._lock:
            entry = self._people.pop(name, None)
        if not entry:
            return False
        thread, _info = entry
        thread.stop_event.set()
        return True

    def names(self) -> set[str]:
        with self._lock:
            return {name for name, (thread, _info) in self._people.items() if thread.is_alive()}

    def stop_all(self) -> None:
        with self._lock:
            entries = list(self._people.values())
            self._people.clear()
        for thread, _info in entries:
            thread.stop_event.set()


# ---- chat users ----

CHAT_LINES = [
    "hi everyone",
    "is the exchange running?",
    "XYZ is busy today",
    "testing from the web console",
    "brb",
    "did you see the last trade?",
    "good luck with the demo",
    "who is online?",
]


# joins a room, says a line every few seconds, leaves when stopped
class _ChatUser(threading.Thread):
    def __init__(self, endpoint: str, name: str, room: str, every: tuple[float, float]):
        super().__init__(daemon=True, name=f"chat-{name}")
        self.name_ = name  # Thread already owns .name
        self.room = room
        self.every = every  # (min, max) seconds between messages
        self.client_id = f"sim-{name}"
        self.publisher = Publisher(endpoint, CHAT_EXCHANGE)
        self.stop_event = threading.Event()
        self.sent = 0

    def _say(self, msg_type: str, text: str = "") -> None:
        message = make_message(self.room, self.name_, self.client_id, text, msg_type)
        self.publisher.publish(room_key(self.room), message)

    def run(self) -> None:
        rng = random.Random()
        try:
            self._say("join")
            lines = CHAT_LINES[:]
            rng.shuffle(lines)
            while not self.stop_event.wait(rng.uniform(*self.every)):
                self._say("message", lines[self.sent % len(lines)])
                self.sent += 1
            self._say("leave")
        except MiddlewareError as exc:
            log.error("simulated chat user %s stopped: %s", self.name_, exc)
        finally:
            self.publisher.close()


class ChatSimulator:
    def __init__(self, endpoint: str, every: tuple[float, float] = (5.0, 10.0)) -> None:
        self.endpoint = endpoint
        self.every = every
        self._lock = threading.Lock()
        self._users: dict[str, _ChatUser] = {}

    def add(self, name: str, room: str) -> dict:
        with self._lock:
            existing = self._users.get(name)
            if existing and existing.is_alive():
                raise KeyError(name)
            user = _ChatUser(self.endpoint, name, room, self.every)
            self._users[name] = user
            user.start()
        return {"username": name, "room": room, "simulated": True}

    def remove(self, name: str) -> bool:
        with self._lock:
            user = self._users.pop(name, None)
        if not user:
            return False
        user.stop_event.set()
        return True

    def list(self) -> list[dict]:
        with self._lock:
            result = []
            for name, user in sorted(self._users.items()):
                if user.is_alive():
                    result.append(
                        {
                            "username": name,
                            "room": user.room,
                            "messages_sent": user.sent,
                            "simulated": True,
                        }
                    )
            return result

    def names(self) -> set[str]:
        return {user["username"] for user in self.list()}

    def stop_all(self) -> None:
        with self._lock:
            users = list(self._users.values())
            self._users.clear()
        for user in users:
            user.stop_event.set()
        for user in users:
            user.join(timeout=2)  # let them publish "leave"