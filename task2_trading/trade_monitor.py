#!/usr/bin/env python3
# prints all the trades as they happen, add --orders to see the orders too
# I use it for testing
# how to run: python3 task2_trading/trade_monitor.py <endpoint> [--orders]

import argparse
import os
import sys
import time

# lets us import files from the main project folder
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.mq import MiddlewareError, Subscriber, install_sigterm_handler, wait_forever
from task2_trading.order_book import EXCHANGE


# shows the price with 2 decimals
def money(value):
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return str(value)


# prints one trade or order
def show(routing_key, message):
    now = time.strftime("%H:%M:%S")
    # use .get() so it doesn't crash if something is missing
    quantity = message.get("quantity")
    symbol = message.get("symbol")
    price = money(message.get("price"))

    if routing_key.startswith("trades."):
        print(f"[{now}] TRADE {quantity} {symbol} @ {price}  "
              f"{message.get('buyer')} <- {message.get('seller')}")
    else:
        print(f"[{now}] ORDER {message.get('username')} {message.get('side')} "
              f"{quantity} {symbol} @ {price}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Print trades (and orders)")
    parser.add_argument("endpoint")
    parser.add_argument("--orders", action="store_true", help="also show orders")
    parser.add_argument("--symbol", default="*", help="one stock only (default: all)")
    args = parser.parse_args(argv)
    install_sigterm_handler()

    bindings = [f"trades.{args.symbol}"]
    if args.orders:
        bindings.append(f"orders.{args.symbol}")

    # we don't give a queue name, so we get our own copy of the messages
    # and don't take the orders away from the exchange
    try:
        subscriber = Subscriber(args.endpoint, EXCHANGE, bindings, show).start_and_wait()
    except (MiddlewareError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"Monitoring {', '.join(bindings)} (Ctrl+C to stop)")
    try:
        wait_forever(subscriber)
    except MiddlewareError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
