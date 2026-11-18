# tests for the website's data and api (web/)

import re
import time

import pytest

from conftest import BROKER, broker_available, requires_broker
from web.openapi import build_spec
from web.state import ChatState, MarketState, MessageLog, TracingState


# ================= helpers =================

# makes a test trade
def trade(price, buyer="b", seller="s", qty=100, symbol="XYZ", ts=None):
    return {
        "symbol": symbol,
        "price": price,
        "quantity": qty,
        "buyer": buyer,
        "seller": seller,
        "timestamp": ts or time.time(),
    }


# makes a test chat message (join and leave have no text)
def chat_msg(kind, user="alice", room="general", cid="c1", text="hi"):
    if kind != "message":
        text = ""
    return {
        "type": kind,
        "room": room,
        "username": user,
        "client_id": cid,
        "text": text,
        "timestamp": time.time(),
    }


# makes a test position on the board
def pos(person, x, y, seq, status="move", size=10):
    return {
        "person": person,
        "session": "s",
        "status": status,
        "x": x,
        "y": y,
        "width": size,
        "height": size,
        "seq": seq,
        "timestamp": time.time(),
    }


# ================= unit tests (no RabbitMQ needed) =================

# the message log counts messages and can filter them
def test_message_log_counts_and_filters():
    log = MessageLog()
    log.add("chat", "room.general", chat_msg("message"))
    log.add("trading", "trades.XYZ", trade(10))

    assert log.stats()["exchanges"]["chat"]["total"] == 1

    # only trading messages
    trading = log.recent(exchange="trading")
    assert [m["exchange"] for m in trading] == ["trading"]

    # messages after the first one
    first = log.recent()[0]["id"]
    assert len(log.recent(after=first)) == 1

    assert "alice: hi" in log.recent()[0]["summary"]


# alice opens 2 tabs, closes 1 - she is still online
def test_chat_online_with_two_tabs():
    c = ChatState()
    c.add_message(chat_msg("join", cid="tab1"))
    c.add_message(chat_msg("join", cid="tab2"))
    c.add_message(chat_msg("leave", cid="tab1"))

    names = [m["username"] for m in c.members("general")]
    assert names == ["alice"]   # tab2 is still open

    c.add_message(chat_msg("leave", cid="tab2"))
    assert c.members("general") == []


# "bob is typing" goes away when bob sends his message
def test_typing_clears_on_message():
    c = ChatState()
    c.set_typing("general", "bob")
    assert c.typing("general") == ["bob"]

    c.add_message(chat_msg("message", user="bob"))
    assert c.typing("general") == []


# room list shows the number of messages and the last one
def test_chat_rooms_summary():
    c = ChatState()
    c.add_message(chat_msg("message", room="study", text="exam tips"))

    study = None
    for r in c.rooms():
        if r["name"] == "study":
            study = r

    assert study["messages"] == 1
    assert study["last_message"]["text"] == "exam tips"


# market stats: open, high, low, last, volume, change and vwap
def test_market_stats():
    m = MarketState()
    m.on_trade(trade(10, qty=100))
    m.on_trade(trade(12, qty=100))
    m.on_trade(trade(9, qty=200))
    m.on_trade(trade(11, qty=100))

    s = m.stats("XYZ")
    assert s["open"] == 10
    assert s["high"] == 12
    assert s["low"] == 9
    assert s["last"] == 11
    assert s["volume"] == 500
    assert s["change"] == 1
    assert s["change_pct"] == 10.0

    # vwap = total money / total quantity
    vwap = (10 * 100 + 12 * 100 + 9 * 200 + 11 * 100) / 500
    assert s["vwap"] == pytest.approx(vwap)


# candles group trades into 10 second blocks
def test_market_candles():
    m = MarketState()
    m.on_trade(trade(10, ts=100))
    m.on_trade(trade(12, ts=103))
    m.on_trade(trade(9, ts=109))
    m.on_trade(trade(11, ts=111))

    candles = m.candles("XYZ", interval=10)
    assert len(candles) == 2

    # first candle: 100 to 109
    first = candles[0]
    assert (first["start"], first["open"], first["high"], first["low"], first["close"]) == (100, 10, 12, 9, 9)

    # second candle: 110 to 119
    second = candles[1]
    assert (second["start"], second["open"], second["high"], second["low"], second["close"]) == (110, 11, 11, 11, 11)


# portfolio: average cost, profit made and profit not made yet
def test_portfolio_profit():
    m = MarketState()
    m.on_trade(trade(10, buyer="alice", seller="bob", ts=1))    # alice buys 100 at 10
    m.on_trade(trade(12, buyer="alice", seller="bob", ts=2))    # alice buys 100 at 12 (avg 11)
    m.on_trade(trade(13, buyer="carol", seller="alice", ts=3))  # alice sells 100 at 13

    portfolios = {p["trader"]: p for p in m.portfolios()}

    alice = portfolios["alice"]["positions"][0]
    assert alice["position"] == 100      # she still has 100
    assert alice["avg_cost"] == 11
    assert alice["realised"] == 200      # (13 - 11) x 100 sold
    assert alice["unrealised"] == 200    # (13 - 11) x 100 still held

    bob = portfolios["bob"]["positions"][0]
    assert bob["position"] == -200       # bob sold 200 he didn't have
    assert bob["unrealised"] == -400     # avg 11, now 13, so -2 x 200


