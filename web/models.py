# models.py - the database tables (sqlalchemy). Each class is a table, each object is a row

from __future__ import annotations

from typing import Any, Optional

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import (
    Boolean,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    inspect,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

db = SQLAlchemy()


# adds to_dict(): the row as a dictionary, for JSON and CSV
class SerializerMixin:
    __table__: Any

    def to_dict(self) -> dict:
        row = {}
        for column in self.__table__.columns:
            row[column.name] = getattr(self, column.name)
        return row


# ---------- messages from the three prototypes ----------

class ChatMessage(SerializerMixin, db.Model):
    __tablename__ = "chat_messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    room: Mapped[str] = mapped_column(String(32), index=True)
    username: Mapped[str] = mapped_column(String(32))
    client_id: Mapped[str] = mapped_column(String(64), default="")
    type: Mapped[str] = mapped_column(String(8))
    text: Mapped[str] = mapped_column(Text, default="")
    timestamp: Mapped[float] = mapped_column(Float, index=True)


class Order(SerializerMixin, db.Model):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[str] = mapped_column(String(64), unique=True)
    username: Mapped[str] = mapped_column(String(32), index=True)
    side: Mapped[str] = mapped_column(String(4))
    quantity: Mapped[int] = mapped_column(Integer)
    price: Mapped[float] = mapped_column(Float)
    symbol: Mapped[str] = mapped_column(String(10), index=True)
    timestamp: Mapped[float] = mapped_column(Float, index=True)


class Trade(SerializerMixin, db.Model):
    __tablename__ = "trades"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trade_id: Mapped[str] = mapped_column(String(64), unique=True)
    symbol: Mapped[str] = mapped_column(String(10), index=True)
    price: Mapped[float] = mapped_column(Float)
    quantity: Mapped[int] = mapped_column(Integer)
    buyer: Mapped[str] = mapped_column(String(32), index=True)
    seller: Mapped[str] = mapped_column(String(32), index=True)
    buy_order_id: Mapped[str] = mapped_column(String(64), default="")
    sell_order_id: Mapped[str] = mapped_column(String(64), default="")
    aggressor: Mapped[str] = mapped_column(String(4), default="")
    timestamp: Mapped[float] = mapped_column(Float, index=True)


class Contact(SerializerMixin, db.Model):
    __tablename__ = "contacts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    person_a: Mapped[str] = mapped_column(String(32), index=True)  # who arrived
    person_b: Mapped[str] = mapped_column(String(32), index=True)  # who was already there
    x: Mapped[int] = mapped_column(Integer)
    y: Mapped[int] = mapped_column(Integer)
    timestamp: Mapped[float] = mapped_column(Float, index=True)


# ---------- accounts, group rooms and the team page ----------

# only a salted hash of the password is stored
class User(db.Model):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(32), unique=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    created_at: Mapped[float] = mapped_column(Float)
    last_login: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # when the trading wallet was (re)started; trades before this don't count
    funded_at: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # active, pending (waiting for an admin) or blocked
    status: Mapped[Optional[str]] = mapped_column(String(10), default="active", nullable=True)

    # the details safe to send to the browser
    def public(self) -> dict:
        return {
            "id": self.id,
            "username": self.username,
            "created_at": self.created_at,
            "last_login": self.last_login,
        }


# private rooms are groups: only members can see them
class Setting(db.Model):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(32), primary_key=True)
    value: Mapped[str] = mapped_column(String(64), default="")


class CompetitionRound(db.Model):
    __tablename__ = "competition_rounds"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_by: Mapped[str] = mapped_column(String(32))
    started_at: Mapped[float] = mapped_column(Float)
    ended_at: Mapped[float] = mapped_column(Float)
    seconds: Mapped[int] = mapped_column(Integer)
    # the final leaderboard as JSON
    result: Mapped[str] = mapped_column(Text, default="")


class ChatRoom(SerializerMixin, db.Model):
    __tablename__ = "chat_rooms"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(32), unique=True)
    private: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(32), default="")
    created_at: Mapped[float] = mapped_column(Float)


class RoomMember(SerializerMixin, db.Model):
    __tablename__ = "room_members"
    __table_args__ = (UniqueConstraint("room", "username"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    room: Mapped[str] = mapped_column(String(32), index=True)
    username: Mapped[str] = mapped_column(String(32), index=True)
    added_by: Mapped[str] = mapped_column(String(32), default="")
    added_at: Mapped[float] = mapped_column(Float)


class TeamMember(SerializerMixin, db.Model):
    __tablename__ = "team_members"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    student_id: Mapped[str] = mapped_column(String(20), default="")
    email: Mapped[str] = mapped_column(String(120), default="")
    phone: Mapped[str] = mapped_column(String(30), default="")
    role: Mapped[str] = mapped_column(String(80), default="")
    username: Mapped[str] = mapped_column(String(32), default="")  # their website account
    created_at: Mapped[float] = mapped_column(Float)


# ---------- upgrading an older database file ----------

# create_all() never adds columns to a table that already exists, so new columns go here
ADDED_COLUMNS = [
    ("team_members", "username", "VARCHAR(32) DEFAULT ''"),
    ("users", "funded_at", "FLOAT"),
    ("users", "status", "VARCHAR(10) DEFAULT 'active'"),
]


# adds any missing column. Returns what was added, e.g. ["team_members.username"]
def ensure_columns() -> list[str]:
    added = []
    inspector = inspect(db.engine)
    existing_tables = inspector.get_table_names()

    for table, column, sql_type in ADDED_COLUMNS:
        if table not in existing_tables:
            continue
        existing_columns = {col["name"] for col in inspector.get_columns(table)}
        if column not in existing_columns:
            with db.engine.begin() as connection:
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}"))
            added.append(f"{table}.{column}")
    return added


# index for the most common query: one stock's trades by time
Index("ix_trades_symbol_time", Trade.symbol, Trade.timestamp)

# Records page: url name -> (table, columns that ?q= searches, sort column)
RECORD_KINDS = {
    "messages": (ChatMessage, ("room", "username", "text"), ChatMessage.timestamp),
    "orders": (Order, ("username", "symbol", "side", "order_id"), Order.timestamp),
    "trades": (Trade, ("symbol", "buyer", "seller", "trade_id"), Trade.timestamp),
    "contacts": (Contact, ("person_a", "person_b"), Contact.timestamp),
}