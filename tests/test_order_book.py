# tests for the order book (task2_trading/order_book.py), no RabbitMQ needed

import pytest

from task2_trading.order_book import (
    MatchingEngine,
    OrderBook,
    make_order,
    order_from_message,
)


# qty can differ from 100 to test partial fills
def order(user, side, price, qty=100, symbol="XYZ"):
    o = make_order(user, side, 100, price, symbol)
    o.quantity = qty
    return o


# the best orders, checked so the type checker knows the book is not empty
def bid(book):
    best = book.best_bid()
    assert best is not None
    return best


def ask(book):
    best = book.best_ask()
    assert best is not None
    return best


def test_no_match_stays_in_book():
    book = OrderBook()

    assert book.submit(order("a", "BUY", 10)) == []
    assert book.submit(order("b", "SELL", 11)) == []

    assert len(book) == 2
    assert bid(book).price == 10
    assert ask(book).price == 11


# the trade uses the price of the order that was already waiting
def test_buy_matches_sell_at_waiting_price():
    book = OrderBook()
    book.submit(order("seller", "SELL", 10.00))
    trades = book.submit(order("buyer", "BUY", 10.50))

    assert len(trades) == 1
    t = trades[0]
    assert t.price == 10.00
    assert t.buyer == "buyer"
    assert t.seller == "seller"
    assert t.quantity == 100

    assert len(book) == 0
    assert book.last_price == 10.00


def test_sell_matches_buy_at_waiting_price():
    book = OrderBook()
    book.submit(order("buyer", "BUY", 10.50))
    t = book.submit(order("seller", "SELL", 10.00))[0]

    assert t.price == 10.50
    assert t.aggressor == "SELL"


def test_equal_prices_match():
    book = OrderBook()
    book.submit(order("a", "SELL", 10))
    trades = book.submit(order("b", "BUY", 10))
    assert len(trades) == 1


def test_best_price_goes_first():
    book = OrderBook()
    book.submit(order("expensive", "SELL", 10.50))
    book.submit(order("cheap", "SELL", 10.40))
    t = book.submit(order("buyer", "BUY", 11))[0]

    assert t.seller == "cheap"
    assert t.price == 10.40


def test_first_come_first_served():
    book = OrderBook()
    book.submit(order("first", "BUY", 10))
    book.submit(order("second", "BUY", 10))
    t = book.submit(order("seller", "SELL", 9))[0]

    assert t.buyer == "first"
    assert bid(book).username == "second"


def test_big_order_uses_many_sellers():
    book = OrderBook()
    book.submit(order("s1", "SELL", 10, qty=100))
    book.submit(order("s2", "SELL", 11, qty=100))
    trades = book.submit(order("b", "BUY", 11, qty=250))

    assert len(trades) == 2
    assert (trades[0].seller, trades[0].price, trades[0].quantity) == ("s1", 10, 100)
    assert (trades[1].seller, trades[1].price, trades[1].quantity) == ("s2", 11, 100)

    assert bid(book).quantity == 50
    assert book.best_ask() is None


def test_symbols_are_kept_separate():
    eng = MatchingEngine()
    eng.submit(order("a", "SELL", 10, symbol="XYZ"))

    assert eng.submit(order("b", "BUY", 20, symbol="ABC")) == []
    assert len(eng.submit(order("c", "BUY", 10, symbol="XYZ"))) == 1


def test_depth_adds_up_same_price():
    book = OrderBook()
    book.submit(order("a", "BUY", 10))
    book.submit(order("b", "BUY", 10))
    book.submit(order("c", "BUY", 9))

    d = book.depth()
    assert d["bids"] == [
        {"price": 10, "quantity": 200},
        {"price": 9, "quantity": 100},
    ]


@pytest.mark.parametrize(
    "args, msg",
    [
        (("u", "HOLD", 100, 10), "side"),
        (("u", "BUY", 50, 10), "fixed"),
        (("u", "BUY", "x", 10), "integer"),
        (("u", "BUY", 100, -1), "positive"),
        (("u", "BUY", 100, "abc"), "number"),
        (("u", "BUY", 100, "inf"), "finite"),
        (("bad name", "BUY", 100, 10), "username"),
        (("u", "BUY", 100, 10, "x.y"), "symbol"),
    ],
)
def test_bad_orders_rejected(args, msg):
    with pytest.raises(ValueError, match=msg):
        make_order(*args)


def test_order_is_cleaned_up():
    o = make_order("u", "buy", "100", "10.456", "xyz")

    assert o.side == "BUY"
    assert o.symbol == "XYZ"
    assert o.price == 10.46


def test_exchange_checks_orders_again():
    with pytest.raises(ValueError, match="missing"):
        order_from_message({"username": "u", "side": "BUY"})

    msg = {"username": "u", "side": "SELL", "quantity": 100, "price": 5, "order_id": "abc"}
    o = order_from_message(msg)
    assert o.order_id == "abc"


def test_no_trade_with_yourself():
    book = OrderBook()
    book.submit(order("ann", "SELL", 10))

    assert book.submit(order("ann", "BUY", 11)) == []
    assert len(book) == 2


def test_skips_own_order_and_trades_with_next():
    book = OrderBook()
    book.submit(order("ann", "SELL", 10))
    book.submit(order("bob", "SELL", 10.5))

    trades = book.submit(order("ann", "BUY", 11))

    assert len(trades) == 1
    assert trades[0].seller == "bob"
    assert trades[0].price == 10.5
    assert ask(book).username == "ann"