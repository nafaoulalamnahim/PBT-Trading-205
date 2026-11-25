# tests for the trading competition: timed rounds and the leaderboard

import pytest

from tests.test_wallet import FakePublisher, account, make_app, place, trade
from web.competition import BENCHMARK, Competition, CompetitionError

URL = "/api/v1/trading/competition"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def rows(**equity):
    return [{"trader": name, "equity": value, "pnl": value - 20000.0} for name, value in equity.items()]


def test_nothing_running_at_first():
    c = Competition(20000.0)
    s = c.status([])
    assert (s["state"], s["round"], s["leaderboard"]) == ("idle", None, [])
    assert not c.running()


def test_start_sets_the_end_time():
    clock = Clock()
    c = Competition(20000.0, clock)
    r = c.start("amy", 300)
    assert (r["id"], r["started_by"], r["ends_at"]) == (1, "amy", 1300.0)
    assert c.running()


def test_only_one_round_at_a_time():
    c = Competition(20000.0)
    c.start("amy", 300)
    with pytest.raises(CompetitionError) as err:
        c.start("bob", 300)
    assert err.value.code == "round_running"


def test_length_must_be_one_of_the_choices():
    c = Competition(20000.0)
    with pytest.raises(CompetitionError) as err:
        c.start("amy", 7)
    assert err.value.code == "invalid_round"
    assert not c.running()


def test_remaining_time_counts_down():
    clock = Clock()
    c = Competition(20000.0, clock)
    c.start("amy", 180)
    clock.now += 60
    assert c.status([])["round"]["remaining"] == 120.0
    assert not c.due()
    clock.now += 120
    assert c.due()
    assert c.status([])["round"]["remaining"] == 0.0


def test_leaderboard_is_best_first():
    c = Competition(20000.0)
    c.start("amy", 300)
    board = c.status(rows(amy=19500.0, bob=21000.0, cat=20000.0))["leaderboard"]
    assert [(r["rank"], r["trader"]) for r in board] == [(1, "bob"), (2, "cat"), (3, "amy")]


def test_equal_values_are_ordered_by_name():
    c = Competition(20000.0)
    c.start("amy", 300)
    board = c.status(rows(zed=20000.0, amy=20000.0))["leaderboard"]
    assert [r["trader"] for r in board] == ["amy", "zed"]


def test_trades_are_counted_per_player():
    c = Competition(20000.0)
    c.on_trade(trade("amy", "bob", 1, 10.0))  # before the round, not counted
    c.start("amy", 300)
    c.on_trade(trade("amy", "bob", 1, 10.0))
    c.on_trade(trade("amy", "mm_beta", 1, 10.0))
    board = {r["trader"]: r["trades"] for r in c.status(rows(amy=1.0, bob=1.0))["leaderboard"]}
    assert board == {"amy": 2, "bob": 1}


def test_finish_keeps_the_result():
    clock = Clock()
    c = Competition(20000.0, clock)
    c.start("amy", 300)
    clock.now += 300
    result = c.finish(rows(amy=20500.0, bob=19000.0))
    assert result["leaderboard"][0]["trader"] == "amy"
    assert result["ended_at"] == 1300.0
    assert not c.running()
    s = c.status(rows(amy=1.0, bob=99999.0))  # later prices do not change a finished round
    assert s["state"] == "ended"
    assert s["leaderboard"][0]["trader"] == "amy"


def test_finish_twice_does_nothing():
    c = Competition(20000.0)
    c.start("amy", 300)
    assert c.finish([]) is not None
    assert c.finish([]) is None


def test_holding_the_benchmark():
    c = Competition(20000.0)
    c.start("amy", 300, benchmark_price=50000.0)
    hold = c.finish([], benchmark_price=51000.0)["hold"]
    assert (hold["symbol"], hold["pnl"]) == (BENCHMARK, 400.0)


def test_no_benchmark_without_a_price():
    c = Competition(20000.0)
    c.start("amy", 300)
    assert c.finish([], benchmark_price=51000.0)["hold"] is None


def test_abort_gives_the_number_back():
    c = Competition(20000.0)
    c.start("amy", 300)
    c.abort()
    assert not c.running()
    assert c.start("amy", 300)["id"] == 1


def test_next_round_gets_the_next_number():
    c = Competition(20000.0)
    c.start("amy", 300)
    c.finish([])
    assert c.start("amy", 180)["id"] == 2


