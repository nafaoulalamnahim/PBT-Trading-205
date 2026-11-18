# tests for the live price feed and the simulator that follows it (assessment 3)

import json
import random

import pytest

from task2_trading.order_book import MatchingEngine, make_order, prices_key
from task2_trading.price_feed import Throttle, pump, stream_url, tick_from_message
from web.simulation import BUYERS, LIVE_SPREAD, SELLERS, MarketSimulator
from web.state import FEED_STALE_AFTER, MarketState


# ================= helpers =================

# a Binance mini ticker message
def ticker(symbol="BTCUSDT", price="98765.4321"):
    return {"e": "24hrMiniTicker", "E": 1, "s": symbol, "c": price, "o": "1", "h": "1", "l": "1"}


# a fake socket: gives the messages one by one, then the connection drops
class FakeSocket:
    def __init__(self, messages):
        self.messages = list(messages)

    def recv(self):
        if not self.messages:
            raise OSError("connection lost")
        return self.messages.pop(0)


class FakePublisher:
    def __init__(self):
        self.sent = []

    def publish(self, key, payload, persistent=False):
        self.sent.append((key, payload))


def simulator(reference=None, last=None):
    return MarketSimulator("unused", lambda symbol: last, reference)


# ================= reading Binance messages =================

# R1: one address covers every symbol
def test_stream_url_lists_every_symbol():
    url = stream_url(["BTCUSDT", "ETHUSDT"], "wss://example/stream")
    assert url == "wss://example/stream?streams=btcusdt@miniTicker/ethusdt@miniTicker"


# R1: a ticker becomes our price message
def test_tick_from_plain_message():
    tick = tick_from_message(ticker(), timestamp=50.0)
    assert tick == {"symbol": "BTCUSDT", "price": 98765.43, "source": "binance", "timestamp": 50.0}


# R1: combined streams wrap the ticker in "data", and arrive as text
def test_tick_from_combined_text_message():
    text = json.dumps({"stream": "ethusdt@miniTicker", "data": ticker("ETHUSDT", "3500.10")})
    tick = tick_from_message(text)
    assert (tick["symbol"], tick["price"]) == ("ETHUSDT", 3500.10)


# R1: anything that is not a good price is ignored, never an error
@pytest.mark.parametrize("bad", [
    "not json",
    "[1, 2]",
    {"result": None, "id": 1},
    {"data": "text"},
    ticker(price="abc"),
    ticker(price="0"),
    ticker(price="-5"),
    ticker(price="nan"),
    ticker(symbol="btc/usdt"),
    {"s": "BTCUSDT"},
])
def test_bad_messages_are_ignored(bad):
    assert tick_from_message(bad) is None


# R1: at most one price per symbol per second
def test_throttle_limits_each_symbol():
    throttle = Throttle(gap=1.0)
    assert throttle.allow("BTCUSDT", 100.0)
    assert not throttle.allow("BTCUSDT", 100.5)
    assert throttle.allow("ETHUSDT", 100.5)
    assert throttle.allow("BTCUSDT", 101.0)


# R1: prices go to RabbitMQ as prices.<SYMBOL>, bad messages are skipped
def test_pump_publishes_prices():
    socket = FakeSocket([
        json.dumps({"data": ticker("BTCUSDT", "100000")}),
        "garbage",
        json.dumps({"data": ticker("ETHUSDT", "3500")}),
    ])
    publisher = FakePublisher()

    # the socket drops at the end; main() catches that and reconnects
    with pytest.raises(OSError):
        pump(socket, publisher, Throttle(gap=0), show=lambda line: None)

    assert [key for key, _ in publisher.sent] == [prices_key("BTCUSDT"), prices_key("ETHUSDT")]
    assert publisher.sent[0][1]["price"] == 100000.0


# ================= the website's data =================

# R4: a live price shows up in the symbol list and its statistics
def test_market_state_stores_live_price():
    m = MarketState()
    m.on_price({"symbol": "BTCUSDT", "price": 100000.0, "source": "binance"})

    assert m.has_symbol("BTCUSDT")
    stats = m.stats("BTCUSDT")
    assert stats["reference"] == 100000.0
    assert stats["feed_live"] is True
    assert stats["gap_pct"] is None   # no trades yet


