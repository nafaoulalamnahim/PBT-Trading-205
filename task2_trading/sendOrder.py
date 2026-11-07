#!/usr/bin/env python3
# sends one order to the exchange and then stops (task 2)
# how to run: python3 task2_trading/sendOrder.py <user> <endpoint> <BUY|SELL> 100 <price>

import argparse
import os
import sys

# lets us import files from the main project folder
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.mq import MiddlewareError, Publisher
from task2_trading.order_book import DEFAULT_SYMBOL, EXCHANGE, ORDER_QUEUE, make_order, orders_key


def main(argv=None):
    parser = argparse.ArgumentParser(description="Send one order")
    parser.add_argument("username")
    parser.add_argument("endpoint", help="RabbitMQ address, e.g. localhost:5672")
    parser.add_argument("side", help="BUY or SELL")
    parser.add_argument("quantity", help="always 100")
    parser.add_argument("price", help="e.g. 10.50")
    parser.add_argument("--symbol", default=DEFAULT_SYMBOL, help=f"default {DEFAULT_SYMBOL}")
    args = parser.parse_args(argv)

    try:
        order = make_order(args.username, args.side, args.quantity, args.price, args.symbol)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    # persistent=True saves the order, so it still waits there if the exchange is not running
    try:
        with Publisher(args.endpoint, EXCHANGE) as publisher:
            publisher.declare_queue(ORDER_QUEUE, ["orders.*"])
            publisher.publish(orders_key(order.symbol), order.to_message(), persistent=True)
    except (MiddlewareError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"Order {order.order_id} sent: {order.username} {order.side} "
          f"{order.quantity} {order.symbol} @ {order.price:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
