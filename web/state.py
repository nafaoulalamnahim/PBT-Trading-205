# state.py - the live data the website shows, kept in memory
# a background thread adds messages while the website reads them, so each class has a lock
# the ": dict[...]" parts are type hints for the editor, they don't change how the code runs

from __future__ import annotations

import collections
import itertools
import threading
import time

from task1_chat.chat_core import DEFAULT_ROOM
from task3_contact_tracing.tracing_core import ContactTracker

EXCHANGES = ("chat", "trading", "tracing")

# a live price older than this is not trusted any more
FEED_STALE_AFTER = 10.0


# ---------- message log (Overview page) ----------

class MessageLog:
    def __init__(self, keep: int = 300, window: float = 10.0) -> None:
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._recent: collections.deque[dict] = collections.deque(maxlen=keep)
        self._times: dict[str, collections.deque[float]] = {}
        for exchange in EXCHANGES:
            self._times[exchange] = collections.deque()
        self.totals: dict[str, int] = dict.fromkeys(EXCHANGES, 0)
        self.window = window
        self.started = time.time()

    def add(self, exchange: str, routing_key: str, payload: dict) -> None:
        now = time.time()
        with self._lock:
            self._recent.append({
                "id": next(self._ids),
                "exchange": exchange,
                "routing_key": routing_key,
                "received_at": now,
                "summary": summarise(exchange, routing_key, payload),
                "payload": payload,
            })
            self.totals[exchange] = self.totals.get(exchange, 0) + 1
            self._times.setdefault(exchange, collections.deque()).append(now)

    # messages newer than `after`
    def recent(self, after: int = 0, exchange: str | None = None, limit: int = 100):
        with self._lock:
            items = []
            for message in self._recent:
                if message["id"] <= after:
                    continue
                if exchange is not None and message["exchange"] != exchange:
                    continue
                items.append(message)
        return items[-limit:]

    # totals and messages per second
    def stats(self) -> dict:
        now = time.time()
        with self._lock:
            result = {}
            for exchange, times in self._times.items():
                while times and now - times[0] > self.window:
                    times.popleft()
                result[exchange] = {
                    "total": self.totals.get(exchange, 0),
                    "rate_per_sec": round(len(times) / self.window, 2),
                }
        return {"exchanges": result, "uptime_seconds": round(now - self.started)}


# one short line of text for a message, e.g. "alice: hello"
def summarise(exchange: str, key: str, m: dict) -> str:
    try:
        if exchange == "chat":
            if key.startswith("typing."):
                return f"{m.get('username')} is typing in #{m.get('room')}"
            kind = m.get("type")
            if kind == "join":
                return f"{m.get('username')} joined #{m.get('room')}"
            if kind == "leave":
                return f"{m.get('username')} left #{m.get('room')}"
            return f"{m.get('username')}: {str(m.get('text', ''))[:80]}"

        if exchange == "trading":
            if key.startswith("orders."):
                return (f"{m.get('username')} {m.get('side')} {m.get('quantity')} "
                        f"{m.get('symbol')} @ {m.get('price')}")
            if key.startswith("trades."):
                return (f"Trade {m.get('quantity')} {m.get('symbol')} @ {m.get('price')} "
                        f"({m.get('buyer')} bought from {m.get('seller')})")
            if key.startswith("cancel."):
                return f"{m.get('username')} asks to cancel order {m.get('order_id')}"
            if key.startswith("cancelled."):
                if not m.get("found"):
                    return f"Order {m.get('order_id')} was not in the book"
                return (f"Cancelled {m.get('username')} {m.get('side')} {m.get('quantity')} "
                        f"{m.get('symbol')} @ {m.get('price')}")
            if key == "round.started":
                return f"{m.get('started_by')} started a {int(m.get('seconds', 0)) // 60} minute trading round"
            if key == "round.ended":
                board = m.get("leaderboard") or []
                return f"Round {m.get('id')} ended" + (f", {board[0].get('trader')} won" if board else "")
            if key.startswith("prices."):
                return f"Live price {m.get('symbol')} {m.get('price')} ({m.get('source')})"
            if key.startswith("book."):
                bids = m.get("bids") or []
                asks = m.get("asks") or []
                best_bid = bids[0]["price"] if bids else "none"
                best_ask = asks[0]["price"] if asks else "none"
                return f"{m.get('symbol')} book: best bid {best_bid}, best ask {best_ask}"

        if exchange == "tracing":
            if key == "position":
                return f"{m.get('person')} {m.get('status', 'move')} ({m.get('x')},{m.get('y')})"
            if key == "query":
                return f"Who has {m.get('person')} met?"
            if key == "query-response":
                if not m.get("known"):
                    return f"{m.get('person')} is unknown to the tracker"
                names = m.get("names") or []
                return f"{m.get('person')} met {', '.join(names) or 'nobody'}"
    except Exception:
        pass
    return key


