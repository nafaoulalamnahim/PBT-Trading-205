#!/usr/bin/env python3
# chat in the terminal (task 1)
# how to run: python3 task1_chat/chat.py <username> <endpoint> [--room ROOM]
# type a message and press enter, type /quit or press ctrl+c to leave

import argparse
import logging
import os
import sys

# lets us import files from the main project folder
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.mq import MiddlewareError, Publisher, Subscriber, install_sigterm_handler
from task1_chat.chat_core import (
    DEFAULT_ROOM,
    EXCHANGE,
    format_message,
    make_message,
    new_client_id,
    parse_message,
    room_key,
    validate_name,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Command line chat over RabbitMQ")
    parser.add_argument("username")
    parser.add_argument("endpoint", help="RabbitMQ address, e.g. localhost:5672")
    parser.add_argument("--room", default=DEFAULT_ROOM, help=f"default {DEFAULT_ROOM}")
    args = parser.parse_args(argv)

    install_sigterm_handler()   # so we still say bye if the terminal is closed
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    try:
        username = validate_name(args.username, "username")
        routing_key = room_key(args.room)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    client_id = new_client_id()

    # this runs every time a new message comes into the room
    def on_message(_routing_key, payload):
        try:
            message = parse_message(payload)
        except ValueError:
            return
        if message["client_id"] == client_id:
            return   # we sent this one, so we don't print it again
        # print the message on a new line and show "> " again
        print(f"\r{format_message(message)}\n> ", end="", flush=True)

    # start listening before sending, so we don't miss any messages
    try:
        subscriber = Subscriber(args.endpoint, EXCHANGE, [routing_key], on_message,
                                name="chat-sub").start_and_wait()
        publisher = Publisher(args.endpoint, EXCHANGE)
    except (MiddlewareError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"Connected as '{username}' to #{args.room}. "
        "Type a message and press Enter. /quit to exit.")
    publisher.publish(routing_key, make_message(args.room, username, client_id, msg_type="join"))

    try:
        # keep going until the connection to RabbitMQ is lost
        while subscriber.is_alive():
            try:
                line = input("> ")
            except EOFError:   # user pressed ctrl+d
                break
            if line.strip() == "/quit":
                break
            if not line.strip():
                continue
            try:
                message = make_message(args.room, username, client_id, line)
                publisher.publish(routing_key, message)
            except ValueError as error:   # for example the message is too long
                print(f"(not sent: {error})")
    except KeyboardInterrupt:
        print()
    finally:
        # when we leave, tell the room and close everything
        try:
            goodbye = make_message(args.room, username, client_id, msg_type="leave")
            publisher.publish(routing_key, goodbye)
        except MiddlewareError:
            pass
        publisher.close()
        subscriber.stop()
        subscriber.join(timeout=3)

    if subscriber.error:
        print(f"error: lost connection to broker ({subscriber.error})", file=sys.stderr)
        return 1
    print("Bye!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
