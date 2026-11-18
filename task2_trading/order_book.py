# the order book and the matching rules for task 2
# a buyer gets matched with the cheapest seller, if the price is ok for them
# a seller gets matched with the highest buyer, if the price is ok for them
# if two orders have the same price, the one that came first goes first
# the trade uses the price of the order that was already waiting

import heapq
import itertools
import math
import re
import time
import uuid
from dataclasses import asdict, dataclass, field

EXCHANGE = "trading"
DEFAULT_SYMBOL = "XYZ"
FIXED_QUANTITY = 100
MAX_QUANTITY = 1_000_000
ORDER_QUEUE = "exchange.orders"
SIDES = ("BUY", "SELL")

SYMBOL_RE = re.compile(r"^[A-Z0-9]{1,10}$")
USER_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

# gives each order a number so we know which one came first
order_numbers = itertools.count(1)


def orders_key(symbol):
    return f"orders.{symbol}"


def trades_key(symbol):
    return f"trades.{symbol}"


def book_key(symbol):
    return f"book.{symbol}"


def prices_key(symbol):
    return f"prices.{symbol}"


def cancel_key(symbol):
    return f"cancel.{symbol}"


def cancelled_key(symbol):
    return f"cancelled.{symbol}"


@dataclass
class Order:
    order_id: str
    username: str
    side: str
    quantity: int
    price: float
    symbol: str = DEFAULT_SYMBOL
    timestamp: float = field(default_factory=time.time)
    seq: int = field(default_factory=lambda: next(order_numbers))

    # turns the order into a dictionary so we can send it
    def to_message(self):
        message = asdict(self)
        message.pop("seq")   # we don't need to send the order number
        return message


@dataclass
class Trade:
    trade_id: str
    symbol: str
    price: float
    quantity: int
    buyer: str
    seller: str
    buy_order_id: str
    sell_order_id: str
    aggressor: str   # BUY or SELL, whoever sent the new order that made the trade
    timestamp: float

    def to_message(self):
        return asdict(self)


# ---------- checking the input ----------
# these give an error if something is wrong

def validate_symbol(symbol):
    symbol = str(symbol or "").strip().upper()
    if not SYMBOL_RE.match(symbol):
        raise ValueError(f"invalid symbol '{symbol}' (1-10 letters/digits)")
    return symbol


def validate_side(side):
    side = str(side or "").strip().upper()
    if side not in SIDES:
        raise ValueError(f"invalid side '{side}': must be BUY or SELL")
    return side


def validate_quantity(quantity, fixed=True):
    try:
        qty = int(str(quantity).strip())
    except (TypeError, ValueError):
        raise ValueError(f"quantity must be an integer, got '{quantity}'") from None
    if qty <= 0:
        raise ValueError("quantity must be positive")
    if fixed and qty != FIXED_QUANTITY:
        raise ValueError(f"quantity is fixed at {FIXED_QUANTITY} shares for this exchange")
    if qty > MAX_QUANTITY:
        raise ValueError(f"quantity must be {MAX_QUANTITY} or less")
    return qty


def validate_price(price):
    try:
        value = float(str(price).strip())
    except (TypeError, ValueError):
        raise ValueError(f"price must be a number, got '{price}'") from None
    # also stop "inf" and "nan" because float() lets them through
    if not math.isfinite(value) or value <= 0:
        raise ValueError("price must be a positive, finite number")
    return round(value, 2)


def validate_username(name):
    name = str(name or "").strip()
    if not USER_RE.match(name):
        raise ValueError(f"invalid username '{name}'")
    return name


# makes a new order and checks everything is ok
# fixed=False lets the website send any whole number of shares
def make_order(username, side, quantity, price, symbol=DEFAULT_SYMBOL, fixed=True):
    return Order(
        order_id=uuid.uuid4().hex[:12],
        username=validate_username(username),
        side=validate_side(side),
        quantity=validate_quantity(quantity, fixed),
        price=validate_price(price),
        symbol=validate_symbol(symbol),
    )