# a has +100, then sells 200 - now a has -100
def test_portfolio_goes_from_plus_to_minus():
    m = MarketState()
    m.on_trade(trade(10, buyer="a", seller="z", ts=1))
    m.on_trade(trade(12, buyer="z", seller="a", qty=200, ts=2))

    a = None
    for p in m.portfolios():
        if p["trader"] == "a":
            a = p["positions"][0]

    assert a["position"] == -100
    assert a["avg_cost"] == 12
    assert a["realised"] == 200


# tracing: trails, heatmap, contact events and the network graph
def test_tracing_trails_heatmap_events_graph():
    t = TracingState()
    t.on_position(pos("a", 1, 1, 1, "start"))
    t.on_position(pos("b", 1, 1, 1, "start"))
    t.on_position(pos("a", 2, 2, 2))

    # a's trail
    board = {p["person"]: p for p in t.board()["people"]}
    assert board["a"]["trail"] == [(1, 1), (2, 2)]

    # square (1,1) was visited 2 times
    heat = {(c["x"], c["y"]): c["visits"] for c in t.heatmap()["cells"]}
    assert heat[(1, 1)] == 2

    # b met a
    assert t.events()[0]["people"] == ["b", "a"]
    assert t.graph()["edges"] == [{"source": "a", "target": "b", "contacts": 1}]
    assert t.stats()["contacts_logged"] == 1


# position off the board gives an error
def test_tracing_bad_position():
    with pytest.raises(ValueError):
        TracingState().on_position(pos("a", 99, 0, 1))


# the 2 bot groups (buyers and sellers) never overlap
# so a bot never trades with itself
def test_simulator_never_trades_with_itself():
    from web.simulation import BOT_NAMES, BUYERS, SELLERS

    assert not set(BUYERS) & set(SELLERS)
    assert set(BOT_NAMES) == set(BUYERS) | set(SELLERS)


# buy and sell pressure: who started each trade, how much, and how many traders
def test_market_pressure():
    m = MarketState()
    assert m.stats("XYZ")["buys"] == 0

    m.on_trade({**trade(10, buyer="amy", seller="bot1", qty=100), "aggressor": "BUY"})
    m.on_trade({**trade(11, buyer="ben", seller="bot1", qty=50), "aggressor": "BUY"})
    m.on_trade({**trade(9, buyer="bot2", seller="amy", qty=20), "aggressor": "SELL"})

    s = m.stats("XYZ")
    assert (s["buys"], s["sells"]) == (2, 1)
    assert (s["buy_volume"], s["sell_volume"]) == (1550.0, 180.0)
    assert (s["buyers"], s["sellers"]) == (3, 2)


# ================= api docs =================

# every api path in the docs is written correctly
def test_api_docs_are_correct():
    spec = build_spec()
    assert spec["openapi"].startswith("3.")

    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            assert method in {"get", "post", "put", "delete"}
            assert op["responses"], f"{method} {path} has no responses"

            # every schema it uses must exist
            for ref in re.findall(r"#/components/schemas/(\w+)", str(op)):
                assert ref in spec["components"]["schemas"], ref


# ================= api tests (need RabbitMQ) =================

# one app shared by all the tests below (login turned off)
@pytest.fixture(scope="module")
def client(tmp_path_factory):
    if not broker_available():
        pytest.skip("RabbitMQ not running")
    from web.app import create_app

    db_file = tmp_path_factory.mktemp("db") / "web.db"
    app = create_app(BROKER, database=f"sqlite:///{db_file}", login_required=False, secret="test")
    yield app.test_client()
    app.config["shutdown"]()


# keeps checking fn() for up to 4 seconds until it is True
def wait_until(fn):
    for _ in range(40):
        if fn():
            return
        time.sleep(0.1)


# every path in the api docs really exists in the app
@requires_broker
def test_every_documented_path_exists(client):
    for path, ops in build_spec()["paths"].items():
        # fill in {something} with a test value
        url = "/api/v1" + path
        for name in re.findall(r"\{(\w+)\}", path):
            if name.endswith("_id"):
                url = url.replace("{" + name + "}", "999999")
            else:
                url = url.replace("{" + name + "}", "XYZ")

        for method in ops:
            r = client.open(url, method=method.upper(), json={})
            assert r.status_code != 405, f"{method.upper()} {path} not found"
            assert not (r.status_code == 404 and r.json["error"]["code"] == "not_found"), path


# errors come back in the same format every time
@requires_broker
def test_api_errors_format(client):
    bad_order = {"username": "a", "side": "HOLD", "price": 1}
    r = client.post("/api/v1/trading/orders", json=bad_order)
    assert r.status_code == 400
    assert r.json == {
        "error": {
            "code": "invalid_order",
            "message": "invalid side 'HOLD': must be BUY or SELL",
        }
    }

    # not json
    assert client.post("/api/v1/chat/rooms/general/messages", data="x").status_code == 400
    # page doesn't exist
    assert client.get("/api/v1/nope").json["error"]["code"] == "not_found"
    # wrong method
    assert client.delete("/api/v1/health").status_code == 405


