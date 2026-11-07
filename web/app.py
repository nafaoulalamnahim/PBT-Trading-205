#!/usr/bin/env python3
# app.py - the website and its REST api (flask)
# run: python3 -m web.app <endpoint> [--port 8000]
#
# - every page sends what you do to RabbitMQ (same as chat.py / sendOrder.py)
# - it also listens to all 3 exchanges to keep the live data in state.py up to date
# - every api address starts with /api/v1, errors look like {"error": {"code", "message"}}
# - all endpoints are listed at /api/docs

from __future__ import annotations

import argparse
import csv
import io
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

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import (
    Flask,
    Response,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from sqlalchemy import delete, func, or_, select
from werkzeug.middleware.proxy_fix import ProxyFix

from common.mq import (
    MiddlewareError,
    Publisher,
    Subscriber,
)
from task1_chat.chat_core import (
    EXCHANGE as CHAT_EXCHANGE,
    make_message,
    parse_message,
    room_key,
    validate_name,
)
from task2_trading.order_book import (
    EXCHANGE as TRADING_EXCHANGE,
    ORDER_QUEUE,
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
    RoomMember,
    TeamMember,
    User,
    db,
)
from web.openapi import build_spec
from web.recorder import Recorder, enable_sqlite_wal, load_history
from web.simulation import ChatSimulator, MarketSimulator, PeopleSimulator
from web.state import ChatState, MarketState, MessageLog, TracingState

API = "/api/v1"
TRACKER_TIMEOUT = 5.0
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DATABASE = os.path.join(ROOT, "data", "pbt205.db")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^[0-9+()\- ]{6,30}$")
STUDENT_ID_RE = re.compile(r"^[A-Za-z0-9\-]{1,20}$")


# =============================================================================
# SMALL HELPERS (used by the endpoints further down)
# =============================================================================


# which database to use: the argument, then $DATABASE_URL, then data/pbt205.db (SQLite)
def database_url(url: str | None = None) -> str:
    url = url or os.environ.get("DATABASE_URL")
    if url:
        return url
    os.makedirs(os.path.dirname(DEFAULT_DATABASE), exist_ok=True)
    return "sqlite:///" + DEFAULT_DATABASE


# raise this inside an endpoint to send a JSON error back to the browser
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


# matches the tracker's answers to the web requests waiting for them
# a request asks "who did alice meet?" then waits (register),
# the answer comes later on the RabbitMQ thread (resolve) and wakes it up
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
            slot = self._waiting.pop(msg.get("request_id"), None)
        if slot:
            event, answer = slot
            answer.update(msg)
            event.set()

    # stop waiting (the request gave up)
    def discard(self, request_id: str) -> None:
        with self._lock:
            self._waiting.pop(request_id, None)


# this computer's address(es) on the local network, e.g. 192.168.1.20
def lan_addresses() -> list[str]:
    found = []
    # Trick: "connecting" a UDP socket sends nothing, but tells us which of our
    # addresses the computer would use to reach the outside world.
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
    # dict.fromkeys removes duplicates but keeps the order; 127.x is "this computer only".
    return [address for address in dict.fromkeys(found) if not address.startswith("127.")]


# read data/<filename>, creating it with make_value() the first time
def _read_or_create_secret_file(filename: str, make_value) -> str:
    path = os.path.join(ROOT, "data", filename)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not os.path.exists(path):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(make_value())
    with open(path) as f:
        return f.read().strip()


# the key that signs the sign-in cookie: the argument, then $SECRET_KEY, then a random key
# kept in data/secret_key (so people stay signed in after a restart)
def secret_key(key: str | None = None) -> str:
    key = key or os.environ.get("SECRET_KEY")
    if key:
        return key
    return _read_or_create_secret_file("secret_key", lambda: secrets.token_hex(32))


INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I - easy to read out


# the code new members need in online mode: $PBT205_INVITE_CODE, or a random code kept in
# data/invite_code (delete that file to get a new one)
def invite_code() -> str:
    code = os.environ.get("PBT205_INVITE_CODE", "").strip()
    if code:
        return code

    def new_code() -> str:
        letters = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(8))
        return f"{letters[:4]}-{letters[4:]}"  # e.g. MQXS-W5EU

    return _read_or_create_secret_file("invite_code", new_code)


# =============================================================================
# THE APP
# Everything below lives inside create_app(), so that each app (the real one,
# or one made by a test) has its own state, database and RabbitMQ connections.
# =============================================================================