# check the order again when it arrives, in case someone sent a wrong one
def order_from_message(payload):
    required = ("username", "side", "quantity", "price")
    missing = [name for name in required if name not in payload]
    if missing:
        raise ValueError(f"order missing field(s): {', '.join(missing)}")

    order = make_order(
        payload["username"],
        payload["side"],
        payload["quantity"],
        payload["price"],
        payload.get("symbol", DEFAULT_SYMBOL),
        fixed=False,
    )
    # keep the same order id the sender used
    if payload.get("order_id"):
        order.order_id = str(payload["order_id"])[:64]
    return order


# ---------- the order book (one per stock) ----------

class OrderBook:
    # bids (buyers) and asks (sellers) are heaps, the best order is always at [0]
    # for asks the cheapest price is first
    # for bids we use -price so the highest price is first
    # seq is there so the older order goes first when prices are the same

    def __init__(self, symbol=DEFAULT_SYMBOL):
        self.symbol = symbol
        self.bids = []
        self.asks = []
        self.last_price = None

    # the buyer with the highest price
    def best_bid(self):
        if not self.bids:
            return None
        return self.bids[0][2]

    # the seller with the lowest price
    def best_ask(self):
        if not self.asks:
            return None
        return self.asks[0][2]

    # number of orders waiting
    def __len__(self):
        return len(self.bids) + len(self.asks)

    # the best 5 prices for buyers and sellers, used by the website
    def depth(self, levels=5):

        def summarise(entries, sign):
            totals = {}
            # only look at the first 200 so it stays fast
            for _, _, order in sorted(entries)[:200]:
                totals[order.price] = totals.get(order.price, 0) + order.quantity
            # bids go from highest price, asks go from lowest price
            best_prices = sorted(totals, key=lambda price: sign * price)[:levels]
            return [{"price": price, "quantity": totals[price]} for price in best_prices]

        return {
            "symbol": self.symbol,
            "bids": summarise(self.bids, -1),
            "asks": summarise(self.asks, 1),
            "last_price": self.last_price,
            "timestamp": time.time(),
        }

    # takes a waiting order out of the book, gives back the order or None
    def cancel(self, order_id, username):
        for side in (self.bids, self.asks):
            for entry in side:
                order = entry[2]
                if order.order_id == order_id and order.username == username:
                    side.remove(entry)
                    heapq.heapify(side)
                    return order
        return None

    # tries to match a new order and gives back the trades it made
    def submit(self, order):
        if order.symbol != self.symbol:
            raise ValueError("order symbol does not match this book")

        trades = []
        remaining = order.quantity

        # buyers look at the sellers and sellers look at the buyers
        if order.side == "BUY":
            opposite = self.asks
        else:
            opposite = self.bids

        own_orders = []

        while remaining > 0 and opposite:
            waiting = opposite[0][2]   # the best order on the other side

            if order.side == "BUY":
                good_price = waiting.price <= order.price
            else:
                good_price = waiting.price >= order.price
            if not good_price:
                break   # price is not ok, so stop looking

            if waiting.username == order.username:
                own_orders.append(heapq.heappop(opposite))
                continue

            quantity = min(remaining, waiting.quantity)
            if order.side == "BUY":
                buy_order, sell_order = order, waiting
            else:
                buy_order, sell_order = waiting, order

            trades.append(Trade(
                trade_id=uuid.uuid4().hex[:12],
                symbol=self.symbol,
                price=waiting.price,   # use the price of the order that was waiting
                quantity=quantity,
                buyer=buy_order.username,
                seller=sell_order.username,
                buy_order_id=buy_order.order_id,
                sell_order_id=sell_order.order_id,
                aggressor=order.side,
                timestamp=time.time(),
            ))
            self.last_price = waiting.price
            remaining -= quantity
            waiting.quantity -= quantity
            if waiting.quantity == 0:
                heapq.heappop(opposite)

        for entry in own_orders:
            heapq.heappush(opposite, entry)

        # if there is still some left, it waits in the book
        if remaining > 0:
            order.quantity = remaining
            if order.side == "BUY":
                heapq.heappush(self.bids, (-order.price, order.seq, order))
            else:
                heapq.heappush(self.asks, (order.price, order.seq, order))
        return trades


# keeps a separate order book for each stock
class MatchingEngine:

    def __init__(self):
        self.books = {}

    def book(self, symbol):
        if symbol not in self.books:
            self.books[symbol] = OrderBook(symbol)
        return self.books[symbol]

    def submit(self, order):
        return self.book(order.symbol).submit(order)