# R4: the gap compares our last trade with the real price
def test_gap_between_exchange_and_live_price():
    m = MarketState()
    m.on_price({"symbol": "BTCUSDT", "price": 100000.0})
    m.on_trade({"symbol": "BTCUSDT", "price": 100500.0, "quantity": 100,
                "buyer": "b", "seller": "s", "timestamp": 1.0})
    assert m.stats("BTCUSDT")["gap_pct"] == 0.5


# R3: an old price is not trusted
def test_live_price_goes_stale():
    m = MarketState()
    m.on_price({"symbol": "BTCUSDT", "price": 100000.0}, now=1000.0)

    assert m.reference_price("BTCUSDT", now=1000.0 + FEED_STALE_AFTER) == 100000.0
    assert m.reference_price("BTCUSDT", now=1000.0 + FEED_STALE_AFTER + 0.1) is None
    assert m.reference_price("XYZ") is None

    feed = m.feed(now=1000.0 + FEED_STALE_AFTER + 5)
    assert feed["live"] is False
    assert feed["symbols"][0]["age_seconds"] == FEED_STALE_AFTER + 5


# R4: a bad price message is rejected
@pytest.mark.parametrize("price", [0, -1, "abc", None])
def test_market_state_rejects_bad_price(price):
    with pytest.raises((TypeError, ValueError)):
        MarketState().on_price({"symbol": "BTCUSDT", "price": price})


# ================= the simulator =================

# R2: with a live price, every bot order is close to it
def test_simulator_quotes_around_live_price():
    sim = simulator(reference=lambda symbol: 100000.0)
    rng = random.Random(1)
    mids = {"BTCUSDT": 10.0}

    prices = [sim.next_quote(rng, "BTCUSDT", mids)[1] for _ in range(500)]

    assert max(abs(p - 100000.0) for p in prices) < 100000.0 * LIVE_SPREAD * 6
    assert sim.sources["BTCUSDT"] == "live"


# R3: without a live price the bots go back to the random walk
def test_simulator_falls_back_to_random_walk():
    sim = simulator(reference=lambda symbol: None, last=20.0)
    rng = random.Random(1)
    mids = {"XYZ": 10.0}

    side, price = sim.next_quote(rng, "XYZ", mids)

    assert side in ("BUY", "SELL")
    assert 18.0 < price < 22.0          # near the last trade, not the live price
    assert sim.sources["XYZ"] == "simulated"


# R3: the old behaviour still works when no feed is connected at all
def test_simulator_without_feed():
    sim = MarketSimulator("unused", lambda symbol: None)
    side, price = sim.next_quote(random.Random(2), "XYZ", {"XYZ": 10.0})
    assert 9.0 < price < 11.0


# R3: the feed dying in the middle switches the source
def test_simulator_switches_when_feed_dies():
    live = {"price": 100000.0}
    sim = simulator(reference=lambda symbol: live["price"], last=100000.0)
    rng = random.Random(3)
    mids = {"BTCUSDT": 10.0}

    sim.next_quote(rng, "BTCUSDT", mids)
    assert sim.sources["BTCUSDT"] == "live"

    live["price"] = None
    sim.next_quote(rng, "BTCUSDT", mids)
    assert sim.sources["BTCUSDT"] == "simulated"


# R2: run the bots against the real matching engine while the live price climbs 2%.
# The exchange's last trade must stay close to the live price the whole way.
def test_exchange_tracks_a_moving_live_price():
    live = {"price": 100000.0}
    sim = simulator(reference=lambda symbol: live["price"])
    engine = MatchingEngine()
    rng = random.Random(7)
    mids = {"BTCUSDT": live["price"]}

    worst_gap = 0.0
    trades = 0
    for step in range(3000):
        live["price"] = 100000.0 * (1 + 0.02 * step / 3000)
        side, price = sim.next_quote(rng, "BTCUSDT", mids)
        trader = rng.choice(BUYERS if side == "BUY" else SELLERS)
        made = engine.submit(make_order(trader, side, 100, price, "BTCUSDT"))
        trades += len(made)
        if made and step > 100:
            gap = abs(made[-1].price - live["price"]) / live["price"]
            worst_gap = max(worst_gap, gap)

    assert trades > 500
    assert worst_gap < 0.005   # never more than 0.5% away