# ---------- chat ----------

class ChatState:
    TYPING_SECONDS = 4.0

    def __init__(self, per_room: int = 300) -> None:
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._messages: dict[str, collections.deque[dict]] = collections.defaultdict(
            lambda: collections.deque(maxlen=per_room)
        )
        # room -> {username: {"client_ids": open browser windows, "since": join time}}
        self._members: dict[str, dict[str, dict]] = collections.defaultdict(dict)
        self._typing: dict[str, dict[str, float]] = collections.defaultdict(dict)
        self._messages[DEFAULT_ROOM]

    # save a message and update who is online
    def add_message(self, msg: dict) -> dict:
        room = msg["room"]
        user = msg["username"]
        client_id = msg.get("client_id", "")
        with self._lock:
            stored = dict(msg, id=next(self._ids))
            self._messages[room].append(stored)
            members = self._members[room]

            if msg["type"] == "join":
                if user not in members:
                    members[user] = {"client_ids": set(), "since": msg["timestamp"]}
                members[user]["client_ids"].add(client_id)

            elif msg["type"] == "leave":
                entry = members.get(user)
                if entry:
                    entry["client_ids"].discard(client_id)
                    if not entry["client_ids"]:
                        del members[user]

            else:
                if user not in members:
                    members[user] = {"client_ids": {client_id}, "since": msg["timestamp"]}

            self._typing[room].pop(user, None)
        return stored

    def load_history(self, msgs: list[dict]) -> None:
        with self._lock:
            for m in msgs:
                self._messages[m["room"]].append({
                    "id": next(self._ids),
                    "room": m["room"],
                    "username": m["username"],
                    "client_id": m.get("client_id", ""),
                    "type": m["type"],
                    "text": m.get("text", ""),
                    "timestamp": m["timestamp"],
                    "history": True,
                })

    def clear(self) -> None:
        with self._lock:
            for room_messages in self._messages.values():
                room_messages.clear()

    def set_typing(self, room: str, user: str) -> None:
        with self._lock:
            self._typing[room][user] = time.time()

    def messages(self, room: str, after: int = 0) -> list[dict]:
        with self._lock:
            result = []
            for m in self._messages.get(room, ()):
                if m["id"] > after:
                    result.append(m)
            return result

    def members(self, room: str) -> list[dict]:
        with self._lock:
            online = []
            for user, entry in sorted(self._members.get(room, {}).items()):
                online.append({"username": user, "online_since": entry["since"]})
            return online

    def typing(self, room: str) -> list[str]:
        now = time.time()
        with self._lock:
            typing_now = []
            for user, when in self._typing.get(room, {}).items():
                if now - when < self.TYPING_SECONDS:
                    typing_now.append(user)
            return sorted(typing_now)

    def rooms(self) -> list[dict]:
        with self._lock:
            result = []
            for room, room_messages in sorted(self._messages.items()):
                real_messages = [m for m in room_messages if m["type"] == "message"]
                last = real_messages[-1] if real_messages else None
                result.append({
                    "name": room,
                    "members": len(self._members.get(room, {})),
                    "messages": len(real_messages),
                    "last_message": last,
                })
            return result

    def remove_room(self, room: str) -> None:
        with self._lock:
            self._messages.pop(room, None)
            self._members.pop(room, None)
            self._typing.pop(room, None)

    def has_room(self, room: str) -> bool:
        with self._lock:
            return room in self._messages

    def ensure_room(self, room: str) -> None:
        with self._lock:
            self._messages[room]


# ---------- trading ----------

