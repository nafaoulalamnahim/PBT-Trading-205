#!/usr/bin/env python3
# asks the tracker who a person has met (task 3)
# how to run: python3 task3_contact_tracing/query.py <endpoint> <name>

import argparse
import os
import sys
import threading
import time

# lets us import files from the main project folder
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.mq import MiddlewareError, Publisher, Subscriber
from task3_contact_tracing.tracing_core import EXCHANGE, QUERY_KEY, QUERY_RESPONSE_KEY, make_query


# makes the tracker's answer easy to read
def format_answer(answer):
    person = answer.get("person")
    if not answer.get("known"):
        return f"'{person}' is unknown to the tracker (never seen on the board)."
    if not answer.get("contacts"):
        return f"{person} has not come into contact with anyone."

    lines = [
        f"{person} came into contact with: {', '.join(answer['names'])}  (most recent first)",
        "",
        "All contacts, newest first:",
    ]
    for contact in answer["contacts"]:
        clock_time = time.strftime("%H:%M:%S", time.localtime(contact["timestamp"]))
        lines.append(f"  {clock_time}  {contact['name']:<12} at ({contact['x']},{contact['y']})")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Ask the tracker who someone met")
    parser.add_argument("endpoint", help="RabbitMQ address, e.g. localhost:5672")
    parser.add_argument("person")
    parser.add_argument("--timeout", type=float, default=5.0, help="seconds to wait (default 5)")
    args = parser.parse_args(argv)

    try:
        query = make_query(args.person)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    # we wait on this until the answer comes back
    answer_arrived = threading.Event()
    result = {}

    def on_response(_routing_key, message):
        # only keep the answer that matches our request_id
        is_ours = message.get("request_id") == query["request_id"]
        if is_ours and not answer_arrived.is_set():
            result.update(message)
            answer_arrived.set()

    # start listening before we ask, so we don't miss the answer
    try:
        subscriber = Subscriber(args.endpoint, EXCHANGE, [QUERY_RESPONSE_KEY], on_response,
                                name="query-sub").start_and_wait()
        with Publisher(args.endpoint, EXCHANGE) as publisher:
            publisher.publish(QUERY_KEY, query)
    except (MiddlewareError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    answered = answer_arrived.wait(args.timeout)
    subscriber.stop()
    subscriber.join(timeout=3)

    if not answered:
        print(f"No response from the tracker within {args.timeout}s. Is tracker.py running?",
              file=sys.stderr)
        return 3
    print(format_answer(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