# build the website
def create_app(
    endpoint: str,
    default_size: int = DEFAULT_SIZE,
    database: str | None = None,
    login_required: bool = True,
    secret: str | None = None,
    public: bool = False,
    invite: str | None = None,
) -> Flask:
    if public and not login_required:
        raise ValueError("an online console must keep sign-in switched on")

    # =========================================================================
    # 1. SETTINGS AND SECURITY HEADERS
    # =========================================================================
    app = Flask(__name__)
    app.json.sort_keys = False

    if invite is not None:
        required_invite = invite
    elif public:
        required_invite = invite_code()
    else:
        required_invite = None

    app.config.update(
        SQLALCHEMY_DATABASE_URI=database_url(database),
        SECRET_KEY=secret_key(secret),
        LOGIN_REQUIRED=login_required,
        SHARE_URLS=[],  # filled in by main() with --share
        PUBLIC=public,
        INVITE_CODE=required_invite,
        SESSION_COOKIE_HTTPONLY=True,  # JavaScript can't read the sign-in cookie
        SESSION_COOKIE_SAMESITE="Lax",  # other websites can't use it
        SESSION_COOKIE_SECURE=public,  # online: only ever sent over https
        PERMANENT_SESSION_LIFETIME=timedelta(days=14),  # "keep me signed in"
    )
    if public:
        # Trust exactly ONE proxy (the tunnel) to tell us the visitor's address,
        # whether they used https, and which host name they typed.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    # added to every answer the website sends
    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        if public:
            # "always use https for this site for the next year"
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return resp

    log = MessageLog()
    chat = ChatState()
    market = MarketState()
    tracing = TracingState(default_size)
    queries = TrackerQueries()

    def last_traded_price(symbol):
        return market.stats(symbol)["last"] if market.has_symbol(symbol) else None

    market_sim = MarketSimulator(endpoint, last_traded_price)
    people = PeopleSimulator(endpoint)
    chat_users = ChatSimulator(endpoint)

    # =========================================================================
    # 2. THE DATABASE AND HISTORY
    # Loaded BEFORE we start listening, so the old history comes first and new
    # live messages are added after it.
    # =========================================================================
    db.init_app(app)
    with app.app_context():
        enable_sqlite_wal(db.engine)
        db.create_all()
        ensure_columns()  # databases from an earlier version get the new columns
        restored = load_history(chat, market, tracing)
        for (saved_room,) in db.session.execute(select(ChatRoom.name)):
            chat.ensure_room(saved_room)
    recorder = Recorder(app)
    app.config["restored"] = restored
    app.config["recorder"] = recorder

    # =========================================================================
    # 3. ACCOUNTS – every page needs a signed-in user (except the public ones)
    # =========================================================================
    app.register_blueprint(auth.bp)  # adds /login, /register, /logout, /api/v1/auth/...

    # runs BEFORE every request. Returning something stops the request there
    @app.before_request
    def require_sign_in():
        g.user = auth.load_user()
        if g.user or not app.config["LOGIN_REQUIRED"]:
            return None
        path = request.path
        if path in auth.PUBLIC_PATHS or path.startswith("/static/"):
            return None
        if path.startswith("/api/"):
            return jsonify(error={"code": "unauthorized", "message": "sign in first"}), 401
        # remember the page they wanted, so we can send them back after login
        target = path
        if request.query_string:
            target = request.full_path.rstrip("?")
        return redirect(url_for("auth.login_page", next=target))

    # values every HTML template can use
    @app.context_processor
    def account():
        user = g.get("user")
        return {
            "current_user": user,
            "csrf": auth.csrf_token() if user else "",
        }

    # who is doing this?
    def acting_user(data: dict, field: str = "username") -> str:
        if g.get("user"):
            return g.user.username
        try:
            return validate_name(data.get(field, ""), field)
        except ValueError as exc:
            raise ApiError(400, f"invalid_{field}", str(exc)) from None

    # save something via the recorder; a malformed message is shown live but not stored
    def record(save_function, *args) -> None:
        try:
            save_function(*args)
        except (KeyError, TypeError, ValueError):
            pass

    # =========================================================================
    # 4. LISTENING TO RABBITMQ – one handler per exchange
    # These run on the subscriber threads, for every message on every topic.
    # =========================================================================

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
        # {...} <= msg.keys() means "all of these keys are in the message"
        if key.startswith("trades.") and {"price", "symbol", "quantity"} <= msg.keys():
            market.on_trade(msg)
            record(recorder.trade, msg)
        elif key.startswith("book.") and "symbol" in msg:
            market.on_book(msg)
        elif key.startswith("orders."):
            if market.on_order(msg):  # only store orders we haven't seen before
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
            ["orders.*", "trades.*", "book.*"],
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
    # Make sure the exchange's order queue exists, so no order is lost.
    publishers[TRADING_EXCHANGE].declare_queue(ORDER_QUEUE, ["orders.*"])

    # send a message; if RabbitMQ is down, answer the browser with a 503 error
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
        # Any other address: show the page and let its JavaScript pick the right view.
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

    # =========================================================================
    # 5. CHAT
    # =========================================================================

    def room_name(room: str) -> str:
        try:
            return validate_name(room, "room")
        except ValueError as exc:
            raise ApiError(400, "invalid_room", str(exc)) from None

    # (who is chatting, the id of their browser window)
    def chat_user(data: dict) -> tuple[str, str]:
        return acting_user(data), str(data.get("client_id", ""))[:64]

    # ---- Private group rooms (stored in the database) -------------------------------

    # the room's database row, or None for an ordinary public room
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
        member = RoomMember(room=room, username=username, added_by=added_by, added_at=time.time())
        db.session.add(member)
        db.session.commit()

    def rooms_i_belong_to() -> set:
        statement = select(RoomMember.room).where(
            func.lower(RoomMember.username) == g.user.username.lower()
        )
        return {name for (name,) in db.session.execute(statement)}

    # stop anyone who isn't a member of a private room (when accounts are on)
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
        data = body()
        name = room_name(data.get("name", ""))
        if not data.get("private"):
            chat.ensure_room(name)
            return jsonify(room={"name": name, "private": False}), 201

        existing_names = {room["name"] for room in chat.rooms()}
        if room_record(name) or name in existing_names:
            raise ApiError(409, "room_exists", f"#{name} already exists - choose another name")
        creator = g.user.username if g.get("user") else ""
        db.session.add(
            ChatRoom(name=name, private=True, created_by=creator, created_at=time.time())
        )
        db.session.commit()
        if creator:
            add_member(name, creator, creator)
        chat.ensure_room(name)
        return jsonify(room={"name": name, "private": True, "members": [creator]}), 201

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
        room = room_name(room)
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
        room = room_name(room)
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
        room = room_name(room)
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
        # Anyone else in the room right now (e.g. someone using chat.py in a terminal).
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

    # ---- Demo chat users (API only; the page no longer shows them) -------------------

    @app.get(f"{API}/chat/simulated")
    def list_chat_users():
        return jsonify(users=chat_users.list())

    @app.post(f"{API}/chat/simulated")
    def add_chat_user():
        data = body()
        try:
            name = validate_name(str(data.get("username", "")).strip(), "username")
        except ValueError as exc:
            raise ApiError(400, "invalid_username", str(exc)) from None
        room = room_name(str(data.get("room", "general")))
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
        if not chat_users.remove(name):
            raise ApiError(
                404,
                "not_simulated",
                f"'{name}' was not added from the console (terminal users leave with /quit)",
            )
        return "", 204

    # =========================================================================
    # 6. TRADING
    # =========================================================================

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
            )
        except ValueError as exc:
            raise ApiError(400, "invalid_order", str(exc)) from None
        # Exactly what sendOrder.py does: a persistent message to orders.<SYMBOL>.
        publish(TRADING_EXCHANGE, orders_key(order.symbol), order.to_message(), persistent=True)
        if market.on_order(order.to_message()):
            record(recorder.order, order.to_message())
        # 202 Accepted: the EXCHANGE program will match it, a moment later.
        return jsonify(order=order.to_message(), status="accepted"), 202

    @app.get(f"{API}/trading/portfolios")
    def portfolios():
        return jsonify(traders=market.portfolios())

    @app.get(f"{API}/trading/simulation")
    def get_simulation():
        return jsonify(market_sim.status())

    @app.put(f"{API}/trading/simulation")
    def put_simulation():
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

    # =========================================================================
    # 7. CONTACT TRACING
    # =========================================================================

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
        # This works exactly like query.py: publish to 'query', wait for the
        # matching answer on 'query-response'.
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

    # =========================================================================
    # 8. INVITE LINKS, THE TEAM PAGE AND THE RECORDS PAGE
    # =========================================================================

    # GET /join/<room>  ->  an invite link. Signed-out visitors sign in first
    # (require_sign_in sends them to /login) and come back here afterwards.
    @app.get("/join/<room>")
    def join_room(room):
        try:
            room = validate_name(room, "room")
        except ValueError:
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

    # ---- Team page -----------------------------------------------------------------

    # check and clean the fields of a team member, or raise a 400 error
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
        member = TeamMember(**team_fields(body()), created_at=time.time())
        db.session.add(member)
        db.session.commit()
        return jsonify(member=member.to_dict()), 201

    @app.put(f"{API}/team/<int:member_id>")
    def update_team_member(member_id):
        member = team_member(member_id)
        for key, value in team_fields(body()).items():
            setattr(member, key, value)
        db.session.commit()
        return jsonify(member=member.to_dict())

    @app.delete(f"{API}/team/<int:member_id>")
    def delete_team_member(member_id):
        db.session.delete(team_member(member_id))
        db.session.commit()
        return "", 204

    # ---- Records page (the stored history) -------------------------------------------

    def record_kind(kind: str):
        if kind not in RECORD_KINDS:
            raise ApiError(
                404,
                "unknown_kind",
                f"no such record type '{kind}' (use: {', '.join(RECORD_KINDS)})",
            )
        return RECORD_KINDS[kind]

    # build the database query for the Records page from the URL's filters: ?q=word (search),
    # ?room= ?symbol= ?username= ?side= ?type= (exact), ?since=time
    def record_query(kind: str):
        model, searchable_columns, order_column = record_kind(kind)
        statement = select(model)

        # ?q= : the word may appear in ANY of the searchable columns (ilike = ignore case)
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

    # which database we use, and (for SQLite) how big the file is
    def database_info() -> dict:
        url = db.engine.url
        info = {"engine": url.get_backend_name(), "database": url.database}
        if url.get_backend_name() == "sqlite" and url.database:
            path = url.database
            # In WAL mode recent changes live in a second file, "<name>-wal" - count both.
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

        # A GENERATOR: it hands the file over line by line (yield) instead of
        # building it all in memory - so even a huge export uses little memory.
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
        kind = request.args.get("kind")
        kinds = [kind] if kind else list(RECORD_KINDS)
        for each in kinds:
            record_kind(each)  # 404 for an unknown kind, before deleting anything
        recorder.flush()  # finish writing what's queued, so it isn't saved after the delete
        for each in kinds:
            db.session.execute(delete(RECORD_KINDS[each][0]))
        db.session.commit()
        # Clear the live views too, so the pages match the database.
        if "messages" in kinds:
            chat.clear()
        if "trades" in kinds or "orders" in kinds:
            market.clear()
        if "contacts" in kinds:
            tracing.clear()
        return "", 204

    # stop the simulators, write anything still queued, close the database
    def shutdown():
        market_sim.stop()
        people.stop_all()
        chat_users.stop_all()
        recorder.stop()
        with app.app_context():
            db.engine.dispose()

    app.config["shutdown"] = shutdown
    return app


