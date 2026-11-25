#!/usr/bin/env python3
# app.py - the web console and its REST api (flask)
# every page publishes to RabbitMQ like the command-line programs, and the app subscribes
# to all three exchanges to keep state.py up to date. Endpoints are listed at /api/docs

from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import os
import re
import secrets
import signal
import socket
import sys
import threading
import time
from datetime import timedelta
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import (
    render_template_string,
    Flask,
    Response,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from sqlalchemy import delete, func, or_, select, update
from flask.json.provider import DefaultJSONProvider
from werkzeug.middleware.proxy_fix import ProxyFix

from common.mq import (
    MiddlewareError,
    Publisher,
    Subscriber,
)
from task1_chat.chat_core import (
    DEFAULT_ROOM,
    EXCHANGE as CHAT_EXCHANGE,
    make_message,
    parse_message,
    room_key,
    validate_name,
)
from task2_trading.order_book import (
    EXCHANGE as TRADING_EXCHANGE,
    ORDER_QUEUE,
    cancel_key,
    make_order,
    orders_key,
    validate_symbol,
)
from task3_contact_tracing.tracing_core import (
    DEFAULT_SIZE,
    EXCHANGE as TRACING_EXCHANGE,
    QUERY_KEY,
    QUERY_RESPONSE_KEY,
    make_query,
    parse_speed,
    validate_person,
    validate_size,
)
from web import auth
from web.models import (
    RECORD_KINDS,
    ensure_columns,
    ChatRoom,
    ChatMessage,
    CompetitionRound,
    Order,
    Setting,
    RoomMember,
    TeamMember,
    Trade,
    User,
    db,
)
from web.openapi import build_spec
from web.recorder import Recorder, enable_sqlite_wal, load_history
from web.simulation import ChatSimulator, MarketSimulator, PeopleSimulator
from web.state import ChatState, MarketState, MessageLog, TracingState
from web.competition import BENCHMARK, DEFAULT_LENGTH, Competition, CompetitionError
from web.wallet import WalletError, Wallets

API = "/api/v1"
TRACKER_TIMEOUT = 5.0
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DATABASE = os.path.join(ROOT, "data", "pbt205.db")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^[0-9+()\- ]{6,30}$")
STUDENT_ID_RE = re.compile(r"^[A-Za-z0-9\-]{1,20}$")


# ---------- helpers ----------


# the argument, then $DATABASE_URL, then data/pbt205.db
def database_url(url: str | None = None) -> str:
    url = url or os.environ.get("DATABASE_URL")
    if url:
        return url
    os.makedirs(os.path.dirname(DEFAULT_DATABASE), exist_ok=True)
    return "sqlite:///" + DEFAULT_DATABASE


# raised inside an endpoint to send a JSON error
class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


# the JSON the browser sent, as a dictionary (or a 400 error if it isn't one)
def body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_json", "request body must be a JSON object")
    return data


# a whole number from the URL (?limit=20), kept between low and high
def int_arg(name: str, default: int, low: int = 0, high: int = 10**9) -> int:
    raw = request.args.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ApiError(400, "invalid_parameter", f"'{name}' must be an integer") from None
    return max(low, min(high, value))


# a request registers, waits, and is woken when the tracker's answer arrives on the RabbitMQ thread
class TrackerQueries:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting: dict[str, tuple[threading.Event, dict]] = {}

    def register(self, request_id: str):
        slot = (threading.Event(), {})
        with self._lock:
            self._waiting[request_id] = slot
        return slot

    def resolve(self, msg: dict) -> None:
        with self._lock:
            slot = self._waiting.pop(str(msg.get("request_id", "")), None)
        if slot:
            event, answer = slot
            answer.update(msg)
            event.set()

    def discard(self, request_id: str) -> None:
        with self._lock:
            self._waiting.pop(request_id, None)


# this computer's LAN addresses
def lan_addresses() -> list[str]:
    found = []
    # connecting a UDP socket sends nothing but reveals the outbound address
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))
            found.append(sock.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    return [address for address in dict.fromkeys(found) if not address.startswith("127.")]


def _read_or_create_secret_file(filename: str, make_value) -> str:
    path = os.path.join(ROOT, "data", filename)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not os.path.exists(path):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(make_value())
    with open(path) as f:
        return f.read().strip()


# the argument, then $SECRET_KEY, then a random key kept in data/secret_key
def secret_key(key: str | None = None) -> str:
    key = key or os.environ.get("SECRET_KEY")
    if key:
        return key
    return _read_or_create_secret_file("secret_key", lambda: secrets.token_hex(32))


INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I


# online mode: $PBT205_INVITE_CODE, or a random code kept in data/invite_code
def invite_code() -> str:
    code = os.environ.get("PBT205_INVITE_CODE", "").strip()
    if code:
        return code

    def new_code() -> str:
        letters = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(8))
        return f"{letters[:4]}-{letters[4:]}"

    return _read_or_create_secret_file("invite_code", new_code)


# ---------- the app ----------
WAITING = {
    "pending": "Your account is waiting for an admin to approve it. This page refreshes by itself.",
    "blocked": "An admin has blocked this account.",
}

WAITING_PAGE = """<!doctype html>
<html lang="en" data-theme="dark"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="refresh" content="10">
<title>Waiting for approval - PBT205 Prototypes</title>
<link rel="stylesheet" href="{{ url_for('static', filename='css/app.css') }}"></head>
<body class="auth-body"><main class="panel waiting-card">
<h1>Hello {{ name }}</h1><p>{{ message }}</p>
<form method="post" action="{{ url_for('auth.logout_submit') }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn" type="submit">Sign out</button></form>
</main></body></html>"""


# everything lives inside create_app() so each app (real or test) has its own state