# make a room, send a message, get it back through RabbitMQ
@requires_broker
def test_api_chat(client):
    room = f"t{int(time.time() * 1000) % 100000}"
    assert client.post("/api/v1/chat/rooms", json={"name": room}).status_code == 201

    msg = {"username": "apitest", "client_id": "x", "text": "via REST"}
    r = client.post(f"/api/v1/chat/rooms/{room}/messages", json=msg)
    assert r.status_code == 201

    def get_messages():
        return client.get(f"/api/v1/chat/rooms/{room}/messages").json["messages"]

    wait_until(get_messages)
    assert get_messages()[-1]["text"] == "via REST"


# an order is "accepted" (202) - the exchange matches it later
@requires_broker
def test_api_order_accepted(client):
    new_order = {"username": "apitest", "side": "BUY", "price": 1.23, "symbol": "APITEST"}
    r = client.post("/api/v1/trading/orders", json=new_order)

    assert r.status_code == 202
    assert r.json["status"] == "accepted"
    assert client.get("/api/v1/trading/symbols/APITEST").status_code == 200
    assert client.get("/api/v1/trading/symbols/NEVERSEEN").status_code == 404


# add a person, can't add twice, remove them
@requires_broker
def test_api_add_and_remove_person(client):
    name = f"apiperson{int(time.time()) % 1000}"
    body = {"person": name, "board_size": 5, "speed": "fast"}

    assert client.post("/api/v1/tracing/people", json=body).status_code == 201
    assert client.post("/api/v1/tracing/people", json=body).status_code == 409   # already there
    assert client.post("/api/v1/tracing/people", json={"person": "bad name"}).status_code == 400

    assert client.delete(f"/api/v1/tracing/people/{name}").status_code == 204
    assert client.delete(f"/api/v1/tracing/people/{name}").status_code == 404    # already gone


# demo chat users (bots) join and leave a room
@requires_broker
def test_api_demo_chat_users(client):
    room = f"sim{int(time.time() * 1000) % 100000}"
    name = f"bot{int(time.time() * 1000) % 100000}"
    bot = {"username": name, "room": room}

    r = client.post("/api/v1/chat/simulated", json=bot)
    assert r.status_code == 201
    assert r.json["user"]["simulated"] is True

    assert client.post("/api/v1/chat/simulated", json=bot).status_code == 409   # already there
    assert client.post("/api/v1/chat/simulated", json={"username": "bad name"}).status_code == 400

    def get_members():
        return client.get(f"/api/v1/chat/rooms/{room}/members").json["members"]

    # wait for the join to come back through RabbitMQ
    wait_until(get_members)
    members = get_members()
    assert len(members) == 1
    assert members[0]["username"] == name
    assert members[0]["simulated"] is True

    # remove the bot
    assert client.delete(f"/api/v1/chat/simulated/{name}").status_code == 204
    assert client.delete(f"/api/v1/chat/simulated/{name}").status_code == 404

    # wait for the leave to come back
    wait_until(lambda: get_members() == [])
    assert get_members() == []


# team members: add, list, check bad input, change, delete
@requires_broker
def test_api_team_members(client):
    ann = {
        "name": "Ann Lee",
        "student_id": "A001234",
        "email": "ann@example.com",
        "phone": "0400 000 000",
        "role": "Chat lead",
    }
    r = client.post("/api/v1/team", json=ann)
    assert r.status_code == 201
    mid = r.json["member"]["id"]

    names = [m["name"] for m in client.get("/api/v1/team").json["members"]]
    assert "Ann Lee" in names

    # bad input
    assert client.post("/api/v1/team", json={"name": ""}).status_code == 400
    assert client.post("/api/v1/team", json={"name": "X", "email": "nope"}).status_code == 400
    assert client.post("/api/v1/team", json={"name": "X", "student_id": "bad id!"}).status_code == 400

    # change her role
    r = client.put(f"/api/v1/team/{mid}", json={"name": "Ann Lee", "role": "Trading lead"})
    assert r.status_code == 200
    assert r.json["member"]["role"] == "Trading lead"

    # delete
    assert client.delete(f"/api/v1/team/{mid}").status_code == 204
    assert client.delete(f"/api/v1/team/{mid}").status_code == 404


# invite link makes the room and opens it
@requires_broker
def test_invite_link_and_share_info(client):
    r = client.get("/join/project-team")
    assert r.status_code == 302
    assert r.headers["Location"].endswith("/#/chat/project-team")

    rooms = [x["name"] for x in client.get("/api/v1/chat/rooms").json["rooms"]]
    assert "project-team" in rooms

    # bad room name just opens chat
    assert client.get("/join/bad.room").headers["Location"].endswith("/#/chat")

    info = client.get("/api/v1/share").json
    assert info["shared"] is False
    assert info["base_urls"] == ["http://localhost"]
