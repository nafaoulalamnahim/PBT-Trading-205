#!/usr/bin/env python3
# the live price feed for task 2
# it reads real prices from Binance and publishes them to RabbitMQ as prices.<SYMBOL>
# how to run: python3 task2_trading/price_feed.py <endpoint> [--symbols BTCUSDT ETHUSDT]

import argparse
import json
import math
import os
import sys
import time

# lets us import files from the main project folder
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.mq import MiddlewareError, Publisher, install_sigterm_handler
from task2_trading.order_book import EXCHANGE, prices_key, validate_symbol

DEFAULT_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
STREAM_URL = "wss://data-stream.binance.vision/stream"
SOURCE = "binance"
MIN_GAP = 1.0      # at most one price per symbol per second
RECV_TIMEOUT = 20  # no message for this long means the connection is dead
RETRY_MAX = 30


def now():
    return time.strftime("%H:%M:%S")


def stream_url(symbols, base=STREAM_URL):
    names = "/".join(f"{symbol.lower()}@miniTicker" for symbol in symbols)
    return f"{base}?streams={names}"


# turns one Binance message into our price message, or None if it is not a price
def tick_from_message(raw, timestamp=None):
    if isinstance(raw, (str, bytes)):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, dict):
        return None

    data = raw.get("data", raw)   # combined streams wrap the ticker in "data"
    if not isinstance(data, dict):
        return None

    try:
        symbol = validate_symbol(data.get("s"))
        price = float(data.get("c"))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(price) or price <= 0:
        return None

    return {
        "symbol": symbol,
        "price": round(price, 2),
        "source": SOURCE,
        "timestamp": timestamp or time.time(),
    }


class Throttle:
    def __init__(self, gap=MIN_GAP):
        self.gap = gap
        self.last = {}

    def allow(self, symbol, timestamp):
        if timestamp - self.last.get(symbol, 0) < self.gap:
            return False
        self.last[symbol] = timestamp
        return True


# reads prices from the socket and publishes them until the socket fails
def pump(socket, publisher, throttle, show=print):
    while True:
        tick = tick_from_message(socket.recv())
        if tick is None or not throttle.allow(tick["symbol"], tick["timestamp"]):
            continue
        publisher.publish(prices_key(tick["symbol"]), tick)
        show(f"[{now()}] PRICE  {tick['symbol']} {tick['price']:.2f}")


def ssl_options():
    try:
        import certifi
    except ImportError:
        return {}
    return {"ca_certs": certifi.where()}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Live price feed")
    parser.add_argument("endpoint", help="RabbitMQ address, e.g. localhost:5672")
    parser.add_argument("--symbols", nargs="+", default=DEFAULT_SYMBOLS)
    parser.add_argument("--url", default=STREAM_URL, help="Binance stream address")
    args = parser.parse_args(argv)
    install_sigterm_handler()

    try:
        import websocket
    except ImportError:
        print("error: missing package websocket-client (pip install -r requirements.txt)",
              file=sys.stderr)
        return 1

    try:
        symbols = [validate_symbol(symbol) for symbol in args.symbols]
        publisher = Publisher(args.endpoint, EXCHANGE)
    except (MiddlewareError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    url = stream_url(symbols, args.url)
    throttle = Throttle()
    wait = 1
    print(f"Price feed starting for {', '.join(symbols)} (Ctrl+C to stop)...")

    try:
        while True:
            try:
                socket = websocket.create_connection(
                    url, timeout=RECV_TIMEOUT, sslopt=ssl_options()
                )
            except (websocket.WebSocketException, OSError) as error:
                print(f"[{now()}] OFFLINE {error} - trying again in {wait}s")
                time.sleep(wait)
                wait = min(wait * 2, RETRY_MAX)
                continue

            print(f"[{now()}] CONNECTED to {SOURCE}")
            wait = 1
            try:
                pump(socket, publisher, throttle)
            except (websocket.WebSocketException, OSError) as error:
                print(f"[{now()}] LOST   {error} - reconnecting")
            finally:
                socket.close()
    except KeyboardInterrupt:
        pass
    except MiddlewareError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    finally:
        publisher.close()
    print("Price feed stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