def create_app(
    endpoint: str,
    default_size: int = DEFAULT_SIZE,
    database: str | None = None,
    login_required: bool = True,
    secret: str | None = None,
    public: bool = False,
    invite: str | None = None,
    admins: str | None = None,
) -> Flask:
    if public and not login_required:
        raise ValueError("an online console must keep sign-in switched on")

    # ---- settings and security headers ----
    app = Flask(__name__)
    if isinstance(app.json, DefaultJSONProvider):
        app.json.sort_keys = False

    if invite is not None:
        required_invite = invite
    elif public:
        required_invite = invite_code()
    else:
        required_invite = None

    # usernames allowed to change shared things; with none set, the first account is the admin
    if admins is None:
        admins = os.environ.get("PBT205_ADMINS", "")
    admin_names = {name.strip().lower() for name in admins.split(",") if name.strip()}

    app.config.update(
        SQLALCHEMY_DATABASE_URI=database_url(database),
        SECRET_KEY=secret_key(secret),
        LOGIN_REQUIRED=login_required,
        SHARE_URLS=[],  # set by main() with --share
        PUBLIC=public,
        INVITE_CODE=required_invite,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=public,  # https only when online
        PERMANENT_SESSION_LIFETIME=timedelta(days=14),
    )
    if public:
        # trust exactly one proxy (the tunnel) for the visitor's address, scheme and host
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        if public:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return resp

    log = MessageLog()
    chat = ChatState()
    market = MarketState()
    wallets = Wallets()
    competition = Competition(wallets.starting_cash)
    round_timer = {"timer": None}
    tracing = TracingState(default_size)
    queries = TrackerQueries()

    def last_traded_price(symbol):
        return market.stats(symbol)["last"] if market.has_symbol(symbol) else None

    market_sim = MarketSimulator(endpoint, last_traded_price, market.reference_price)
    people = PeopleSimulator(endpoint)
    chat_users = ChatSimulator(endpoint)

    # gives the account its wallet, rebuilt from the trades stored since it was funded
    def open_wallet(user: User) -> None:
        if user.funded_at is None:
            user.funded_at = time.time()
            db.session.commit()
        name = user.username
        mine = select(Trade.symbol, Trade.quantity, Trade.price, Trade.buyer).where(
            Trade.timestamp >= user.funded_at, or_(Trade.buyer == name, Trade.seller == name)
        )
        fills = []
        for symbol, quantity, price, buyer in db.session.execute(mine):
            fills.append((symbol, quantity if buyer == name else -quantity, price))
        wallets.open(name, fills)

    # ---- database and history (loaded before subscribing, so history comes first) ----
    db.init_app(app)
    with app.app_context():
        enable_sqlite_wal(db.engine)
        db.create_all()
        ensure_columns()
        restored = load_history(chat, market, tracing)
        for user in db.session.execute(select(User)).scalars().all():
            open_wallet(user)
        last_round = db.session.execute(
            select(CompetitionRound).order_by(CompetitionRound.id.desc()).limit(1)
        ).scalar()
        if last_round is not None:
            competition.restore(json.loads(last_round.result), last_round.id + 1)
        for (saved_room,) in db.session.execute(select(ChatRoom.name)):
            chat.ensure_room(saved_room)
    recorder = Recorder(app)
    app.config["restored"] = restored
    app.config["recorder"] = recorder

    # ---- accounts ----
    app.register_blueprint(auth.bp)

    @app.before_request
    def require_sign_in():
        path = request.path
        # API writes must come from this site (browsers always send Origin on POST/PUT/DELETE)
        if request.method in ("POST", "PUT", "DELETE", "PATCH") and path.startswith("/api/"):
            origin = request.headers.get("Origin") or request.headers.get("Referer")
            if origin and urlparse(origin).netloc != request.host:
                return jsonify(error={"code": "forbidden", "message": "cross-site request blocked"}), 403
        g.user = auth.load_user()
        if g.user:
            last_seen[g.user.username] = time.time()
            status = g.user.status or "active"
            if status != "active" and not is_admin(g.user):
                if path.startswith(("/static/", "/api/v1/auth/")) or path == "/logout":
                    return None
                if path.startswith("/api/"):
                    return jsonify(error={"code": f"account_{status}", "message": WAITING[status]}), 403
                return render_template_string(WAITING_PAGE, message=WAITING[status],
                                              name=g.user.username, csrf=auth.csrf_token()), 403
        if g.user or not app.config["LOGIN_REQUIRED"]:
            return None
        if path in auth.PUBLIC_PATHS or path.startswith("/static/"):
            return None
        if path.startswith("/api/"):
            return jsonify(error={"code": "unauthorized", "message": "sign in first"}), 401
        target = path
        if request.query_string:
            target = request.full_path.rstrip("?")
        return redirect(url_for("auth.login_page", next=target))

    last_seen: dict[str, float] = {}

    # must an admin approve each new account? on by default when the site is online
    def approval_on() -> bool:
        row = db.session.get(Setting, "approval")
        return public if row is None else row.value == "1"

    def new_user_status(username: str) -> str:
        first = db.session.execute(select(func.count(User.id))).scalar() == 0
        if first or username.lower() in admin_names or not approval_on():
            return "active"
        return "pending"

    app.config["NEW_USER_STATUS"] = new_user_status

    def is_admin(user) -> bool:
        if user is None:
            return False
        if admin_names:
            return user.username.lower() in admin_names
        return user.id == db.session.execute(select(func.min(User.id))).scalar()

    # with accounts switched off (a laptop demo) there is nobody to check
    def require_admin() -> None:
        if g.get("user") and not is_admin(g.user):
            raise ApiError(403, "admin_only", "only an admin can do that")

    def existing_room(room: str) -> str:
        room = room_name(room)
        if not chat.has_room(room):
            raise ApiError(404, "unknown_room", f"#{room} does not exist")
        return room

    @app.context_processor
    def account():
        user = g.get("user")
        return {
            "current_user": user,
            "is_admin": is_admin(user),
            "csrf": auth.csrf_token() if user else "",
        }

    # the signed-in user, or the username in the body when accounts are off
    def acting_user(data: dict, field: str = "username") -> str:
        if g.get("user"):
            return g.user.username
        try:
            return validate_name(data.get(field, ""), field)
        except ValueError as exc:
            raise ApiError(400, f"invalid_{field}", str(exc)) from None

    # a malformed message is shown live but not stored
    def record(save_function, *args) -> None:
        try:
            save_function(*args)
        except (KeyError, TypeError, ValueError):
            pass

    # ---- RabbitMQ handlers (run on the subscriber threads) ----

    def on_chat(key: str, msg: dict) -> None:
        log.add(CHAT_EXCHANGE, key, msg)
        if key.startswith("room."):
            try:
                stored = chat.add_message(parse_message(msg))
            except ValueError:
                return
            record(recorder.chat, stored)
        elif key.startswith("typing.") and msg.get("room") and msg.get("username"):
            chat.set_typing(msg["room"], msg["username"])

    def on_trading(key: str, msg: dict) -> None:
        log.add(TRADING_EXCHANGE, key, msg)
        if key.startswith("trades.") and {"price", "symbol", "quantity"} <= msg.keys():
            market.on_trade(msg)
            record(wallets.on_trade, msg)
            competition.on_trade(msg)
            record(recorder.trade, msg)
        elif key.startswith("book.") and "symbol" in msg:
            market.on_book(msg)
        elif key.startswith("cancelled."):
            wallets.release(str(msg.get("username", "")), str(msg.get("order_id", "")))
        elif key.startswith("prices.") and {"price", "symbol"} <= msg.keys():
            try:
                market.on_price(msg)
            except (TypeError, ValueError):
                pass
        elif key.startswith("orders."):
            if market.on_order(msg):  # only store orders we haven't seen before
                record(wallets.on_order, msg)
                record(recorder.order, msg)

    def on_tracing(key: str, msg: dict) -> None:
        log.add(TRACING_EXCHANGE, key, msg)
        if key == "position":
            try:
                contacts = tracing.on_position(msg)
            except ValueError:
                return
            for contact in contacts:
                a, b = contact["people"]
                record(recorder.contact, a, b, contact["x"], contact["y"], contact["timestamp"])
        elif key == QUERY_RESPONSE_KEY:
            queries.resolve(msg)  # wake up the web request waiting for this answer

    subscribers = [
        Subscriber(endpoint, CHAT_EXCHANGE, ["room.*", "typing.*"], on_chat, name="web-chat"),
        Subscriber(
            endpoint,
            TRADING_EXCHANGE,
            ["orders.*", "trades.*", "book.*", "prices.*", "cancel.*", "cancelled.*", "round.*"],
            on_trading,
            name="web-trading",
        ),
        Subscriber(
            endpoint,
            TRACING_EXCHANGE,
            ["position", "query", QUERY_RESPONSE_KEY],
            on_tracing,
            name="web-tracing",
        ),
    ]
    for subscriber in subscribers:
        subscriber.start_and_wait()

    publishers = {
        CHAT_EXCHANGE: Publisher(endpoint, CHAT_EXCHANGE),
        TRADING_EXCHANGE: Publisher(endpoint, TRADING_EXCHANGE),
        TRACING_EXCHANGE: Publisher(endpoint, TRACING_EXCHANGE),
    }
    # so orders sent before the exchange starts are not lost
    publishers[TRADING_EXCHANGE].declare_queue(ORDER_QUEUE, ["orders.*", "cancel.*"])

    def publish(exchange: str, key: str, payload: dict, persistent=False) -> None:
        try:
            publishers[exchange].publish(key, payload, persistent=persistent)
        except MiddlewareError as exc:
            raise ApiError(503, "broker_unavailable", str(exc)) from None

    def broker_connected() -> bool:
        return all(subscriber.is_alive() for subscriber in subscribers)

    @app.errorhandler(ApiError)
    def handle_api_error(err: ApiError):
        return jsonify(error={"code": err.code, "message": err.message}), err.status

    @app.errorhandler(404)
    def not_found(_):
        if request.path.startswith("/api/"):
            message = f"no such endpoint: {request.path}"
            return jsonify(error={"code": "not_found", "message": message}), 404
        # the page's JavaScript picks the view from the address
        return render_template("index.html"), 200

    @app.errorhandler(405)
    def bad_method(_):
        message = f"{request.method} is not allowed here"
        return jsonify(error={"code": "method_not_allowed", "message": message}), 405

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/docs")
    def docs():
        return render_template("docs.html")

    @app.get(f"{API}/openapi.json")
    def openapi():
        return jsonify(build_spec())

    @app.get(f"{API}/health")
    def health():
        alive = broker_connected()
        answer = jsonify(
            status="ok" if alive else "degraded",
            broker={"endpoint": endpoint, "connected": alive},
            time=time.time(),
        )
        return answer, (200 if alive else 503)

    @app.get(f"{API}/stats")
    def stats():
        return jsonify(
            **log.stats(),
            broker={"endpoint": endpoint, "connected": broker_connected()},
        )

    @app.get(f"{API}/messages")
    def messages():
        exchange = request.args.get("exchange")
        if exchange and exchange not in publishers:
            raise ApiError(400, "invalid_parameter", "exchange must be chat, trading or tracing")
        recent = log.recent(int_arg("after", 0), exchange, int_arg("limit", 100, 1, 300))
        return jsonify(messages=recent)

    # ---- chat ----

    def room_name(room: str) -> str:
        try:
            return validate_name(room, "room")
        except ValueError as exc:
            raise ApiError(400, "invalid_room", str(exc)) from None

    def chat_user(data: dict) -> tuple[str, str]:
        return acting_user(data), str(data.get("client_id", ""))[:64]

    # private group rooms are stored in the database

    # None for an ordinary public room
    def room_record(room: str):
        statement = select(ChatRoom).where(ChatRoom.name == room)
        return db.session.execute(statement).scalar_one_or_none()

    def room_members(room: str) -> list[RoomMember]:
        statement = select(RoomMember).where(RoomMember.room == room).order_by(RoomMember.added_at)
        return list(db.session.execute(statement).scalars())

    def is_member(room: str, username: str) -> bool:
        statement = select(RoomMember.id).where(
            RoomMember.room == room, func.lower(RoomMember.username) == username.lower()
        )
        return db.session.execute(statement).first() is not None

    def add_member(room: str, username: str, added_by: str = "") -> None:
        member = RoomMember()
        member.room = room
        member.username = username
        member.added_by = added_by
        member.added_at = time.time()
        db.session.add(member)
        db.session.commit()

    def rooms_i_belong_to() -> set:
        statement = select(RoomMember.room).where(
            func.lower(RoomMember.username) == g.user.username.lower()
        )
        return {name for (name,) in db.session.execute(statement)}

    def require_access(room: str):
        record_ = room_record(room)
        if record_ and record_.private and g.get("user") and not is_member(room, g.user.username):
            raise ApiError(
                403,
                "not_a_member",
                f"#{room} is a private group - ask a member to add you or send you an invite link",
            )
        return record_

    @app.get(f"{API}/chat/rooms")
    def list_rooms():
        private_rooms = set()
        for room in db.session.execute(select(ChatRoom)).scalars():
            if room.private:
                private_rooms.add(room.name)
        mine = rooms_i_belong_to() if g.get("user") else set()

        rooms = []
        for room in chat.rooms():
            is_private = room["name"] in private_rooms
            if is_private and g.get("user") and room["name"] not in mine:
                continue  # other people's private groups are invisible
            rooms.append(dict(room, private=is_private))
        return jsonify(rooms=rooms)

    @app.post(f"{API}/chat/rooms")
    def create_room():
        require_admin()
        data = body()
        name = room_name(data.get("name", ""))
        if not data.get("private"):
            chat.ensure_room(name)
            return jsonify(room={"name": name, "private": False}), 201

        existing_names = {room["name"] for room in chat.rooms()}
        if room_record(name) or name in existing_names:
            raise ApiError(409, "room_exists", f"#{name} already exists - choose another name")
        creator = g.user.username if g.get("user") else ""
        new_room = ChatRoom()
        new_room.name = name
        new_room.private = True
        new_room.created_by = creator
        new_room.created_at = time.time()
        db.session.add(new_room)
        db.session.commit()
        if creator:
            add_member(name, creator, creator)
        chat.ensure_room(name)
        return jsonify(room={"name": name, "private": True, "members": [creator]}), 201

    @app.delete(f"{API}/chat/rooms/<room>")
    def delete_room(room):
        require_admin()
        room = existing_room(room)
        if room == DEFAULT_ROOM:
            raise ApiError(400, "default_room", f"#{DEFAULT_ROOM} cannot be deleted")
        recorder.flush()
        db.session.execute(delete(ChatMessage).where(ChatMessage.room == room))
        db.session.execute(delete(RoomMember).where(RoomMember.room == room))
        db.session.execute(delete(ChatRoom).where(ChatRoom.name == room))
        db.session.commit()
        chat.remove_room(room)
        return "", 204

    # ---- admin panel ----

    def admin_user(username: str) -> User:
        user = auth.find_user(username)
        if user is None:
            raise ApiError(404, "unknown_user", f"there is no account called {username}")
        return user

    def counts(column, *where) -> dict:
        statement = select(column, func.count()).group_by(column)
        for condition in where:
            statement = statement.where(condition)
        return {name: number for name, number in db.session.execute(statement)}

    @app.get(f"{API}/admin")
    def admin_overview():
        if not g.get("user"):
            return jsonify(enabled=False)
        require_admin()
        recorder.flush()
        now = time.time()
        orders = counts(Order.username)
        messages = counts(ChatMessage.username, ChatMessage.type == "message")
        bought, sold = counts(Trade.buyer), counts(Trade.seller)
        users = []
        for user in db.session.execute(select(User).order_by(User.created_at)).scalars():
            name = user.username
            if not wallets.has(name):
                open_wallet(user)
            wallet = wallets.summary(name, value_price)
            users.append(dict(
                user.public(),
                role="admin" if is_admin(user) else "member",
                status=user.status or "active",
                online=now - last_seen.get(name, 0) < 60,
                last_seen=last_seen.get(name),
                equity=wallet["equity"], pnl=wallet["pnl"], open_orders=len(wallet["open_orders"]),
                orders=orders.get(name, 0), trades=bought.get(name, 0) + sold.get(name, 0),
                messages=messages.get(name, 0),
            ))
        names = {user["username"] for user in users}

        private = {name for (name,) in db.session.execute(select(ChatRoom.name).where(ChatRoom.private))}
        rooms = [dict(room, private=room["name"] in private, default=room["name"] == DEFAULT_ROOM)
                 for room in chat.rooms()]

        activity = []
        for user in users:
            activity.append({"timestamp": user["created_at"], "username": user["username"], "kind": "account",
                             "text": "created an account"})
            if user["last_login"]:
                activity.append({"timestamp": user["last_login"], "username": user["username"], "kind": "account",
                                 "text": "signed in"})
        recent_orders = select(Order).where(Order.username.in_(names)).order_by(Order.timestamp.desc()).limit(40)
        for o in db.session.execute(recent_orders).scalars():
            activity.append({"timestamp": o.timestamp, "username": o.username, "kind": "trading",
                             "text": f"placed a {o.side.lower()} order: {o.quantity} {o.symbol} at {o.price:,.2f}"})
        recent_messages = (select(ChatMessage).where(ChatMessage.username.in_(names), ChatMessage.type == "message")
                           .order_by(ChatMessage.timestamp.desc()).limit(40))
        for m in db.session.execute(recent_messages).scalars():
            activity.append({"timestamp": m.timestamp, "username": m.username, "kind": "chat",
                             "text": f"wrote in #{m.room}: {m.text[:80]}"})
        activity.sort(key=lambda a: a["timestamp"], reverse=True)

        return jsonify(enabled=True, me=g.user.username, approval=approval_on(),
                       admins_from_settings=bool(admin_names),
                       users=users, rooms=rooms, activity=activity[:60])

    @app.put(f"{API}/admin/users/<username>")
    def admin_set_status(username):
        require_admin()
        status = body().get("status")
        if status not in ("active", "blocked"):
            raise ApiError(400, "invalid_status", "status must be 'active' or 'blocked'")
        user = admin_user(username)
        if is_admin(user):
            raise ApiError(400, "is_admin", "an admin account cannot be blocked")
        user.status = status
        db.session.commit()
        return jsonify(user=dict(user.public(), status=status))

    @app.put(f"{API}/admin/settings")
    def admin_settings():
        require_admin()
        approval = body().get("approval")
        if not isinstance(approval, bool):
            raise ApiError(400, "invalid_setting", "'approval' must be true or false")
        row = db.session.get(Setting, "approval")
        if row is None:
            row = Setting()
            row.key = "approval"
            db.session.add(row)
        row.value = "1" if approval else "0"
        db.session.commit()
        return jsonify(approval=approval)

    @app.get(f"{API}/users")
    def list_usernames():
        names = db.session.execute(select(User.username).order_by(User.username)).scalars()
        return jsonify(users=list(names))

    @app.get(f"{API}/users/<username>")
    def user_profile(username):
        user = auth.find_user(username)
        if not user:
            raise ApiError(404, "unknown_user", f"no account called '{username}'")

        same_name = func.lower(TeamMember.username) == user.username.lower()
        team = db.session.execute(select(TeamMember).where(same_name)).scalar_one_or_none()

        group_query = select(RoomMember.room).where(
            func.lower(RoomMember.username) == user.username.lower()
        )
        groups = [room for (room,) in db.session.execute(group_query)]

        return jsonify(
            username=user.username,
            created_at=user.created_at,
            last_login=user.last_login,
            team=team.to_dict() if team else None,
            groups=sorted(groups),
        )

    @app.post(f"{API}/chat/rooms/<room>/members")
    def add_room_member(room):
        room = room_name(room)
        record_ = require_access(room)
        if not record_ or not record_.private:
            raise ApiError(
                400,
                "public_room",
                f"#{room} is open to everyone - create a group room to choose its members",
            )
        wanted = str(body().get("username", "")).strip()
        user = auth.find_user(wanted) if wanted else None
        if not user:
            raise ApiError(
                404,
                "unknown_user",
                f"nobody called '{wanted}' has an account yet - send them the invite link",
            )
        if is_member(room, user.username):
            raise ApiError(409, "already_member", f"{user.username} is already in #{room}")
        add_member(room, user.username, g.user.username if g.get("user") else "")
        return jsonify(room=room, username=user.username), 201

    @app.delete(f"{API}/chat/rooms/<room>/members/<username>")
    def remove_room_member(room, username):
        room = room_name(room)
        require_access(room)
        statement = select(RoomMember).where(
            RoomMember.room == room, func.lower(RoomMember.username) == username.lower()
        )
        row = db.session.execute(statement).scalar_one_or_none()
        if not row:
            raise ApiError(404, "not_a_member", f"{username} is not a member of #{room}")
        db.session.delete(row)
        db.session.commit()
        return "", 204

    @app.get(f"{API}/chat/rooms/<room>/messages")
    def room_messages(room):
        room = room_name(room)
        require_access(room)
        return jsonify(room=room, messages=chat.messages(room, int_arg("after", 0)))

    @app.post(f"{API}/chat/rooms/<room>/messages")
    def post_message(room):
        room = existing_room(room)
        require_access(room)
        data = body()
        user, client_id = chat_user(data)
        try:
            msg = make_message(room, user, client_id, str(data.get("text", "")))
        except ValueError as exc:
            raise ApiError(400, "invalid_message", str(exc)) from None
        chat.ensure_room(room)
        publish(CHAT_EXCHANGE, room_key(room), msg)  # same message format as chat.py
        return jsonify(message=msg), 201

    @app.post(f"{API}/chat/rooms/<room>/presence")
    def presence(room):
        room = existing_room(room)
        require_access(room)
        data = body()
        user, client_id = chat_user(data)
        status = data.get("status")
        if status not in ("join", "leave"):
            raise ApiError(400, "invalid_status", "status must be 'join' or 'leave'")
        chat.ensure_room(room)
        publish(CHAT_EXCHANGE, room_key(room), make_message(room, user, client_id, msg_type=status))
        return jsonify(room=room, username=user, status=status), 202

    @app.post(f"{API}/chat/rooms/<room>/typing")
    def typing(room):
        room = existing_room(room)
        require_access(room)
        user, client_id = chat_user(body())
        notice = {"room": room, "username": user, "client_id": client_id, "timestamp": time.time()}
        publish(CHAT_EXCHANGE, f"typing.{room}", notice)
        return "", 202

    @app.get(f"{API}/chat/rooms/<room>/members")
    def members(room):
        room = room_name(room)
        record_ = require_access(room)
        is_private = bool(record_ and record_.private)
        simulated_names = chat_users.names()
        online = {member["username"].lower(): member for member in chat.members(room)}

        result = []
        if is_private:
            for row in room_members(room):
                live = online.pop(row.username.lower(), None)  # pop: don't list them twice
                result.append(
                    {
                        "username": row.username,
                        "online": live is not None,
                        "online_since": live["online_since"] if live else None,
                        "member": True,
                        "added_by": row.added_by,
                        "simulated": False,
                    }
                )
        # anyone else online, e.g. a chat.py user
        for member in online.values():
            result.append(
                dict(
                    member,
                    online=True,
                    member=not is_private,
                    simulated=member["username"] in simulated_names,
                )
            )

        result.sort(key=lambda m: (not m["online"], m["username"].lower()))
        return jsonify(
            room=room,
            private=is_private,
            created_by=record_.created_by if record_ else None,
            members=result,
            typing=chat.typing(room),
        )

    # demo chat users (API only)

    @app.get(f"{API}/chat/simulated")
    def list_chat_users():
        return jsonify(users=chat_users.list())

    @app.post(f"{API}/chat/simulated")
    def add_chat_user():
        require_admin()
        data = body()
        try:
            name = validate_name(str(data.get("username", "")).strip(), "username")
        except ValueError as exc:
            raise ApiError(400, "invalid_username", str(exc)) from None
        room = existing_room(str(data.get("room", "general")))
        online = {member["username"].lower() for member in chat.members(room)}
        if name.lower() in online or name in chat_users.names():
            raise ApiError(409, "user_exists", f"'{name}' is already in the chat")
        try:
            info = chat_users.add(name, room)
        except KeyError:
            raise ApiError(409, "user_exists", f"'{name}' is already in the chat") from None
        except MiddlewareError as exc:
            raise ApiError(503, "broker_unavailable", str(exc)) from None
        chat.ensure_room(room)
        return jsonify(user=info), 201

    @app.delete(f"{API}/chat/simulated/<name>")
    def remove_chat_user(name):
        require_admin()
        if not chat_users.remove(name):
            raise ApiError(
                404,
                "not_simulated",
                f"'{name}' was not added from the console (terminal users leave with /quit)",
            )
        return "", 204

    # ---- trading ----

    def symbol_name(symbol: str) -> str:
        try:
            return validate_symbol(symbol)
        except ValueError as exc:
            raise ApiError(400, "invalid_symbol", str(exc)) from None

    def known_symbol(symbol: str) -> str:
        symbol = symbol_name(symbol)
        if not market.has_symbol(symbol):
            raise ApiError(404, "unknown_symbol", f"no orders or trades for {symbol} yet")
        return symbol

    @app.get(f"{API}/trading/symbols")
    def list_symbols():
        return jsonify(symbols=market.symbols())

    @app.get(f"{API}/trading/symbols/<symbol>")
    def symbol_stats(symbol):
        return jsonify(market.stats(known_symbol(symbol)))

    @app.get(f"{API}/trading/symbols/<symbol>/trades")
    def symbol_trades(symbol):
        symbol = known_symbol(symbol)
        return jsonify(symbol=symbol, trades=market.trades(symbol, int_arg("limit", 50, 1, 500)))

    @app.get(f"{API}/trading/symbols/<symbol>/book")
    def symbol_book(symbol):
        return jsonify(market.book(known_symbol(symbol)))

    @app.get(f"{API}/trading/symbols/<symbol>/candles")
    def symbol_candles(symbol):
        symbol = known_symbol(symbol)
        interval = int_arg("interval", 10, 1, 3600)
        limit = int_arg("limit", 60, 1, 500)
        return jsonify(
            symbol=symbol, interval=interval, candles=market.candles(symbol, interval, limit)
        )

    @app.get(f"{API}/trading/feed")
    def price_feed():
        return jsonify(market.feed())

    # the signed-in account's wallet name, or None when accounts are off
    def wallet_name() -> str | None:
        if not g.get("user"):
            return None
        if not wallets.has(g.user.username):
            open_wallet(g.user)
        return g.user.username

    # the price a holding is valued at: the last trade, or the live price before any trade
    def value_price(symbol: str):
        stats = market.stats(symbol)
        return stats["last"] if stats["last"] is not None else stats["reference"]

    @app.get(f"{API}/trading/account")
    def trading_account():
        funded = wallet_name()
        if funded is None:
            return jsonify(enabled=False)
        return jsonify(wallets.summary(funded, value_price))

    @app.post(f"{API}/trading/orders")
    def place_order():
        data = body()
        trader = g.user.username if g.get("user") else data.get("username")
        try:
            order = make_order(
                trader,
                data.get("side"),
                data.get("quantity", 100),
                data.get("price"),
                data.get("symbol") or "XYZ",
                fixed=False,
            )
        except ValueError as exc:
            raise ApiError(400, "invalid_order", str(exc)) from None
        message = order.to_message()

        # an account can only spend the cash and sell the shares it has
        funded = wallet_name()
        if funded:
            try:
                wallets.reserve(message)
            except WalletError as exc:
                raise ApiError(400, exc.code, str(exc)) from None
        # same as sendOrder.py
        try:
            publish(TRADING_EXCHANGE, orders_key(order.symbol), message, persistent=True)
        except ApiError:
            if funded:
                wallets.release(funded, order.order_id)
            raise
        if market.on_order(message):
            record(recorder.order, message)
        # 202: the exchange matches it a moment later
        return jsonify(order=order.to_message(), status="accepted"), 202

    @app.delete(f"{API}/trading/orders/<order_id>")
    def cancel_order(order_id):
        funded = wallet_name()
        order = wallets.open_order(funded, order_id) if funded else None
        if order is None:
            raise ApiError(404, "unknown_order", "you have no waiting order with that id")
        # the exchange owns the book, so it does the cancel and answers on cancelled.<symbol>
        request_message = {
            "order_id": order["order_id"],
            "username": funded,
            "symbol": order["symbol"],
            "timestamp": time.time(),
        }
        publish(TRADING_EXCHANGE, cancel_key(order["symbol"]), request_message, persistent=True)
        return jsonify(order=order, status="cancelling"), 202

    # ---- trading competition ----

    def benchmark_price():
        if not market.has_symbol(BENCHMARK):
            return None
        stats = market.stats(BENCHMARK)
        return stats["reference"] if stats["reference"] is not None else stats["last"]

    def standings() -> list[dict]:
        return wallets.standings(value_price)

    # closes the round, saves the result and tells everyone on round.ended
    def finish_round() -> None:
        with app.app_context():
            result = competition.finish(standings(), benchmark_price())
            if result is None:
                return
            if round_timer["timer"] is not None:
                round_timer["timer"].cancel()
                round_timer["timer"] = None
            db.session.add(CompetitionRound(
                id=result["id"], started_by=result["started_by"], started_at=result["started_at"],
                ended_at=result["ended_at"], seconds=result["seconds"], result=json.dumps(result),
            ))
            db.session.commit()
            try:
                publishers[TRADING_EXCHANGE].publish("round.ended", result)
            except MiddlewareError:
                pass

    @app.get(f"{API}/trading/competition")
    def competition_status():
        if wallet_name() is None:
            return jsonify(enabled=False)
        if competition.due():
            finish_round()
        return jsonify(enabled=True, me=g.user.username,
                       **competition.status(standings(), benchmark_price()))

    @app.post(f"{API}/trading/competition")
    def start_competition():
        require_admin()
        starter = wallet_name()
        if starter is None:
            raise ApiError(400, "accounts_off", "a round needs accounts, and accounts are switched off")
        if competition.due():
            finish_round()
        try:
            seconds = int(body().get("seconds", DEFAULT_LENGTH))
        except (TypeError, ValueError):
            raise ApiError(400, "invalid_round", "seconds must be a number") from None
        try:
            started = competition.start(starter, seconds, benchmark_price())
        except CompetitionError as exc:
            raise ApiError(409 if exc.code == "round_running" else 400, exc.code, str(exc)) from None

        # everyone starts level: waiting orders are withdrawn and every wallet goes back to the start
        now = time.time()
        try:
            for owner, order in wallets.all_open_orders():
                publish(TRADING_EXCHANGE, cancel_key(order["symbol"]), {
                    "order_id": order["order_id"], "username": owner,
                    "symbol": order["symbol"], "timestamp": now,
                }, persistent=True)
            publish(TRADING_EXCHANGE, "round.started", started)
        except ApiError:
            competition.abort()
            raise
        db.session.execute(update(User).values(funded_at=now))
        db.session.commit()
        wallets.reset()

        timer = threading.Timer(seconds, finish_round)
        timer.daemon = True
        timer.start()
        round_timer["timer"] = timer
        return jsonify(enabled=True, me=starter, **competition.status(standings(), benchmark_price())), 201

    @app.get(f"{API}/trading/competition/history")
    def competition_history():
        rows = db.session.execute(
            select(CompetitionRound).order_by(CompetitionRound.id.desc()).limit(int_arg("limit", 10, 1, 50))
        ).scalars()
        return jsonify(rounds=[json.loads(row.result) for row in rows])

    @app.get(f"{API}/trading/portfolios")
    def portfolios():
        return jsonify(traders=market.portfolios())

    @app.get(f"{API}/trading/simulation")
    def get_simulation():
        return jsonify(market_sim.status())

    @app.put(f"{API}/trading/simulation")
    def put_simulation():
        require_admin()
        data = body()
        if not isinstance(data.get("running"), bool):
            raise ApiError(400, "invalid_simulation", "'running' must be true or false")

        if not data["running"]:
            market_sim.stop()
            return jsonify(market_sim.status())

        requested = data.get("symbols") or ["XYZ"]
        symbols = [symbol_name(symbol) for symbol in requested][:5]
        try:
            interval = float(data.get("interval_seconds", 0.8))
        except (TypeError, ValueError):
            raise ApiError(400, "invalid_simulation", "interval_seconds must be a number") from None
        if not 0.1 <= interval <= 10:
            raise ApiError(400, "invalid_simulation", "interval_seconds must be between 0.1 and 10")
        try:
            market_sim.start(symbols, interval)
        except MiddlewareError as exc:
            raise ApiError(503, "broker_unavailable", str(exc)) from None
        return jsonify(market_sim.status())

    # ---- contact tracing ----

    @app.get(f"{API}/tracing/board")
    def board():
        snapshot = tracing.board()
        simulated_names = people.names()
        for person in snapshot["people"]:
            person["simulated"] = person["person"] in simulated_names
        return jsonify(snapshot)

    @app.get(f"{API}/tracing/stats")
    def tracing_stats():
        return jsonify(tracing.stats())

    @app.get(f"{API}/tracing/heatmap")
    def heatmap():
        return jsonify(tracing.heatmap())

    @app.get(f"{API}/tracing/events")
    def events():
        return jsonify(events=tracing.events(int_arg("after", 0)))

    @app.get(f"{API}/tracing/graph")
    def graph():
        return jsonify(tracing.graph())

    @app.get(f"{API}/tracing/people")
    def list_people():
        snapshot = tracing.board()
        simulated_names = people.names()
        result = []
        for person in snapshot["people"]:
            result.append(
                {
                    "person": person["person"],
                    "x": person["x"],
                    "y": person["y"],
                    "contacts": person["contacts"],
                    "simulated": person["person"] in simulated_names,
                }
            )
        return jsonify(people=result)

    @app.post(f"{API}/tracing/people")
    def add_person():
        require_admin()
        data = body()
        try:
            name = validate_person(data.get("person", ""))
            size = validate_size(data.get("board_size", default_size))
            interval = parse_speed(data.get("speed", "normal"))
        except ValueError as exc:
            raise ApiError(400, "invalid_person", str(exc)) from None
        if name in tracing.board_names():
            raise ApiError(409, "person_exists", f"'{name}' is already on the board")
        try:
            info = people.add(name, size, interval)
        except KeyError:
            raise ApiError(409, "person_exists", f"'{name}' is already on the board") from None
        except MiddlewareError as exc:
            raise ApiError(503, "broker_unavailable", str(exc)) from None
        return jsonify(person=info), 201

    @app.delete(f"{API}/tracing/people/<name>")
    def remove_person(name):
        require_admin()
        if not people.remove(name):
            raise ApiError(
                404,
                "not_simulated",
                f"'{name}' was not added from the console "
                "(stop command-line people with Ctrl+C)",
            )
        return "", 204

    @app.get(f"{API}/tracing/people/<name>/contacts")
    def person_contacts(name):
        # same as query.py: publish, then wait for the matching answer
        try:
            query = make_query(name)
        except ValueError as exc:
            raise ApiError(400, "invalid_person", str(exc)) from None

        event, result = queries.register(query["request_id"])  # start waiting first
        try:
            publish(TRACING_EXCHANGE, QUERY_KEY, query)
        except ApiError:
            queries.discard(query["request_id"])
            raise

        if not event.wait(TRACKER_TIMEOUT):
            queries.discard(query["request_id"])
            raise ApiError(
                504,
                "tracker_timeout",
                "the tracker did not answer - is tracker.py running?",
            )
        if not result.get("known"):
            raise ApiError(404, "unknown_person", f"'{name}' has never been on the board")
        return jsonify(
            person=result["person"],
            names=result["names"],
            contacts=result["contacts"],
            answered_by="tracker",
        )

    # ---- invite links, team page, records page ----

    # signed-out visitors go through /login and come back here
    @app.get("/join/<room>")
    def join_room(room):
        try:
            room = validate_name(room, "room")
        except ValueError:
            return redirect("/#/chat")
        if not chat.has_room(room):
            return redirect("/#/chat")
        record_ = room_record(room)
        if record_ and record_.private and g.get("user") and not is_member(room, g.user.username):
            add_member(room, g.user.username, "invite link")  # the link IS the invitation
        chat.ensure_room(room)
        return redirect(f"/#/chat/{room}")

    @app.get(f"{API}/share")
    def share_info():
        urls = app.config["SHARE_URLS"]
        return jsonify(
            shared=bool(urls) or app.config["PUBLIC"],
            public=app.config["PUBLIC"],
            base_urls=urls or [request.host_url.rstrip("/")],
            invite_code=app.config["INVITE_CODE"],  # only signed-in users get this far
        )

    # team page

    def team_fields(data: dict) -> dict:

        def text(key, limit):
            value = str(data.get(key) or "").strip()
            if len(value) > limit:
                raise ApiError(400, f"invalid_{key}", f"{key} must be at most {limit} characters")
            return value

        fields = {
            "name": text("name", 80),
            "student_id": text("student_id", 20),
            "email": text("email", 120),
            "phone": text("phone", 30),
            "role": text("role", 80),
            "username": text("username", 32),
        }
        if not fields["name"]:
            raise ApiError(400, "invalid_name", "name is required")
        if fields["student_id"] and not STUDENT_ID_RE.match(fields["student_id"]):
            raise ApiError(400, "invalid_student_id", "student ID: letters, digits or -")
        if fields["email"] and not EMAIL_RE.match(fields["email"]):
            raise ApiError(400, "invalid_email", "that doesn't look like an email address")
        if fields["username"]:
            user = auth.find_user(fields["username"])
            if not user:
                raise ApiError(400, "unknown_user", f"no account called '{fields['username']}'")
            fields["username"] = user.username
        if fields["phone"] and not PHONE_RE.match(fields["phone"]):
            raise ApiError(400, "invalid_phone", "phone: digits, spaces, +, ( ) or -")
        return fields

    def team_member(member_id: int) -> TeamMember:
        member = db.session.get(TeamMember, member_id)
        if member is None:
            raise ApiError(404, "unknown_member", f"no team member {member_id}")
        return member

    @app.get(f"{API}/team")
    def list_team():
        team = db.session.execute(select(TeamMember).order_by(TeamMember.id)).scalars()
        return jsonify(members=[member.to_dict() for member in team])

    @app.post(f"{API}/team")
    def add_team_member():
        require_admin()
        member = TeamMember()
        for key, value in team_fields(body()).items():
            setattr(member, key, value)
        member.created_at = time.time()
        db.session.add(member)
        db.session.commit()
        return jsonify(member=member.to_dict()), 201

    @app.put(f"{API}/team/<int:member_id>")
    def update_team_member(member_id):
        require_admin()
        member = team_member(member_id)
        for key, value in team_fields(body()).items():
            setattr(member, key, value)
        db.session.commit()
        return jsonify(member=member.to_dict())

    @app.delete(f"{API}/team/<int:member_id>")
    def delete_team_member(member_id):
        require_admin()
        db.session.delete(team_member(member_id))
        db.session.commit()
        return "", 204

    # records page

    def record_kind(kind: str):
        if kind not in RECORD_KINDS:
            raise ApiError(
                404,
                "unknown_kind",
                f"no such record type '{kind}' (use: {', '.join(RECORD_KINDS)})",
            )
        return RECORD_KINDS[kind]

    # ?q= searches, ?room= ?symbol= ?username= ?side= ?type= match exactly, ?since= is a time
    def record_query(kind: str):
        model, searchable_columns, order_column = record_kind(kind)
        statement = select(model)

        search = (request.args.get("q") or "").strip()[:64]
        if search:
            pattern = f"%{search}%"
            conditions = [getattr(model, column).ilike(pattern) for column in searchable_columns]
            statement = statement.where(or_(*conditions))

        for column in ("room", "symbol", "username", "side", "type"):
            value = request.args.get(column)
            if value and hasattr(model, column):
                statement = statement.where(getattr(model, column) == value)

        since = request.args.get("since")
        if since:
            try:
                statement = statement.where(order_column >= float(since))
            except ValueError:
                raise ApiError(
                    400, "invalid_parameter", "'since' must be a Unix timestamp"
                ) from None
        return statement, order_column

    def database_info() -> dict:
        url = db.engine.url
        info = {"engine": url.get_backend_name(), "database": url.database}
        if url.get_backend_name() == "sqlite" and url.database:
            path = url.database
            # WAL mode keeps recent changes in a second file
            size = 0
            for file in (path, path + "-wal"):
                if os.path.exists(file):
                    size += os.path.getsize(file)
            info["size_bytes"] = size
            info["database"] = os.path.relpath(path, ROOT) if path.startswith(ROOT) else path
        return info

    @app.get(f"{API}/records")
    def records_summary():
        counts = {}
        for kind, (model, _searchable, _order) in RECORD_KINDS.items():
            counts[kind] = db.session.scalar(select(func.count()).select_from(model))
        return jsonify(
            counts=counts,
            accounts=db.session.scalar(select(func.count()).select_from(User)),
            database=database_info(),
            recorder={
                "written": recorder.written,
                "pending": recorder.pending(),
                "dropped": recorder.dropped,
            },
            restored_on_startup=restored,
        )

    @app.get(f"{API}/records/<kind>")
    def list_records(kind):
        statement, order_column = record_query(kind)
        total = db.session.scalar(select(func.count()).select_from(statement.subquery()))
        limit = int_arg("limit", 50, 1, 500)
        offset = int_arg("offset", 0)
        if request.args.get("order") == "asc":
            sort = order_column.asc()
        else:
            sort = order_column.desc()
        rows = db.session.execute(statement.order_by(sort).limit(limit).offset(offset)).scalars()
        return jsonify(
            kind=kind,
            total=total,
            limit=limit,
            offset=offset,
            items=[row.to_dict() for row in rows],
        )

    @app.get(f"{API}/records/<kind>/export.csv")
    def export_records(kind):
        statement, order_column = record_query(kind)
        model = RECORD_KINDS[kind][0]
        columns = [column.name for column in model.__table__.columns]

        # streamed row by row, so a big export uses little memory
        def rows():
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow(columns)
            yield buffer.getvalue()
            with app.app_context():
                result = db.session.execute(
                    statement.order_by(order_column.asc()).execution_options(yield_per=1000)
                ).scalars()
                for row in result:
                    buffer.seek(0)
                    buffer.truncate()
                    writer.writerow([getattr(row, column) for column in columns])
                    yield buffer.getvalue()

        return Response(
            rows(),
            mimetype="text/csv",
            headers={"Content-Disposition": f"attachment; filename=pbt205_{kind}.csv"},
        )

    @app.delete(f"{API}/records")
    def clear_records():
        require_admin()
        kind = request.args.get("kind")
        kinds = [kind] if kind else list(RECORD_KINDS)
        for each in kinds:
            record_kind(each)  # 404 for an unknown kind, before deleting anything
        recorder.flush()  # finish writing what's queued, so it isn't saved after the delete
        for each in kinds:
            db.session.execute(delete(RECORD_KINDS[each][0]))
        db.session.commit()
        # keep the live views in step with the database
        if "messages" in kinds:
            chat.clear()
        if "trades" in kinds:
            market.clear()
            # the trades are gone, so every wallet starts again
            db.session.execute(update(User).values(funded_at=time.time()))
            db.session.commit()
            wallets.reset()
        if "contacts" in kinds:
            tracing.clear()
        return "", 204

    def shutdown():
        if round_timer["timer"] is not None:
            round_timer["timer"].cancel()
        market_sim.stop()
        people.stop_all()
        chat_users.stop_all()
        recorder.stop()
        with app.app_context():
            db.engine.dispose()

    app.config["shutdown"] = shutdown
    app.config["finish_round"] = finish_round
    app.config["competition"] = competition
    return app