def test_restore_after_a_restart():
    c = Competition(20000.0)
    c.restore({"id": 4, "leaderboard": [], "hold": None}, 5)
    assert c.status([])["state"] == "ended"
    assert c.start("amy", 300)["id"] == 5


# ---------- through the website ----------


@pytest.fixture
def signed_in(tmp_path, monkeypatch):
    app, trading = make_app(tmp_path, monkeypatch)
    client = app.test_client()
    client.post("/api/v1/auth/register", json={"username": "amy", "password": "pass-word-99"})
    yield client, trading, app
    app.config["shutdown"]()


def sent(key):
    return [payload for k, payload in FakePublisher.sent if k == key]


def test_api_idle(signed_in):
    client, _, _ = signed_in
    s = client.get(URL).get_json()
    assert (s["enabled"], s["state"], s["me"]) == (True, "idle", "amy")
    assert s["lengths"] == [180, 300, 600]


def test_api_start(signed_in):
    client, _, _ = signed_in
    reply = client.post(URL, json={"seconds": 180})
    assert reply.status_code == 201
    s = reply.get_json()
    assert (s["state"], s["round"]["started_by"], s["round"]["seconds"]) == ("running", "amy", 180)
    assert [r["trader"] for r in s["leaderboard"]] == ["amy"]
    assert sent("round.started")[0]["id"] == 1


def test_api_start_uses_five_minutes_by_default(signed_in):
    client, _, _ = signed_in
    assert client.post(URL, json={}).get_json()["round"]["seconds"] == 300


def test_api_second_start_is_refused(signed_in):
    client, _, _ = signed_in
    client.post(URL, json={"seconds": 180})
    reply = client.post(URL, json={"seconds": 180})
    assert reply.status_code == 409
    assert reply.get_json()["error"]["code"] == "round_running"
    assert len(sent("round.started")) == 1


def test_api_bad_length(signed_in):
    client, _, _ = signed_in
    assert client.post(URL, json={"seconds": 5}).status_code == 400
    assert client.post(URL, json={"seconds": "soon"}).status_code == 400
    assert client.get(URL).get_json()["state"] == "idle"


def test_api_start_resets_every_wallet(signed_in):
    client, trading, _ = signed_in
    order_id = place(client, qty=10, price=100.0).get_json()["order"]["order_id"]
    trading.handler("trades.XYZ", trade("amy", "mm_beta", 10, 100.0, buy_id=order_id))
    assert account(client)["cash"] == 19000.0

    client.post(URL, json={"seconds": 180})
    a = account(client)
    assert (a["cash"], a["positions"], a["open_orders"]) == (20000.0, [], [])


def test_api_start_withdraws_waiting_orders(signed_in):
    client, _, _ = signed_in
    order_id = place(client, qty=10, price=100.0).get_json()["order"]["order_id"]
    client.post(URL, json={"seconds": 180})
    cancels = sent("cancel.XYZ")
    assert [(c["order_id"], c["username"]) for c in cancels] == [(order_id, "amy")]


def test_api_leaderboard_follows_trades(signed_in):
    client, trading, app = signed_in
    other = app.test_client()
    other.post("/api/v1/auth/register", json={"username": "bob", "password": "pass-word-99"})
    account(other)  # bob opens the trading page, which gives him his wallet
    client.post(URL, json={"seconds": 180})

    # amy buys 10 at 100 and the price then trades at 110, so she is 100 up
    order_id = place(client, qty=10, price=100.0).get_json()["order"]["order_id"]
    trading.handler("trades.XYZ", trade("amy", "mm_beta", 10, 100.0, buy_id=order_id))
    trading.handler("trades.XYZ", trade("mm_alpha", "mm_beta", 1, 110.0))

    board = client.get(URL).get_json()["leaderboard"]
    assert [(r["rank"], r["trader"], r["pnl"], r["trades"]) for r in board] == [
        (1, "amy", 100.0, 1), (2, "bob", 0.0, 0)]


def test_api_finish_saves_the_result(signed_in):
    client, _, app = signed_in
    client.post(URL, json={"seconds": 180})
    app.config["finish_round"]()

    s = client.get(URL).get_json()
    assert (s["state"], s["round"]["id"]) == ("ended", 1)
    assert s["leaderboard"][0]["trader"] == "amy"
    assert sent("round.ended")[0]["id"] == 1
    history = client.get(URL + "/history").get_json()["rounds"]
    assert [r["id"] for r in history] == [1]


