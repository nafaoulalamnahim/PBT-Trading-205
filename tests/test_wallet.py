# tests for the made-up money wallets, any-size orders and cancelling (assessment 3)

import pytest

from task2_trading.order_book import (
    MAX_QUANTITY,
    OrderBook,
    cancel_key,
    make_order,
    order_from_message,
)
from web.wallet import STARTING_CASH, WalletError, Wallets


# ================= helpers =================

def order(user="amy", side="BUY", qty=10, price=100.0, symbol="XYZ", order_id="o1"):
    return {"order_id": order_id, "username": user, "side": side, "quantity": qty,
            "price": price, "symbol": symbol, "timestamp": 1.0}


def trade(buyer, seller, qty, price, symbol="XYZ", buy_id="", sell_id=""):
    return {"symbol": symbol, "price": price, "quantity": qty, "buyer": buyer, "seller": seller,
            "buy_order_id": buy_id, "sell_order_id": sell_id, "timestamp": 2.0}


def wallet(*names):
    w = Wallets()
    for name in names or ("amy",):
        w.open(name)
    return w


def summary(w, name="amy", last=100.0):
    return w.summary(name, lambda symbol: last)


# ================= the wallet =================

# R8: a new account has 20,000 and nothing else
def test_new_account_starts_with_20000():
    s = summary(wallet())
    assert STARTING_CASH == 20000.0
    assert (s["cash"], s["available"], s["equity"], s["pnl"]) == (20000.0, 20000.0, 20000.0, 0.0)
    assert s["positions"] == [] and s["open_orders"] == []


# R9: a waiting buy order holds its money
def test_buy_order_reserves_cash():
    w = wallet()
    w.reserve(order(qty=10, price=100.0))
    s = summary(w)
    assert (s["cash"], s["reserved"], s["available"]) == (20000.0, 1000.0, 19000.0)
    assert s["open_orders"][0]["quantity"] == 10


# R9: an order that costs more than the free cash is refused
def test_buy_more_than_cash_is_refused():
    w = wallet()
    with pytest.raises(WalletError) as error:
        w.reserve(order(qty=201, price=100.0))
    assert error.value.code == "insufficient_funds"
    assert summary(w)["open_orders"] == []


# R9: exactly all the cash is allowed
def test_buy_with_all_the_cash_is_allowed():
    w = wallet()
    w.reserve(order(qty=200, price=100.0))
    assert summary(w)["available"] == 0.0


# R9: the same money can't be spent twice by two waiting orders
def test_two_orders_cannot_spend_the_same_cash():
    w = wallet()
    w.reserve(order(qty=150, price=100.0, order_id="o1"))
    with pytest.raises(WalletError):
        w.reserve(order(qty=60, price=100.0, order_id="o2"))
    w.reserve(order(qty=50, price=100.0, order_id="o3"))


# R9: a fill moves cash into shares and ends the reservation
def test_fill_turns_cash_into_shares():
    w = wallet()
    w.reserve(order(qty=10, price=100.0))
    w.on_trade(trade("amy", "bot", 10, 100.0, buy_id="o1"))
    s = summary(w)
    assert (s["cash"], s["reserved"], s["holdings_value"], s["equity"]) == (19000.0, 0.0, 1000.0, 20000.0)
    assert s["positions"][0]["quantity"] == 10
    assert s["open_orders"] == []


# R9: a fill below the limit price only costs the trade price
def test_fill_at_a_better_price_costs_less():
    w = wallet()
    w.reserve(order(qty=10, price=100.0))
    w.on_trade(trade("amy", "bot", 10, 95.0, buy_id="o1"))
    assert summary(w)["cash"] == 19050.0


# R9: a part fill keeps the rest of the order reserved
def test_part_fill_keeps_the_rest_reserved():
    w = wallet()
    w.reserve(order(qty=10, price=100.0))
    w.on_trade(trade("amy", "bot", 4, 100.0, buy_id="o1"))
    s = summary(w)
    assert (s["cash"], s["reserved"]) == (19600.0, 600.0)
    assert s["open_orders"][0]["quantity"] == 6


# R10: you can't sell shares you don't own
def test_sell_without_shares_is_refused():
    w = wallet()
    with pytest.raises(WalletError) as error:
        w.reserve(order(side="SELL", qty=1))
    assert error.value.code == "insufficient_shares"


