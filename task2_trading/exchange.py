#!/usr/bin/env python3
# the exchange for task 2
# it gets the orders, matches buyers with sellers and sends out the trades
# how to run: python3 task2_trading/exchange.py <endpoint>

import argparse
import logging
import os
import sys
import time

# lets us import files from the main project folder
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.mq import MiddlewareError, Publisher, Subscriber, install_sigterm_handler, wait_forever
from task2_trading.order_book import (
    EXCHANGE,
    ORDER_QUEUE,
    MatchingEngine,
    book_key,
    cancelled_key,
    order_from_message,
    trades_key,
    validate_symbol,
)


# the time now, for example 14:05:09
def now():
    return time.strftime("%H:%M:%S")


# shows the price with 2 decimals, or - if there is no order
def price_text(order):
    if order is None:
        return "-"
    return f"{order.price:.2f}"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Order matching exchange")
    parser.add_argument("endpoint", help="RabbitMQ address, e.g. localhost:5672")
    args = parser.parse_args(argv)
    install_sigterm_handler()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    engine = MatchingEngine()

    try:
        publisher = Publisher(args.endpoint, EXCHANGE)
    except (MiddlewareError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    # takes a waiting order out of the book and tells everyone the result
    def on_cancel(payload):
        try:
            symbol = validate_symbol(payload.get("symbol"))
        except ValueError as error:
            print(f"[{now()}] REJECTED cancel {payload}: {error}")
            return
        order_id = str(payload.get("order_id", ""))
        username = str(payload.get("username", ""))
        book = engine.book(symbol)
        order = book.cancel(order_id, username)

        # found=False means it was not waiting any more (already matched, or never arrived)
        answer = {"order_id": order_id, "username": username, "symbol": symbol,
                  "found": order is not None, "timestamp": time.time()}
        if order is not None:
            answer.update(side=order.side, price=order.price, quantity=order.quantity)
            print(f"[{now()}] CANCEL {username:<10} {order.side:<4} "
                  f"{order.quantity} {symbol} @ {order.price:.2f}")
        else:
            print(f"[{now()}] CANCEL {username:<10} order {order_id} is not in the book")
        publisher.publish(cancelled_key(symbol), answer)
        publisher.publish(book_key(symbol), book.depth())

    # this runs every time a new order or a cancel comes in
    def on_order(routing_key, payload):
        if routing_key.startswith("cancel."):
            on_cancel(payload)
            return
        try:
            order = order_from_message(payload)
        except ValueError as error:
            print(f"[{now()}] REJECTED {payload}: {error}")
            return
        print(f"[{now()}] ORDER  {order.username:<10} {order.side:<4} "
              f"{order.quantity} {order.symbol} @ {order.price:.2f}")

        trades = engine.submit(order)
        for trade in trades:
            publisher.publish(trades_key(trade.symbol), trade.to_message())
            print(f"[{now()}] TRADE  {trade.quantity} {trade.symbol} @ {trade.price:.2f}"
                  f"  buyer={trade.buyer} seller={trade.seller}")
        if not trades:
            print(f"[{now()}]        no match - added to book")

        # send the order book so the website can show it
        book = engine.book(order.symbol)
        publisher.publish(book_key(order.symbol), book.depth())
        print(f"[{now()}] BOOK   {order.symbol}: best bid {price_text(book.best_bid())} / "
              f"best ask {price_text(book.best_ask())} ({len(book)} resting)")

    print(f"Exchange starting on {args.endpoint} "
          "(orders queued while it was offline are processed first)...")

    # durable=True keeps the orders that were sent while the exchange was off
    # exclusive_consumer=True makes sure only one exchange can run
    try:
        subscriber = Subscriber(
            args.endpoint,
            EXCHANGE,
            ["orders.*", "cancel.*"],
            on_order,
            queue=ORDER_QUEUE,
            durable=True,
            exclusive_consumer=True,
            name="exchange-sub",
        ).start_and_wait()
    except (MiddlewareError, ValueError) as error:
        message = str(error)
        if "ACCESS_REFUSED" in message or "exclusive" in message.lower():
            message = "another exchange is already running (only one allowed)"
        print(f"error: {message}", file=sys.stderr)
        publisher.close()
        return 1

    print("Exchange ready. Waiting for orders (Ctrl+C to stop)...")
    try:
        wait_forever(subscriber)
    except MiddlewareError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    finally:
        publisher.close()
    print("Exchange stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