# =============================================================================
# RUNNING THE WEBSITE FROM THE COMMAND LINE
# =============================================================================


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

    # 127.0.0.1 = only this computer can connect; 0.0.0.0 = the whole network can.
    host = "127.0.0.1"
    if args.share:
        host = "0.0.0.0"
        app.config["SHARE_URLS"] = [f"http://{ip}:{args.port}" for ip in lan_addresses()]
        for url in app.config["SHARE_URLS"] or ["(no network address found)"]:
            print(f"Shared on your network: {url}   invite link: {url}/join/general")

    # The FIRST Ctrl+C / SIGTERM stops the server. Any further ones (start.py and
    # the terminal can both send one) are ignored, so the clean-up can finish.
    stopping = []

    def stop_once(_signum, _frame):
        if not stopping:
            stopping.append(True)
            raise KeyboardInterrupt

    signal.signal(signal.SIGINT, stop_once)
    signal.signal(signal.SIGTERM, stop_once)

    try:
        if args.public:
            # Flask's built-in server is for development only. On the internet we
            # use Waitress, a production server - still reachable from THIS
            # computer only; the tunnel is the one thing that connects to it.
            from waitress import serve

            serve(
                app,
                host="127.0.0.1",
                port=args.port,
                threads=16,
                ident="pbt205",
                # Keep the tunnel's X-Forwarded-* headers for ProxyFix (Waitress
                # would remove them otherwise). Safe: only this computer can connect.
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