# R10: shares in a waiting sell order can't be sold again
def test_shares_in_a_waiting_sell_are_reserved():
    w = wallet()
    w.open("amy", [("XYZ", 10, 100.0)])
    w.reserve(order(side="SELL", qty=7, order_id="s1"))
    with pytest.raises(WalletError):
        w.reserve(order(side="SELL", qty=4, order_id="s2"))
    w.reserve(order(side="SELL", qty=3, order_id="s3"))
    position = summary(w)["positions"][0]
    assert (position["quantity"], position["reserved"], position["sellable"]) == (10, 10, 0)


# R10: selling gives the money back, and the profit shows
def test_selling_at_a_profit():
    w = wallet()
    w.reserve(order(qty=10, price=100.0, order_id="b1"))
    w.on_trade(trade("amy", "bot", 10, 100.0, buy_id="b1"))
    w.reserve(order(side="SELL", qty=10, price=110.0, order_id="s1"))
    w.on_trade(trade("bot", "amy", 10, 110.0, sell_id="s1"))
    s = summary(w)
    assert (s["cash"], s["pnl"]) == (20100.0, 100.0)
    assert s["positions"] == []


# R11: a cancelled order gives its money back
def test_release_frees_the_money():
    w = wallet()
    w.reserve(order(qty=10, price=100.0))
    assert w.open_order("amy", "o1")["quantity"] == 10
    w.release("amy", "o1")
    assert summary(w)["available"] == 20000.0
    assert w.open_order("amy", "o1") is None
    w.release("amy", "missing")          # nothing happens


# R8: trades by people without an account don't touch any wallet
def test_trades_between_other_people_are_ignored():
    w = wallet()
    w.on_trade(trade("bot1", "bot2", 100, 50.0))
    assert summary(w)["cash"] == 20000.0


# R8: an order sent from the command line still shows as waiting
def test_order_from_outside_is_tracked():
    w = wallet()
    w.on_order(order(qty=5, price=10.0))
    w.on_order(order(qty=5, price=10.0))       # the same message twice
    w.on_order(order(user="nobody"))
    assert summary(w)["reserved"] == 50.0


# R8: after a restart the wallet is rebuilt from the stored trades
def test_wallet_rebuilt_from_stored_trades():
    w = Wallets()
    w.open("amy", [("XYZ", 10, 100.0), ("XYZ", -4, 120.0), ("ETHUSDT", 2, 1800.0)])
    s = w.summary("amy", lambda symbol: {"XYZ": 120.0, "ETHUSDT": 1800.0}[symbol])
    assert s["cash"] == 20000.0 - 1000.0 + 480.0 - 3600.0
    assert {p["symbol"]: p["quantity"] for p in s["positions"]} == {"ETHUSDT": 2, "XYZ": 6}
    assert s["pnl"] == 200.0          # 80 made on the 4 sold, 120 on the 6 still held


# R8: reset puts everyone back to 20,000
def test_reset():
    w = wallet("amy", "ben")
    w.reserve(order(qty=10, price=100.0))
    w.on_trade(trade("amy", "ben", 10, 100.0, buy_id="o1"))
    w.reset()
    assert summary(w, "amy")["cash"] == summary(w, "ben")["cash"] == 20000.0
    assert summary(w, "amy")["positions"] == []


# a holding with no price yet is not valued
def test_holding_without_a_price():
    w = Wallets()
    w.open("amy", [("NEW", 5, 10.0)])
    s = w.summary("amy", lambda symbol: None)
    assert s["positions"][0]["value"] is None
    assert s["equity"] == 19950.0


# ================= any-size orders and cancel in the order book =================

# R12: the website can send any whole number of shares, sendOrder.py stays at 100
def test_quantity_rules():
    assert make_order("u", "BUY", 7, 10, fixed=False).quantity == 7
    with pytest.raises(ValueError, match="fixed"):
        make_order("u", "BUY", 7, 10)
    for bad in (0, -3, "1.5", MAX_QUANTITY + 1):
        with pytest.raises(ValueError):
            make_order("u", "BUY", bad, 10, fixed=False)


# R12: the exchange accepts the smaller order when it arrives
def test_exchange_accepts_any_quantity():
    o = order_from_message({"username": "u", "side": "BUY", "quantity": 3, "price": 10})
    assert o.quantity == 3


# R12: a 3-share buy takes 3 shares from a 100-share sell
def test_small_order_part_fills_a_big_one():
    book = OrderBook()
    book.submit(make_order("bot", "SELL", 100, 10))
    trades = book.submit(make_order("amy", "BUY", 3, 10, fixed=False))
    assert [t.quantity for t in trades] == [3]
    assert book.best_ask().quantity == 97