# ---------- command line ----------


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="PBT205 web console and REST API")
    parser.add_argument("endpoint", help="RabbitMQ endpoint, host:port or port")
    parser.add_argument("--port", type=int, default=8000, help="web port (default 8000)")
    parser.add_argument("--size", default=DEFAULT_SIZE, help="default board size")
    parser.add_argument(
        "--share",
        action="store_true",
        help="let other computers on the same network open the console (and invite links)",
    )
    parser.add_argument(
        "--no-login",
        action="store_true",
        help="switch accounts off (anyone can use the console without signing in)",
    )
    parser.add_argument(
        "--database",
        help="SQLAlchemy database URL (default: $DATABASE_URL or data/pbt205.db)",
    )
    parser.add_argument(
        "--public",
        action="store_true",
        help="run behind an HTTPS tunnel/proxy for internet access (used by start.py --online)",
    )
    args = parser.parse_args(argv)
    if args.public and args.share:
        parser.error("--public and --share can't be used together")
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("werkzeug").setLevel(logging.ERROR)

    try:
        app = create_app(
            args.endpoint,
            validate_size(args.size),
            args.database,
            login_required=not args.no_login,
            public=args.public,
        )
    except (MiddlewareError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.public:
        print(f"Online mode: new accounts need the invite code {app.config['INVITE_CODE']}")
    print(f"Database: {app.config['SQLALCHEMY_DATABASE_URI']}   restored {app.config['restored']}")
    print(
        f"Web console: http://localhost:{args.port}   "
        f"API docs: http://localhost:{args.port}/api/docs"
    )

    host = "127.0.0.1"
    if args.share:
        host = "0.0.0.0"
        app.config["SHARE_URLS"] = [f"http://{ip}:{args.port}" for ip in lan_addresses()]
        for url in app.config["SHARE_URLS"] or ["(no network address found)"]:
            print(f"Shared on your network: {url}   invite link: {url}/join/general")

    # only the first Ctrl+C / SIGTERM counts, so the clean-up can finish
    stopping = []

    def stop_once(_signum, _frame):
        if not stopping:
            stopping.append(True)
            raise KeyboardInterrupt

    signal.signal(signal.SIGINT, stop_once)
    signal.signal(signal.SIGTERM, stop_once)

    try:
        if args.public:
            # a production server, bound to this computer only; the tunnel connects to it
            from waitress import serve

            serve(
                app,
                host="127.0.0.1",
                port=args.port,
                threads=16,
                ident="pbt205",
                # keep the tunnel's X-Forwarded-* headers for ProxyFix
                clear_untrusted_proxy_headers=False,
            )
        else:
            app.run(host=host, port=args.port, threaded=True)
    except KeyboardInterrupt:
        pass
    finally:
        app.config["shutdown"]()
    return 0


if __name__ == "__main__":
    sys.exit(main())