# ================= the api (RabbitMQ replaced by fakes) =================

# stands in for the RabbitMQ subscriber and remembers the handler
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


class FakeBrokerPublisher(FakePublisher):
    def __init__(self, endpoint, exchange, exchange_type="topic"):
        super().__init__()

    def declare_queue(self, queue, bindings, durable=True):
        pass

    def close(self):
        pass


@pytest.fixture
def app_with_fake_broker(tmp_path, monkeypatch):
    import web.app

    FakeSubscriber.made = []
    monkeypatch.setattr(web.app, "Subscriber", FakeSubscriber)
    monkeypatch.setattr(web.app, "Publisher", FakeBrokerPublisher)
    app = web.app.create_app(
        "localhost:5672", database=f"sqlite:///{tmp_path / 'web.db'}",
        login_required=False, secret="test",
    )
    trading = next(s for s in FakeSubscriber.made if s.exchange == "trading")
    yield app.test_client(), trading
    app.config["shutdown"]()


# R1/R4: the website listens for prices.* and shows what arrives
def test_api_shows_live_price(app_with_fake_broker):
    client, trading = app_with_fake_broker
    assert "prices.*" in trading.bindings

    assert client.get("/api/v1/trading/feed").get_json()["live"] is False

    trading.handler("prices.BTCUSDT", {"symbol": "BTCUSDT", "price": 100000.0, "source": "binance"})

    feed = client.get("/api/v1/trading/feed").get_json()
    assert feed["live"] is True
    assert feed["symbols"][0]["symbol"] == "BTCUSDT"

    stats = client.get("/api/v1/trading/symbols/BTCUSDT").get_json()
    assert stats["reference"] == 100000.0
    assert stats["feed_live"] is True


# R4: a broken price message does not crash the website
def test_api_ignores_bad_price_message(app_with_fake_broker):
    client, trading = app_with_fake_broker
    trading.handler("prices.BTCUSDT", {"symbol": "BTCUSDT", "price": "abc"})
    trading.handler("prices.BTCUSDT", {"symbol": "BTCUSDT"})
    assert client.get("/api/v1/trading/feed").get_json()["symbols"] == []


# R4: the new address is in the api docs
def test_feed_is_documented():
    from web.openapi import build_spec

    spec = build_spec()
    assert "/trading/feed" in spec["paths"]
    assert "Feed" in spec["components"]["schemas"]


# ================= reconnecting =================

# R3: the feed keeps trying when the connection fails, and carries on after a drop
def test_feed_reconnects_after_failures(monkeypatch, capsys):
    import sys
    import types

    from task2_trading import price_feed

    publisher = FakePublisher()
    publisher.close = lambda: None
    attempts = []
    waits = []

    def create_connection(url, timeout=None, sslopt=None):
        attempts.append(url)
        if len(attempts) == 1:
            raise OSError("no internet")
        if len(attempts) == 2:
            socket = FakeSocket([json.dumps({"data": ticker("BTCUSDT", "100000")})])
            socket.close = lambda: None
            return socket
        raise KeyboardInterrupt   # stands in for Ctrl+C

    fake = types.SimpleNamespace(
        create_connection=create_connection, WebSocketException=RuntimeError
    )
    monkeypatch.setitem(sys.modules, "websocket", fake)
    monkeypatch.setattr(price_feed, "Publisher", lambda endpoint, exchange: publisher)
    monkeypatch.setattr(price_feed.time, "sleep", waits.append)

    assert price_feed.main(["localhost:5672", "--symbols", "BTCUSDT"]) == 0

    assert len(attempts) == 3
    assert waits == [1]                       # waited once, after the first failure
    assert [key for key, _ in publisher.sent] == ["prices.BTCUSDT"]
    output = capsys.readouterr().out
    assert "OFFLINE" in output and "CONNECTED" in output and "LOST" in output


# R1: a wrong symbol stops the feed with a clear error
def test_feed_rejects_bad_symbol(monkeypatch, capsys):
    import sys
    import types

    from task2_trading import price_feed

    monkeypatch.setitem(sys.modules, "websocket", types.SimpleNamespace())
    assert price_feed.main(["localhost:5672", "--symbols", "btc/usdt"]) == 1
    assert "invalid symbol" in capsys.readouterr().err
