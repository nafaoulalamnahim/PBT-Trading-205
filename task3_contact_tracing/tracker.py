#!/usr/bin/env python3
# the tracker for task 3
# it watches where everyone moves, saves the contacts and answers the queries
# how to run: python3 task3_contact_tracing/tracker.py <endpoint>

import argparse
import logging
import os
import sys
import time

# lets us import files from the main project folder
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.mq import MiddlewareError, Publisher, Subscriber, install_sigterm_handler, wait_forever
from task3_contact_tracing.tracing_core import (
    EXCHANGE,
    POSITION_KEY,
    QUERY_KEY,
    QUERY_RESPONSE_KEY,
    ContactTracker,
)


# the time now, for example 14:05:09
def now():
    return time.strftime("%H:%M:%S")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Contact tracing tracker")
    parser.add_argument("endpoint", help="RabbitMQ address, e.g. localhost:5672")
    parser.add_argument("--verbose", action="store_true", help="print every move")
    args = parser.parse_args(argv)
    install_sigterm_handler()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    tracker = ContactTracker()

    try:
        publisher = Publisher(args.endpoint, EXCHANGE)
    except (MiddlewareError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    # someone moved, update the board and print any new contacts
    def handle_position(message):
        try:
            contacts = tracker.apply(message)
        except ValueError as error:
            print(f"[{now()}] ignored invalid position {message}: {error}")
            return
        while tracker.warnings:
            print(f"[{now()}] WARNING {tracker.warnings.pop(0)}")
        if args.verbose:
            print(f"[{now()}] {message.get('person')} {message.get('status')} "
                  f"({message.get('x')},{message.get('y')})")
        for person, other, x, y in contacts:
            print(f"[{now()}] CONTACT {person} <-> {other} at ({x},{y})")

    # someone asked who a person met, send back the answer
    def handle_query(message):
        person = str(message.get("person", ""))
        answer = tracker.query(person)
        # send back the same request_id so query.py knows this answer is for them
        answer["request_id"] = message.get("request_id")
        answer["timestamp"] = time.time()
        publisher.publish(QUERY_RESPONSE_KEY, answer)

        if not answer["known"]:
            print(f"[{now()}] QUERY {person!r}: unknown person")
        else:
            names = ", ".join(answer["names"]) or "no contacts"
            print(f"[{now()}] QUERY {person}: {names} (newest first)")

    # check if it is a position or a query message
    def on_message(routing_key, message):
        if routing_key == POSITION_KEY:
            handle_position(message)
        elif routing_key == QUERY_KEY:
            handle_query(message)

    try:
        subscriber = Subscriber(args.endpoint, EXCHANGE, [POSITION_KEY, QUERY_KEY], on_message,
                                name="tracker-sub").start_and_wait()
    except (MiddlewareError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        publisher.close()
        return 1

    print(f"Tracker running on {args.endpoint}. "
          "Listening to 'position' and 'query' (Ctrl+C to stop)...")
    try:
        wait_forever(subscriber)
    except MiddlewareError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    finally:
        publisher.close()
    print("Tracker stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
