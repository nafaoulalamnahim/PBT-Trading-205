#!/usr/bin/env python3
# one person walking around the board (task 3)
# how to run: python3 task3_contact_tracing/person.py <endpoint> <name> <speed>
# speed is how many seconds between moves, or slow, normal or fast

import argparse
import os
import random
import sys
import time

# lets us import files from the main project folder
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.mq import MiddlewareError, Publisher, install_sigterm_handler
from task3_contact_tracing.tracing_core import (
    DEFAULT_SIZE,
    EXCHANGE,
    POSITION_KEY,
    PersonWalker,
    parse_speed,
    validate_size,
)


# turns "3,4" into the numbers 3 and 4
def parse_start(text):
    try:
        x, y = (int(part) for part in text.split(","))
    except ValueError:
        raise ValueError("--start must look like X,Y e.g. 3,4") from None
    return x, y


def main(argv=None):
    parser = argparse.ArgumentParser(description="One person walking on the board")
    parser.add_argument("endpoint", help="RabbitMQ address, e.g. localhost:5672")
    parser.add_argument("person", help="a unique name, e.g. alice")
    parser.add_argument("speed", help="seconds per move, or slow / normal / fast")
    parser.add_argument("--size", help=f"board size (default {DEFAULT_SIZE}, max 1000)")
    parser.add_argument("--width", help="board width (instead of --size)")
    parser.add_argument("--height", help="board height (instead of --size)")
    parser.add_argument("--start", help="start square X,Y (for demos)")
    parser.add_argument("--seed", type=int, help="same random walk every time (for tests)")
    parser.add_argument("--moves", type=int, help="stop after this many moves (for tests)")
    args = parser.parse_args(argv)
    install_sigterm_handler()

    try:
        size = validate_size(args.size or DEFAULT_SIZE)
        width = validate_size(args.width or size, "board width")
        height = validate_size(args.height or size, "board height")
        seconds = parse_speed(args.speed)
        start = None
        if args.start:
            start = parse_start(args.start)
        walker = PersonWalker(args.person, width, height, start, random.Random(args.seed))
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    try:
        publisher = Publisher(args.endpoint, EXCHANGE)
    except (MiddlewareError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"{walker.person} on a {width}x{height} board, moving every {seconds}s. Ctrl+C to stop.")

    moves = 0
    try:
        publisher.publish(POSITION_KEY, walker.start_message())
        print(f"  start at ({walker.x},{walker.y})")

        # keeps walking until ctrl+c is pressed
        while args.moves is None or moves < args.moves:
            time.sleep(seconds)
            publisher.publish(POSITION_KEY, walker.step())
            moves += 1
            print(f"  move {moves}: ({walker.x},{walker.y})", flush=True)
    except KeyboardInterrupt:
        print()
    except MiddlewareError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    finally:
        # tell the tracker we left so it takes us off the board
        try:
            publisher.publish(POSITION_KEY, walker.leave_message())
        except MiddlewareError:
            pass
        publisher.close()

    print(f"{walker.person} left the board.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