# R11: cancel takes the order out of the book
def test_cancel_removes_the_order():
    book = OrderBook()
    keep = make_order("ben", "BUY", 100, 9)
    gone = make_order("amy", "BUY", 100, 10)
    book.submit(keep)
    book.submit(gone)
    book.submit(make_order("cat", "SELL", 100, 12))

    assert book.cancel(gone.order_id, "amy") is gone
    assert len(book) == 2
    assert book.best_bid() is keep                 # the heap is still in order
    assert book.submit(make_order("dan", "SELL", 100, 10)) == []   # nothing left at 10


# R11: you can only cancel your own order, and only once
def test_cancel_needs_the_owner():
    book = OrderBook()
    mine = make_order("amy", "SELL", 100, 10)
    book.submit(mine)
    assert book.cancel(mine.order_id, "ben") is None
    assert book.cancel("no-such-id", "amy") is None
    assert book.cancel(mine.order_id, "amy") is mine
    assert book.cancel(mine.order_id, "amy") is None
    assert cancel_key("XYZ") == "cancel.XYZ"


# ================= the api (RabbitMQ replaced by fakes) =================

class FakeSubscriber:
    made = []

    def __init__(self, endpoint, exchange, bindings, handler, **options):
        self.exchange = exchange
        self.bindings = list(bindings)
        self.handler = handler
        self.error = None
        FakeSubscriber.made.append(self)

    def start_and_wait(self, timeout=10.0):
        return self

    def is_alive(self):
        return True

    def stop(self):
        pass

    def join(self, timeout=None):
        pass


class FakePublisher:
    sent = []

    def __init__(self, endpoint, exchange, exchange_type="topic"):
        pass

    def declare_queue(self, queue, bindings, durable=True):
        pass

    def publish(self, key, payload, persistent=False):
        FakePublisher.sent.append((key, payload))

    def close(self):
        pass


def make_app(tmp_path, monkeypatch, login_required=True):
    import web.app

    FakeSubscriber.made = []
    FakePublisher.sent = []
    monkeypatch.setattr(web.app, "Subscriber", FakeSubscriber)
    monkeypatch.setattr(web.app, "Publisher", FakePublisher)
    app = web.app.create_app(
        "localhost:5672", database=f"sqlite:///{tmp_path / 'web.db'}",
        login_required=login_required, secret="test",
    )
    trading = next(s for s in FakeSubscriber.made if s.exchange == "trading")
    return app, trading


@pytest.fixture
def signed_in(tmp_path, monkeypatch):
    app, trading = make_app(tmp_path, monkeypatch)
    client = app.test_client()
    reply = client.post("/api/v1/auth/register", json={"username": "amy", "password": "pass-word-99"})
    assert reply.status_code in (200, 201), reply.get_json()
    yield client, trading, app
    app.config["shutdown"]()


def place(client, side="BUY", qty=10, price=100.0, symbol="XYZ"):
    return client.post("/api/v1/trading/orders",
                       json={"side": side, "quantity": qty, "price": price, "symbol": symbol})


def account(client):
    return client.get("/api/v1/trading/account").get_json()


# R8: a new account sees 20,000
def test_api_new_account_has_20000(signed_in):
    client, trading, _ = signed_in
    assert "cancelled.*" in trading.bindings
    a = account(client)
    assert (a["enabled"], a["trader"], a["cash"], a["available"]) == (True, "amy", 20000.0, 20000.0)


# R9/R12: a small order is accepted, sent to RabbitMQ and reserved
def test_api_order_reserves_cash(signed_in):
    client, _, _ = signed_in
    reply = place(client, qty=3, price=100.0)
    assert reply.status_code == 202
    assert FakePublisher.sent[-1][0] == "orders.XYZ"
    assert FakePublisher.sent[-1][1]["quantity"] == 3
    a = account(client)
    assert (a["reserved"], a["available"]) == (300.0, 19700.0)
    assert a["open_orders"][0]["order_id"] == reply.get_json()["order"]["order_id"]


# R9: an order that is too big is refused and nothing is sent
def test_api_refuses_order_over_budget(signed_in):
    client, _, _ = signed_in
    reply = place(client, qty=1, price=65000.0, symbol="BTCUSDT")
    assert reply.status_code == 400
    assert reply.get_json()["error"]["code"] == "insufficient_funds"
    assert FakePublisher.sent == []


# R10: selling with no shares is refused
def test_api_refuses_sell_without_shares(signed_in):
    client, _, _ = signed_in
    reply = place(client, side="SELL", qty=1)
    assert reply.status_code == 400
    assert reply.get_json()["error"]["code"] == "insufficient_shares"


