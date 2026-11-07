# tests for the trading order book (task2_trading/order_book.py)
# no RabbitMQ needed
# each test makes a new order book, adds some orders,
# then checks which trades happened

import pytest

from task2_trading.order_book import (
    MatchingEngine,
    OrderBook,
    make_order,
    order_from_message,
)


# helper to make an order quickly
# qty can be changed to test half filled orders
def order(user, side, price, qty=100, symbol="XYZ"):
    o = make_order(user, side, 100, price, symbol)
    o.quantity = qty
    return o


# buy at 10 and sell at 11 don't match, both stay in the book
def test_no_match_stays_in_book():
    book = OrderBook()

    assert book.submit(order("a", "BUY", 10)) == []
    assert book.submit(order("b", "SELL", 11)) == []

    assert len(book) == 2
    assert book.best_bid().price == 10
    assert book.best_ask().price == 11


# buyer pays the price of the order that was waiting (the seller's price)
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

    # the order book is empty now
    assert len(book) == 0
    assert book.last_price == 10.00


# same rule the other way: buyer was waiting so the price is 10.50
def test_sell_matches_buy_at_waiting_price():
    book = OrderBook()
    book.submit(order("buyer", "BUY", 10.50))
    t = book.submit(order("seller", "SELL", 10.00))[0]

    assert t.price == 10.50
    assert t.aggressor == "SELL"   # the seller started the trade


# same price on both sides is a match
def test_equal_prices_match():
    book = OrderBook()
    book.submit(order("a", "SELL", 10))
    trades = book.submit(order("b", "BUY", 10))
    assert len(trades) == 1


# the cheapest seller is matched first
def test_best_price_goes_first():
    book = OrderBook()
    book.submit(order("expensive", "SELL", 10.50))
    book.submit(order("cheap", "SELL", 10.40))
    t = book.submit(order("buyer", "BUY", 11))[0]

    assert t.seller == "cheap"
    assert t.price == 10.40


# same price - whoever came first goes first
def test_first_come_first_served():
    book = OrderBook()
    book.submit(order("first", "BUY", 10))
    book.submit(order("second", "BUY", 10))
    t = book.submit(order("seller", "SELL", 9))[0]

    assert t.buyer == "first"
    assert book.best_bid().username == "second"   # second is still waiting


# a big buy order uses up 2 sellers, the rest (50) waits in the book
def test_big_order_uses_many_sellers():
    book = OrderBook()
    book.submit(order("s1", "SELL", 10, qty=100))
    book.submit(order("s2", "SELL", 11, qty=100))
    trades = book.submit(order("b", "BUY", 11, qty=250))

    assert len(trades) == 2
    assert (trades[0].seller, trades[0].price, trades[0].quantity) == ("s1", 10, 100)
    assert (trades[1].seller, trades[1].price, trades[1].quantity) == ("s2", 11, 100)

    assert book.best_bid().quantity == 50
    assert book.best_ask() is None


# different symbols (stocks) never match each other
def test_symbols_are_kept_separate():
    eng = MatchingEngine()
    eng.submit(order("a", "SELL", 10, symbol="XYZ"))

    assert eng.submit(order("b", "BUY", 20, symbol="ABC")) == []
    assert len(eng.submit(order("c", "BUY", 10, symbol="XYZ"))) == 1


# orders at the same price are added together in the depth view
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


# bad orders give an error with the right message
@pytest.mark.parametrize(
    "args, msg",
    [
        (("u", "HOLD", 100, 10), "side"),            # not BUY or SELL
        (("u", "BUY", 50, 10), "fixed"),             # quantity must be 100
        (("u", "BUY", "x", 10), "integer"),          # quantity not a number
        (("u", "BUY", 100, -1), "positive"),         # negative price
        (("u", "BUY", 100, "abc"), "number"),        # price not a number
        (("u", "BUY", 100, "inf"), "finite"),        # infinite price
        (("bad name", "BUY", 100, 10), "username"),  # space in name
        (("u", "BUY", 100, 10, "x.y"), "symbol"),    # dot in symbol
    ],
)
def test_bad_orders_rejected(args, msg):
    with pytest.raises(ValueError, match=msg):
        make_order(*args)


# small letters are changed to capitals and price is rounded to 2 decimals
def test_order_is_cleaned_up():
    o = make_order("u", "buy", "100", "10.456", "xyz")

    assert o.side == "BUY"
    assert o.symbol == "XYZ"
    assert o.price == 10.46


# the exchange checks orders again when they arrive
def test_exchange_checks_orders_again():
    # missing quantity and price
    with pytest.raises(ValueError, match="missing"):
        order_from_message({"username": "u", "side": "BUY"})

    # a good order keeps its id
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
    assert book.best_ask().username == "ann"
