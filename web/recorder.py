# recorder.py - saves RabbitMQ messages to the database in batches on a background thread

from __future__ import annotations

import logging
import queue
import threading
import time

from sqlalchemy import event, func, insert, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from web.models import ChatMessage, Contact, Order, Trade, db

log = logging.getLogger(__name__)

BATCH_SIZE = 500      # max records per write
BATCH_SECONDS = 0.5   # max wait before a write


# WAL mode: readers don't block the writer
def enable_sqlite_wal(engine) -> None:
    if engine.dialect.name != "sqlite":
        return

    @event.listens_for(engine, "connect")
    def _pragma(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()


class Recorder:
    def __init__(self, app) -> None:
        self.app = app
        self._queue: queue.Queue = queue.Queue(maxsize=100_000)
        self._stop = threading.Event()
        self.written = 0
        self.dropped = 0
        self._thread = threading.Thread(target=self._run, daemon=True, name="recorder")
        self._thread.start()

    # ---- queueing (called from the RabbitMQ threads) ----

    # never blocks: a full queue drops the record
    def _put(self, model, row: dict) -> None:
        try:
            self._queue.put_nowait((model, row))
        except queue.Full:
            self.dropped += 1

    def chat(self, message: dict) -> None:
        self._put(
            ChatMessage,
            {
                "room": message["room"],
                "username": message["username"],
                "client_id": str(message.get("client_id", ""))[:64],
                "type": message["type"],
                "text": message.get("text", ""),
                "timestamp": float(message["timestamp"]),
            },
        )

    def order(self, order: dict) -> None:
        self._put(
            Order,
            {
                "order_id": str(order["order_id"])[:64],
                "username": order["username"],
                "side": order["side"],
                "quantity": int(order["quantity"]),
                "price": float(order["price"]),
                "symbol": order["symbol"],
                "timestamp": float(order.get("timestamp") or time.time()),
            },
        )

    def trade(self, trade: dict) -> None:
        self._put(
            Trade,
            {
                "trade_id": str(trade["trade_id"])[:64],
                "symbol": trade["symbol"],
                "price": float(trade["price"]),
                "quantity": int(trade["quantity"]),
                "buyer": trade["buyer"],
                "seller": trade["seller"],
                "buy_order_id": str(trade.get("buy_order_id", "")),
                "sell_order_id": str(trade.get("sell_order_id", "")),
                "aggressor": str(trade.get("aggressor", "")),
                "timestamp": float(trade["timestamp"]),
            },
        )

    def contact(self, a: str, b: str, x: int, y: int, ts: float) -> None:
        self._put(Contact, {"person_a": a, "person_b": b, "x": x, "y": y, "timestamp": ts})

    # ---- writing (recorder thread) ----

    def _run(self) -> None:
        while not self._stop.is_set() or not self._queue.empty():
            batch = self._collect_batch()
            if batch:
                self._write(batch)
                for _record in batch:
                    self._queue.task_done()

    # up to BATCH_SIZE records, or whatever arrived within BATCH_SECONDS
    def _collect_batch(self) -> list:
        batch = []
        deadline = time.monotonic() + BATCH_SECONDS
        while len(batch) < BATCH_SIZE:
            time_left = deadline - time.monotonic()
            if time_left <= 0:
                break
            try:
                batch.append(self._queue.get(timeout=time_left))
            except queue.Empty:
                break
        return batch

    # one transaction per batch; duplicate order/trade ids are skipped
    def _write(self, batch) -> None:
        rows_by_table: dict = {}
        for model, row in batch:
            rows_by_table.setdefault(model, []).append(row)

        try:
            with self.app.app_context():
                dialect = db.engine.dialect.name
                for model, rows in rows_by_table.items():
                    if model in (Order, Trade):
                        if dialect == "sqlite":
                            statement = sqlite_insert(model).on_conflict_do_nothing()
                        else:
                            rows = self._without_duplicates(model, rows)
                            statement = insert(model)
                    else:
                        statement = insert(model)
                    if rows:
                        db.session.execute(statement, rows)
                db.session.commit()
                self.written += len(batch)
        except Exception:
            log.exception("recorder failed to write %d rows", len(batch))
            with self.app.app_context():
                db.session.rollback()

    # drop ids already stored or repeated in this batch
    def _without_duplicates(self, model, rows: list) -> list:
        column = model.order_id if model is Order else model.trade_id
        key = column.key
        ids = {row[key] for row in rows}
        stored = set(db.session.execute(select(column).where(column.in_(ids))).scalars())
        kept = []
        for row in rows:
            if row[key] not in stored:
                stored.add(row[key])
                kept.append(row)
        return kept

    # ---- status ----

    def pending(self) -> int:
        return self._queue.unfinished_tasks

    # wait until the queue is written (tests)
    def flush(self, timeout: float = 5.0) -> None:
        end = time.monotonic() + timeout
        while self._queue.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.05)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)


# load the newest records into the in-memory views at start-up
def load_history(
    chat, market, tracing, per_room: int = 300, per_symbol: int = 2000, events: int = 200
) -> dict:
    loaded = {}

    # chat: newest per_room messages of each room
    room_names = [room for (room,) in db.session.execute(select(ChatMessage.room).distinct())]
    messages = []
    for room in room_names:
        newest_first = (
            db.session.execute(
                select(ChatMessage)
                .where(ChatMessage.room == room)
                .order_by(ChatMessage.timestamp.desc())
                .limit(per_room)
            )
            .scalars()
            .all()
        )
        for row in reversed(newest_first):
            messages.append(row.to_dict())
    messages.sort(key=lambda message: message["timestamp"])
    chat.load_history(messages)
    loaded["messages"] = len(messages)

    # trading: newest per_symbol trades of each stock, plus order counts
    symbols = {symbol for (symbol,) in db.session.execute(select(Trade.symbol).distinct())}
    order_counts = {
        symbol: count
        for symbol, count in db.session.execute(select(Order.symbol, func.count()).group_by(Order.symbol))
    }
    trades = []
    for symbol in symbols:
        newest_first = (
            db.session.execute(
                select(Trade)
                .where(Trade.symbol == symbol)
                .order_by(Trade.timestamp.desc())
                .limit(per_symbol)
            )
            .scalars()
            .all()
        )
        for row in reversed(newest_first):
            trades.append(row.to_dict())
    trades.sort(key=lambda trade: trade["timestamp"])
    market.load_history(trades, order_counts)
    loaded["trades"] = len(trades)

    # tracing: recent contact events, plus how often each pair met
    recent = (
        db.session.execute(select(Contact).order_by(Contact.timestamp.desc()).limit(events))
        .scalars()
        .all()
    )
    pairs = db.session.execute(
        select(Contact.person_a, Contact.person_b, func.count()).group_by(
            Contact.person_a, Contact.person_b
        )
    ).all()
    recent_oldest_first = [contact.to_dict() for contact in reversed(recent)]
    tracing.load_history(recent_oldest_first, pairs)
    loaded["contacts"] = sum(count for _a, _b, count in pairs)
    return loaded