class MarketState:
    def __init__(self, keep_trades: int = 2000) -> None:
        self._lock = threading.Lock()
        self._trades: dict[str, collections.deque[dict]] = collections.defaultdict(
            lambda: collections.deque(maxlen=keep_trades)
        )
        self._books: dict[str, dict] = {}
        self._orders_seen: collections.Counter[str] = collections.Counter()
        self._order_ids: set[str] = set()
        self._symbols: set[str] = {"XYZ"}
        self._refs: dict[str, dict] = {}

    def on_trade(self, t: dict) -> None:
        with self._lock:
            self._symbols.add(t["symbol"])
            self._trades[t["symbol"]].append(t)

    def on_book(self, b: dict) -> None:
        with self._lock:
            self._symbols.add(b["symbol"])
            self._books[b["symbol"]] = {
                "bids": b.get("bids", []),
                "asks": b.get("asks", []),
                "timestamp": b.get("timestamp"),
            }

    # a real market price from the live feed
    def on_price(self, p: dict, now: float | None = None) -> None:
        price = float(p["price"])
        if price <= 0:
            raise ValueError("price must be positive")
        symbol = str(p["symbol"]).upper()
        with self._lock:
            self._symbols.add(symbol)
            self._refs[symbol] = {
                "price": price,
                "source": str(p.get("source", "")),
                "received": now or time.time(),
            }

    # the live price, or None when there is none or it is too old
    def reference_price(self, symbol: str, now: float | None = None) -> float | None:
        with self._lock:
            ref = self._refs.get(symbol)
        if ref is None or (now or time.time()) - ref["received"] > FEED_STALE_AFTER:
            return None
        return ref["price"]

    def feed(self, now: float | None = None) -> dict:
        now = now or time.time()
        with self._lock:
            refs = sorted(self._refs.items())
        symbols = []
        for symbol, ref in refs:
            age = now - ref["received"]
            symbols.append({
                "symbol": symbol,
                "price": ref["price"],
                "source": ref["source"],
                "age_seconds": round(age, 1),
                "live": age <= FEED_STALE_AFTER,
            })
        return {
            "live": any(s["live"] for s in symbols),
            "stale_after_seconds": FEED_STALE_AFTER,
            "symbols": symbols,
        }

    # True if the order is new
    def on_order(self, o: dict) -> bool:
        with self._lock:
            order_id = str(o.get("order_id", ""))
            if order_id:
                if order_id in self._order_ids:
                    return False
                if len(self._order_ids) > 200_000:
                    self._order_ids.clear()
                self._order_ids.add(order_id)
            symbol = str(o.get("symbol", "XYZ")).upper()
            self._symbols.add(symbol)
            self._orders_seen[symbol] += 1
            return True

    def load_history(self, trades: list[dict], order_counts: dict) -> None:
        with self._lock:
            for t in trades:
                self._symbols.add(t["symbol"])
                self._trades[t["symbol"]].append(t)
            for symbol, count in order_counts.items():
                self._symbols.add(symbol)
                self._orders_seen[symbol] += count

    def clear(self) -> None:
        with self._lock:
            self._trades.clear()
            self._orders_seen.clear()
            self._order_ids.clear()

    def symbols(self) -> list[dict]:
        with self._lock:
            names = sorted(self._symbols)
        return [self.stats(name) for name in names]

    def has_symbol(self, symbol: str) -> bool:
        with self._lock:
            return symbol in self._symbols

    def stats(self, symbol: str) -> dict:
        with self._lock:
            trades = list(self._trades.get(symbol, ()))
            orders = self._orders_seen.get(symbol, 0)
            book = self._books.get(symbol, {"bids": [], "asks": []})
            ref = self._refs.get(symbol)

        result = {
            "symbol": symbol,
            "last": None,
            "open": None,
            "high": None,
            "low": None,
            "change": None,
            "change_pct": None,
            "volume": 0,
            "trades": len(trades),
            "vwap": None,
            "orders_received": orders,
            "best_bid": book["bids"][0]["price"] if book["bids"] else None,
            "best_ask": book["asks"][0]["price"] if book["asks"] else None,
            "spark": [t["price"] for t in trades[-40:]],
            "reference": ref["price"] if ref else None,
            "feed_live": self.reference_price(symbol) is not None,
            "gap_pct": None,
            "buys": 0,
            "sells": 0,
            "buy_volume": 0.0,
            "sell_volume": 0.0,
            "buyers": 0,
            "sellers": 0,
        }
        if trades:
            prices = [t["price"] for t in trades]
            volume = sum(t["quantity"] for t in trades)
            first_price = prices[0]
            last_price = prices[-1]
            money_traded = sum(t["price"] * t["quantity"] for t in trades)
            if first_price:
                change_pct = round((last_price - first_price) / first_price * 100, 2)
            else:
                change_pct = None
            result.update(
                last=last_price,
                open=first_price,
                high=max(prices),
                low=min(prices),
                change=round(last_price - first_price, 2),
                change_pct=change_pct,
                volume=volume,
                vwap=round(money_traded / volume, 4),
            )
            if ref:
                result["gap_pct"] = round((last_price - ref["price"]) / ref["price"] * 100, 3)

            # who is pushing: a trade counts as a buy when the buyer's order started it
            buys = [t for t in trades if t.get("aggressor") == "BUY"]
            sells = [t for t in trades if t.get("aggressor") == "SELL"]
            result.update(
                buys=len(buys),
                sells=len(sells),
                buy_volume=round(sum(t["price"] * t["quantity"] for t in buys), 2),
                sell_volume=round(sum(t["price"] * t["quantity"] for t in sells), 2),
                buyers=len({t.get("buyer") for t in trades}),
                sellers=len({t.get("seller") for t in trades}),
            )
        return result

    # newest first
    def trades(self, symbol: str, limit: int = 50) -> list[dict]:
        with self._lock:
            newest_last = list(self._trades.get(symbol, ()))[-limit:]
        newest_last.reverse()
        return newest_last

    def book(self, symbol: str) -> dict:
        with self._lock:
            book = self._books.get(symbol, {"bids": [], "asks": [], "timestamp": None})
            return {"symbol": symbol, **book}

    # one candle (open, high, low, close, volume) per `interval` seconds
    def candles(self, symbol: str, interval: int = 10, limit: int = 60) -> list[dict]:
        with self._lock:
            trades = list(self._trades.get(symbol, ()))

        buckets: dict[int, dict] = {}
        for t in trades:
            start = int(t["timestamp"] // interval * interval)
            candle = buckets.get(start)
            if candle is None:
                buckets[start] = {
                    "start": start,
                    "open": t["price"],
                    "high": t["price"],
                    "low": t["price"],
                    "close": t["price"],
                    "volume": t["quantity"],
                }
            else:
                candle["high"] = max(candle["high"], t["price"])
                candle["low"] = min(candle["low"], t["price"])
                candle["close"] = t["price"]
                candle["volume"] += t["quantity"]

        in_time_order = [buckets[start] for start in sorted(buckets)]
        return in_time_order[-limit:]

    # each trader's shares and profit/loss, best first
    def portfolios(self) -> list[dict]:
        with self._lock:
            all_trades = []
            for symbol_trades in self._trades.values():
                all_trades.extend(symbol_trades)
        all_trades.sort(key=lambda t: t["timestamp"])

        last_price: dict[str, float] = {}
        positions: dict[tuple[str, str], dict] = {}

        # qty > 0 bought, qty < 0 sold
        def fill(trader, symbol, qty, price):
            key = (trader, symbol)
            if key not in positions:
                positions[key] = {"position": 0, "avg_cost": 0.0, "realised": 0.0}
            pos = positions[key]
            held = pos["position"]
            avg = pos["avg_cost"]

            same_direction = (held > 0) == (qty > 0)
            if held == 0 or same_direction:
                # adding to the position: new average price
                total = held + qty
                pos["avg_cost"] = (avg * abs(held) + price * abs(qty)) / abs(total)
                pos["position"] = total
            else:
                # reducing the position: the profit on the sold part is realised
                closing = min(abs(qty), abs(held))
                direction = 1 if held > 0 else -1
                pos["realised"] += closing * (price - avg) * direction
                remaining = qty + closing * direction
                pos["position"] = held + (qty - remaining)
                if remaining:
                    pos["position"] = remaining
                    pos["avg_cost"] = price
                elif pos["position"] == 0:
                    pos["avg_cost"] = 0.0

        for t in all_trades:
            last_price[t["symbol"]] = t["price"]
            fill(t["buyer"], t["symbol"], t["quantity"], t["price"])
            fill(t["seller"], t["symbol"], -t["quantity"], t["price"])

        traders: dict[str, dict] = {}
        for (trader, symbol), pos in positions.items():
            unrealised = pos["position"] * (last_price[symbol] - pos["avg_cost"])
            if trader not in traders:
                traders[trader] = {
                    "trader": trader,
                    "positions": [],
                    "realised": 0.0,
                    "unrealised": 0.0,
                }
            summary = traders[trader]
            summary["positions"].append({
                "symbol": symbol,
                "position": pos["position"],
                "avg_cost": round(pos["avg_cost"], 4),
                "last": last_price[symbol],
                "realised": round(pos["realised"], 2),
                "unrealised": round(unrealised, 2),
            })
            summary["realised"] += pos["realised"]
            summary["unrealised"] += unrealised

        result = []
        for summary in traders.values():
            summary["realised"] = round(summary["realised"], 2)
            summary["unrealised"] = round(summary["unrealised"], 2)
            summary["total_pnl"] = round(summary["realised"] + summary["unrealised"], 2)
            result.append(summary)
        return sorted(result, key=lambda summary: -summary["total_pnl"])


# ---------- contact tracing ----------

class TracingState:
    TRAIL = 8   # squares remembered per person

    def __init__(self, default_size: int = 10) -> None:
        self._lock = threading.Lock()
        self.view = ContactTracker()
        self.view.width = default_size
        self.view.height = default_size
        self._trails: dict[str, collections.deque[tuple[int, int]]] = collections.defaultdict(
            lambda: collections.deque(maxlen=self.TRAIL)
        )
        self._heat: collections.Counter[tuple[int, int]] = collections.Counter()
        self._events: collections.deque[dict] = collections.deque(maxlen=200)
        self._edges: collections.Counter[tuple[str, str]] = collections.Counter()
        self._event_ids = itertools.count(1)

    # same order for (ann, ben) and (ben, ann)
    @staticmethod
    def _pair(a: str, b: str) -> tuple[str, str]:
        if a <= b:
            return (a, b)
        return (b, a)

    # returns the new contacts
    def on_position(self, msg: dict) -> list[dict]:
        contacts = self.view.apply(msg)
        new_events = []
        with self._lock:
            person = msg["person"]
            if msg.get("status") == "leave":
                self._trails.pop(person, None)
            else:
                square = (int(msg["x"]), int(msg["y"]))
                # only count a move the tracker accepted
                moved_here = self.view.positions.get(person) == square
                trail = self._trails[person]
                if moved_here and (not trail or trail[-1] != square):
                    trail.append(square)
                    self._heat[square] += 1

            for a, b, x, y in contacts:
                event = {
                    "id": next(self._event_ids),
                    "people": [a, b],
                    "x": x,
                    "y": y,
                    "timestamp": time.time(),
                }
                self._events.append(event)
                self._edges[self._pair(a, b)] += 1
                new_events.append(event)
        return new_events

    # recent = last contacts (oldest first), pairs = (a, b, count)
    def load_history(self, recent: list[dict], pairs) -> None:
        with self._lock:
            for contact in recent:
                self._events.append({
                    "id": next(self._event_ids),
                    "people": [contact["person_a"], contact["person_b"]],
                    "x": contact["x"],
                    "y": contact["y"],
                    "timestamp": contact["timestamp"],
                    "history": True,
                })
            for a, b, count in pairs:
                self._edges[self._pair(a, b)] += count

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
            self._edges.clear()
            self._heat.clear()

    def board(self) -> dict:
        snapshot = self.view.snapshot()
        with self._lock:
            for person in snapshot["people"]:
                person["trail"] = list(self._trails.get(person["person"], ()))
        return snapshot

    def board_names(self) -> set[str]:
        return {person["person"] for person in self.view.snapshot()["people"]}

    def heatmap(self) -> dict:
        with self._lock:
            cells = []
            for (x, y), count in self._heat.items():
                cells.append({"x": x, "y": y, "visits": count})
        most_visits = max((cell["visits"] for cell in cells), default=0)
        return {"max": most_visits, "cells": cells}

    # newest first
    def events(self, after: int = 0) -> list[dict]:
        with self._lock:
            newer = [event for event in self._events if event["id"] > after]
        newer.reverse()
        return newer

    # people are nodes, meetings are edges
    def graph(self) -> dict:
        snapshot = self.view.snapshot()
        on_board = {person["person"] for person in snapshot["people"]}
        with self._lock:
            edges = []
            for (a, b), count in self._edges.items():
                edges.append({"source": a, "target": b, "contacts": count})

        names = set(on_board)
        for edge in edges:
            names.add(edge["source"])
            names.add(edge["target"])

        connections: collections.Counter[str] = collections.Counter()
        for edge in edges:
            connections[edge["source"]] += 1
            connections[edge["target"]] += 1

        nodes = []
        for name in sorted(names):
            nodes.append({"id": name, "on_board": name in on_board, "connections": connections[name]})
        return {"nodes": nodes, "edges": edges}

    def stats(self) -> dict:
        snapshot = self.view.snapshot()
        with self._lock:
            total_contacts = sum(self._edges.values())
            contacts_per_person: collections.Counter[str] = collections.Counter()
            for (a, b), count in self._edges.items():
                contacts_per_person[a] += count
                contacts_per_person[b] += count

        top = contacts_per_person.most_common(1)
        if top:
            most_contacts = {"person": top[0][0], "contacts": top[0][1]}
        else:
            most_contacts = None
        return {
            "people_on_board": len(snapshot["people"]),
            "contacts_logged": total_contacts,
            "squares_shared_now": len(snapshot["shared_cells"]),
            "most_contacts": most_contacts,
            "width": snapshot["width"],
            "height": snapshot["height"],
        }