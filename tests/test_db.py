# tests for the database (web/models.py, web/recorder.py)

import time

import pytest
from flask import Flask

from conftest import BROKER, broker_available, requires_broker
from web.models import ChatMessage, Contact, Order, Trade, db
from web.recorder import Recorder, enable_sqlite_wal, load_history
from web.state import ChatState, MarketState, TracingState


# ---------- helpers ----------

# a small app with an empty database per test
@pytest.fixture()
def db_app(tmp_path):
    app = Flask(__name__)
    app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{tmp_path / 'unit.db'}"
    db.init_app(app)

    with app.app_context():
        enable_sqlite_wal(db.engine)
        db.create_all()

    rec = Recorder(app)
    yield app, rec
    rec.stop()


def order(oid, sym="XYZ", side="BUY", user="alice", price=10.0):
    return {
        "order_id": oid,
        "username": user,
        "side": side,
        "quantity": 100,
        "price": price,
        "symbol": sym,
        "timestamp": time.time(),
    }


def trade(tid, price, ts, sym="XYZ"):
    return {
        "trade_id": tid,
        "symbol": sym,
        "price": price,
        "quantity": 100,
        "buyer": "bob",
        "seller": "carol",
        "timestamp": ts,
    }


def chat(kind, text, ts, room="general"):
    return {
        "room": room,
        "username": "alice",
        "client_id": "c",
        "type": kind,
        "text": text,
        "timestamp": ts,
    }


# ---------- unit tests (no RabbitMQ) ----------

def test_recorder_saves_everything(db_app):
    app, rec = db_app
    now = time.time()

    rec.chat(chat("message", "hi", now))
    rec.order(order("O-1"))
    rec.trade(trade("T-1", 10.5, now))
    rec.contact("ann", "ben", 2, 3, now)
    rec.flush()

    with app.app_context():
        assert db.session.query(ChatMessage).one().text == "hi"
        assert db.session.query(Order).one().order_id == "O-1"
        assert db.session.query(Trade).one().price == 10.5

        c = db.session.query(Contact).one()
        assert c.person_a == "ann"
        assert c.person_b == "ben"
        assert c.x == 2
        assert c.y == 3

    assert rec.written == 4
    assert rec.dropped == 0


def test_duplicates_saved_once(db_app):
    app, rec = db_app

    rec.order(order("O-1"))
    rec.order(order("O-1"))
    rec.trade(trade("T-1", 10, time.time()))
    rec.flush()

    rec.trade(trade("T-1", 10, time.time()))
    rec.flush()

    with app.app_context():
        assert db.session.query(Order).count() == 1
        assert db.session.query(Trade).count() == 1


def test_bad_record_does_not_stop_recorder(db_app):
    app, rec = db_app

    rec._put(Trade, {"trade_id": "bad"})   # missing columns
    rec.flush()

    rec.trade(trade("T-2", 11, time.time()))
    rec.flush()

    with app.app_context():
        assert db.session.query(Trade).count() == 1


def test_history_is_loaded_back(db_app):
    app, rec = db_app
    t0 = time.time() - 100

    rec.chat(chat("join", "", t0, room="study"))
    rec.chat(chat("message", "m1", t0 + 1, room="study"))
    rec.chat(chat("message", "m2", t0 + 2, room="study"))
    rec.chat(chat("leave", "", t0 + 3, room="study"))

    rec.trade(trade("T-0", 10.0, t0))
    rec.trade(trade("T-1", 10.2, t0 + 1))
    rec.trade(trade("T-2", 10.1, t0 + 2))

    rec.order(order("O-1"))
    rec.order(order("O-2"))
    rec.contact("ann", "ben", 1, 1, t0)
    rec.contact("ben", "ann", 1, 2, t0 + 1)
    rec.flush()

    chat_state = ChatState()
    market = MarketState()
    tracing = TracingState()
    with app.app_context():
        loaded = load_history(chat_state, market, tracing)

    assert loaded == {"messages": 4, "trades": 3, "contacts": 2}

    texts = [m["text"] for m in chat_state.messages("study") if m["type"] == "message"]
    assert texts == ["m1", "m2"]
    assert chat_state.members("study") == []   # nobody is online after a restart

    stats = market.stats("XYZ")
    assert stats["last"] == 10.1
    assert stats["trades"] == 3
    assert stats["orders_received"] == 2

    assert tracing.stats()["contacts_logged"] == 2
    assert tracing.graph()["edges"] == [{"source": "ann", "target": "ben", "contacts": 2}]
    assert len(tracing.events()) == 2