# R9/R10: a trade from the exchange updates the wallet, then the shares can be sold
def test_api_trade_updates_wallet(signed_in):
    client, trading, _ = signed_in
    order_id = place(client, qty=10, price=100.0).get_json()["order"]["order_id"]
    trading.handler("trades.XYZ", trade("amy", "mm_beta", 10, 99.0, buy_id=order_id))

    a = account(client)
    assert (a["cash"], a["reserved"], a["open_orders"]) == (19010.0, 0.0, [])
    assert a["positions"][0]["quantity"] == 10
    assert a["equity"] == 20000.0              # 10 shares valued at the last trade, 99.00

    assert place(client, side="SELL", qty=10, price=101.0).status_code == 202
    assert place(client, side="SELL", qty=1, price=101.0).status_code == 400


# R11: cancel asks the exchange, and the money comes back when the exchange answers
def test_api_cancel_order(signed_in):
    client, trading, _ = signed_in
    order_id = place(client, qty=10, price=100.0).get_json()["order"]["order_id"]

    reply = client.delete(f"/api/v1/trading/orders/{order_id}")
    assert reply.status_code == 202
    key, message = FakePublisher.sent[-1]
    assert key == "cancel.XYZ"
    assert (message["order_id"], message["username"]) == (order_id, "amy")
    assert account(client)["reserved"] == 1000.0      # still held until the exchange answers

    trading.handler("cancelled.XYZ", {"order_id": order_id, "username": "amy", "symbol": "XYZ", "found": True})
    a = account(client)
    assert (a["reserved"], a["available"], a["open_orders"]) == (0.0, 20000.0, [])


# R11: an unknown order, or someone else's, can't be cancelled
def test_api_cancel_unknown_order(signed_in):
    client, _, _ = signed_in
    reply = client.delete("/api/v1/trading/orders/nope")
    assert reply.status_code == 404
    assert reply.get_json()["error"]["code"] == "unknown_order"


# R11: if the exchange says the order is not in its book, the money is freed anyway
def test_api_cancel_not_found_frees_the_money(signed_in):
    client, trading, _ = signed_in
    order_id = place(client, qty=10, price=100.0).get_json()["order"]["order_id"]
    trading.handler("cancelled.XYZ", {"order_id": order_id, "username": "amy", "symbol": "XYZ", "found": False})
    assert account(client)["available"] == 20000.0


# R8: the wallet survives a restart because it is rebuilt from the stored trades
def test_api_wallet_survives_restart(tmp_path, monkeypatch):
    app, trading = make_app(tmp_path, monkeypatch)
    client = app.test_client()
    client.post("/api/v1/auth/register", json={"username": "amy", "password": "pass-word-99"})
    order_id = place(client, qty=10, price=100.0).get_json()["order"]["order_id"]
    message = trade("amy", "mm_beta", 10, 100.0, buy_id=order_id)
    message.update(trade_id="t1", aggressor="BUY", timestamp=__import__("time").time())
    trading.handler("trades.XYZ", message)
    app.config["recorder"].flush()
    app.config["shutdown"]()

    again, _ = make_app(tmp_path, monkeypatch)
    client = again.test_client()
    client.post("/api/v1/auth/login", json={"username": "amy", "password": "pass-word-99"})
    a = account(client)
    assert a["cash"] == 19000.0
    assert a["positions"][0]["quantity"] == 10
    again.config["shutdown"]()


# R8: deleting the trade records starts every wallet again
def test_api_clearing_trades_resets_wallets(signed_in):
    client, trading, _ = signed_in
    order_id = place(client, qty=10, price=100.0).get_json()["order"]["order_id"]
    trading.handler("trades.XYZ", trade("amy", "mm_beta", 10, 100.0, buy_id=order_id))
    assert account(client)["cash"] == 19000.0

    assert client.delete("/api/v1/records?kind=trades").status_code == 204
    a = account(client)
    assert (a["cash"], a["positions"]) == (20000.0, [])


# with accounts switched off there are no wallets and orders are not limited
def test_api_without_accounts(tmp_path, monkeypatch):
    app, _ = make_app(tmp_path, monkeypatch, login_required=False)
    client = app.test_client()
    assert client.get("/api/v1/trading/account").get_json() == {"enabled": False}
    reply = client.post("/api/v1/trading/orders", json={
        "username": "bob", "side": "BUY", "quantity": 100, "price": 65000.0, "symbol": "BTCUSDT"})
    assert reply.status_code == 202
    assert client.delete("/api/v1/trading/orders/x").status_code == 404
    app.config["shutdown"]()