def test_api_round_ends_when_the_time_is_up(signed_in):
    client, _, app = signed_in
    client.post(URL, json={"seconds": 180})
    competition = app.config["competition"]
    real = competition._clock
    competition._clock = lambda: real() + 200
    assert client.get(URL).get_json()["state"] == "ended"


def test_api_new_round_after_one_ends(signed_in):
    client, _, app = signed_in
    client.post(URL, json={"seconds": 180})
    app.config["finish_round"]()
    reply = client.post(URL, json={"seconds": 300})
    assert reply.status_code == 201
    assert reply.get_json()["round"]["id"] == 2


def test_api_result_survives_restart(tmp_path, monkeypatch):
    app, _ = make_app(tmp_path, monkeypatch)
    client = app.test_client()
    client.post("/api/v1/auth/register", json={"username": "amy", "password": "pass-word-99"})
    client.post(URL, json={"seconds": 180})
    app.config["finish_round"]()
    app.config["shutdown"]()

    again, _ = make_app(tmp_path, monkeypatch)
    client = again.test_client()
    client.post("/api/v1/auth/login", json={"username": "amy", "password": "pass-word-99"})
    s = client.get(URL).get_json()
    assert (s["state"], s["round"]["id"]) == ("ended", 1)
    assert client.post(URL, json={"seconds": 180}).get_json()["round"]["id"] == 2
    again.config["shutdown"]()


def test_api_without_accounts(tmp_path, monkeypatch):
    app, _ = make_app(tmp_path, monkeypatch, login_required=False)
    client = app.test_client()
    assert client.get(URL).get_json() == {"enabled": False}
    assert client.post(URL, json={"seconds": 180}).status_code == 400
    app.config["shutdown"]()


# ---------- admin ----------


def two_users(tmp_path, monkeypatch, **options):
    import web.app
    from tests.test_wallet import FakePublisher as P, FakeSubscriber as S
    S.made, P.sent = [], []
    monkeypatch.setattr(web.app, "Subscriber", S)
    monkeypatch.setattr(web.app, "Publisher", P)
    app = web.app.create_app("localhost:5672", database=f"sqlite:///{tmp_path / 'web.db'}",
                             login_required=True, secret="test", **options)
    amy, bob = app.test_client(), app.test_client()
    amy.post("/api/v1/auth/register", json={"username": "amy", "password": "pass-word-99"})
    bob.post("/api/v1/auth/register", json={"username": "bob", "password": "pass-word-99"})
    return app, amy, bob


def refused(reply):
    return reply.status_code == 403 and reply.get_json()["error"]["code"] == "admin_only"


def test_first_account_is_the_admin(tmp_path, monkeypatch):
    app, amy, bob = two_users(tmp_path, monkeypatch)
    assert refused(bob.post(URL, json={"seconds": 180}))
    assert amy.post(URL, json={"seconds": 180}).status_code == 201
    app.config["shutdown"]()


def test_admins_can_be_named(tmp_path, monkeypatch):
    app, amy, bob = two_users(tmp_path, monkeypatch, admins="Bob, carol")
    assert refused(amy.post(URL, json={"seconds": 180}))
    assert bob.post(URL, json={"seconds": 180}).status_code == 201
    app.config["shutdown"]()


def test_only_an_admin_changes_shared_things(tmp_path, monkeypatch):
    app, amy, bob = two_users(tmp_path, monkeypatch)
    api = "/api/v1"
    assert refused(bob.post(f"{api}/chat/rooms", json={"name": "secret", "private": True}))
    assert refused(bob.delete(f"{api}/records?kind=trades"))
    assert refused(bob.put(f"{api}/trading/simulation", json={"running": False}))
    assert refused(bob.post(f"{api}/team", json={"name": "Bob"}))
    assert refused(bob.post(f"{api}/tracing/people", json={"person": "zed"}))
    assert refused(bob.post(f"{api}/chat/simulated", json={"username": "robot"}))
    assert amy.post(f"{api}/chat/rooms", json={"name": "secret", "private": True}).status_code == 201
    assert amy.delete(f"{api}/records?kind=trades").status_code == 204
    app.config["shutdown"]()