def test_order_counted_once():
    m = MarketState()

    assert m.on_order(order("O-9")) is True
    assert m.on_order(order("O-9")) is False
    assert m.stats("XYZ")["orders_received"] == 1


def test_position_gives_new_contacts():
    t = TracingState()
    base = {"session": "s", "width": 10, "height": 10, "timestamp": time.time()}

    t.on_position(dict(base, person="ann", status="start", x=1, y=1, seq=1))
    new = t.on_position(dict(base, person="ben", status="start", x=1, y=1, seq=1))

    assert [c["people"] for c in new] == [["ben", "ann"]]


# ---------- api tests (need RabbitMQ) ----------

# response.json, checked so the type checker knows it is not None
def json_of(response) -> dict:
    data = response.json
    assert data is not None
    return data

@pytest.fixture()
def db_url(tmp_path):
    return f"sqlite:///{tmp_path / 'api.db'}"


def make_app(db_url):
    if not broker_available():
        pytest.skip("RabbitMQ not running")
    from web.app import create_app

    return create_app(BROKER, database=db_url, login_required=False, secret="test")


# retries fn until it returns something, for up to `seconds`
def wait_for(fn, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.1)
    return fn()


@requires_broker
def test_records_saved_searched_exported_and_kept_after_restart(db_url):
    app = make_app(db_url)
    client = app.test_client()
    room = f"db{int(time.time() * 1000) % 100000}"

    try:
        msg = {"username": "dbtest", "text": "persist me"}
        r = client.post(f"/api/v1/chat/rooms/{room}/messages", json=msg)
        assert r.status_code == 201

        sym = "DBT"
        new_order = {"username": "dbtest", "side": "BUY", "price": 1.5, "symbol": sym}
        client.post("/api/v1/trading/orders", json=new_order)

        def stored():
            app.config["recorder"].flush()
            page = json_of(client.get(f"/api/v1/records/messages?room={room}"))
            if page["total"]:
                return page
            return None

        page = wait_for(stored)
        assert page is not None
        assert page["items"][0]["text"] == "persist me"

        assert json_of(client.get("/api/v1/records/messages?q=persist"))["total"] >= 1

        orders = json_of(client.get(f"/api/v1/records/orders?symbol={sym}"))
        assert orders["total"] == 1

        summary = json_of(client.get("/api/v1/records"))
        assert summary["counts"]["messages"] >= 1
        assert summary["database"]["engine"] == "sqlite"

        r = client.get(f"/api/v1/records/messages/export.csv?room={room}")
        csv_text = r.get_data(as_text=True)
        assert csv_text.splitlines()[0].startswith("id,room,username")
        assert "persist me" in csv_text

        assert client.get("/api/v1/records/nope").status_code == 404
        assert client.get("/api/v1/records/trades?since=abc").status_code == 400
    finally:
        app.config["shutdown"]()

    # a new app on the same database still has the message
    app2 = make_app(db_url)
    try:
        c2 = app2.test_client()

        msgs = json_of(c2.get(f"/api/v1/chat/rooms/{room}/messages"))["messages"]
        assert [m["text"] for m in msgs] == ["persist me"]
        assert app2.config["restored"]["messages"] >= 1

        assert c2.delete("/api/v1/records?kind=messages").status_code == 204
        assert json_of(c2.get("/api/v1/records"))["counts"]["messages"] == 0
        assert json_of(c2.get(f"/api/v1/chat/rooms/{room}/messages"))["messages"] == []
    finally:
        app2.config["shutdown"]()


def test_old_database_gets_new_columns(tmp_path):
    import sqlite3

    from web.models import TeamMember, ensure_columns

    # a database from before the username column existed
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE team_members (id INTEGER PRIMARY KEY, name VARCHAR(80), student_id "
        "VARCHAR(20), email VARCHAR(120), phone VARCHAR(30), role VARCHAR(80), created_at FLOAT)"
    )
    con.execute("INSERT INTO team_members VALUES (1, 'Ann', 'A1', '', '', '', 1.0)")
    con.commit()
    con.close()

    app = Flask(__name__)
    app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{path}"
    db.init_app(app)

    with app.app_context():
        assert ensure_columns() == ["team_members.username"]
        assert ensure_columns() == []

        member = db.session.get(TeamMember, 1)
        assert member is not None
        assert member.name == "Ann"
        assert member.username == ""

        db.engine.dispose()