def test_everyone_can_still_trade_and_chat(tmp_path, monkeypatch):
    app, amy, bob = two_users(tmp_path, monkeypatch)
    assert place(bob, qty=1, price=10.0).status_code == 202
    assert bob.post("/api/v1/chat/rooms/general/messages", json={"text": "hi"}).status_code == 201
    assert bob.post("/api/v1/chat/rooms/general/presence", json={"status": "join"}).status_code == 202
    app.config["shutdown"]()


# a room name typed into the address bar must not become a room
def test_unknown_room_is_refused(tmp_path, monkeypatch):
    app, amy, bob = two_users(tmp_path, monkeypatch)
    for client in (amy, bob):
        reply = client.post("/api/v1/chat/rooms/rahim/presence", json={"status": "join"})
        assert (reply.status_code, reply.get_json()["error"]["code"]) == (404, "unknown_room")
        assert client.post("/api/v1/chat/rooms/rahim/messages", json={"text": "hi"}).status_code == 404
    names = [r["name"] for r in amy.get("/api/v1/chat/rooms").get_json()["rooms"]]
    assert names == ["general"]
    app.config["shutdown"]()


# ---------- admin panel and approval ----------


def test_admin_panel_lists_people_and_what_they_do(tmp_path, monkeypatch):
    app, amy, bob = two_users(tmp_path, monkeypatch)
    place(bob, qty=2, price=10.0)
    bob.post("/api/v1/chat/rooms/general/messages", json={"text": "hello all"})
    panel = amy.get("/api/v1/admin").get_json()
    people = {u["username"]: u for u in panel["users"]}
    assert (people["amy"]["role"], people["bob"]["role"]) == ("admin", "member")
    assert (people["bob"]["status"], people["bob"]["orders"], people["bob"]["online"]) == ("active", 1, True)
    assert any(a["username"] == "bob" and "buy order" in a["text"] for a in panel["activity"])
    assert refused(bob.get("/api/v1/admin"))
    app.config["shutdown"]()


def test_new_accounts_wait_for_approval(tmp_path, monkeypatch):
    app, amy, bob = two_users(tmp_path, monkeypatch)
    assert amy.put("/api/v1/admin/settings", json={"approval": True}).status_code == 200
    cat = app.test_client()
    cat.post("/api/v1/auth/register", json={"username": "cat", "password": "pass-word-99"})

    reply = place(cat, qty=1, price=10.0)
    assert (reply.status_code, reply.get_json()["error"]["code"]) == (403, "account_pending")
    page = cat.get("/")
    assert page.status_code == 403 and b"waiting for an admin" in page.data
    assert place(bob, qty=1, price=10.0).status_code == 202  # accounts from before are not affected

    assert refused(bob.put("/api/v1/admin/users/cat", json={"status": "active"}))
    assert amy.put("/api/v1/admin/users/cat", json={"status": "active"}).status_code == 200
    assert place(cat, qty=1, price=10.0).status_code == 202
    app.config["shutdown"]()


def test_admin_can_block_and_unblock(tmp_path, monkeypatch):
    app, amy, bob = two_users(tmp_path, monkeypatch)
    assert amy.put("/api/v1/admin/users/bob", json={"status": "blocked"}).status_code == 200
    assert place(bob, qty=1, price=10.0).get_json()["error"]["code"] == "account_blocked"
    assert amy.put("/api/v1/admin/users/bob", json={"status": "active"}).status_code == 200
    assert place(bob, qty=1, price=10.0).status_code == 202
    assert amy.put("/api/v1/admin/users/amy", json={"status": "blocked"}).status_code == 400
    assert amy.put("/api/v1/admin/users/nobody", json={"status": "blocked"}).status_code == 404
    app.config["shutdown"]()


def test_admin_deletes_a_room(tmp_path, monkeypatch):
    app, amy, bob = two_users(tmp_path, monkeypatch)
    amy.post("/api/v1/chat/rooms", json={"name": "junk"})
    assert refused(bob.delete("/api/v1/chat/rooms/junk"))
    assert amy.delete("/api/v1/chat/rooms/junk").status_code == 204
    assert [r["name"] for r in amy.get("/api/v1/chat/rooms").get_json()["rooms"]] == ["general"]
    assert amy.delete("/api/v1/chat/rooms/general").status_code == 400
    assert amy.delete("/api/v1/chat/rooms/junk").status_code == 404
    app.config["shutdown"]()
