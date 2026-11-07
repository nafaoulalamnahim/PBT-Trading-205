# integration tests - runs the REAL programs (chat.py, exchange.py, person.py...)
# and checks they work together through RabbitMQ
# all these tests are skipped if RabbitMQ is not running
# run: python3 -m pytest tests/test_integration.py -v

import subprocess
import sys
import time
import uuid

import pytest

from conftest import BROKER, ROOT, requires_broker

# every test in this file needs RabbitMQ
pytestmark = requires_broker

# the python we are using
PY = sys.executable


# ================= helpers =================

# runs a program and waits for it to finish
def run(*args, timeout=20, stdin=None):
    return subprocess.run(
        [PY, "-u", *args],
        cwd=ROOT,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


# starts a program in the background (doesn't wait)
def spawn(*args, stdin=subprocess.DEVNULL):
    return subprocess.Popen(
        [PY, "-u", *args],
        cwd=ROOT,
        stdin=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


# stops a background program and returns what it printed
def stop(proc):
    proc.terminate()
    try:
        out, _ = proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()   # force stop if it doesn't stop by itself
        out, _ = proc.communicate()
    return out


# makes a random name so tests don't clash
def unique(prefix):
    return f"{prefix}{uuid.uuid4().hex[:6]}"


# runs sendOrder.py, e.g. send_order("alice", "SELL", "10.50", sym)
def send_order(user, side, price, symbol):
    return run("task2_trading/sendOrder.py", user, BROKER, side, "100", price, "--symbol", symbol)


# ================= task 1 - chat =================

# bob and alice in the same room, eve in another room
# bob gets alice's message, eve doesn't
def test_chat_same_room_and_other_room():
    room = unique("it")
    other = unique("it")

    bob = spawn("task1_chat/chat.py", "bob", BROKER, "--room", room, stdin=subprocess.PIPE)
    eve = spawn("task1_chat/chat.py", "eve", BROKER, "--room", other, stdin=subprocess.PIPE)
    time.sleep(2)

    # alice sends a message then quits
    res = run("task1_chat/chat.py", "alice", BROKER, "--room", room, stdin="hello bob\n/quit\n")
    assert res.returncode == 0
    time.sleep(1)

    bob_out = stop(bob)
    eve_out = stop(eve)

    assert "alice: hello bob" in bob_out
    assert "alice joined" in bob_out
    assert "hello bob" not in eve_out


# wrong broker address gives a clear error
def test_chat_cant_connect():
    res = run("task1_chat/chat.py", "alice", "localhost:1")

    assert res.returncode == 1
    assert "cannot connect" in res.stderr


# ================= task 2 - trading =================

# starts the exchange before the test and stops it after
@pytest.fixture
def exchange():
    proc = spawn("task2_trading/exchange.py", BROKER)
    time.sleep(2.5)

    if proc.poll() is not None:
        pytest.skip("another exchange is already running: " + proc.stdout.read())

    yield proc
    stop(proc)


# 2 sellers and 1 buyer - buyer matches the cheapest seller (carol)
def test_trading_match(exchange):
    sym = unique("T").upper()[:10]
    monitor = spawn("task2_trading/trade_monitor.py", BROKER, "--symbol", sym)
    time.sleep(2)

    assert send_order("alice", "SELL", "10.50", sym).returncode == 0
    assert send_order("carol", "SELL", "10.40", sym).returncode == 0
    assert send_order("bob", "BUY", "11.00", sym).returncode == 0
    time.sleep(2)

    mon = stop(monitor)
    ex = stop(exchange)

    # carol had the best price so she is matched at her price
    assert f"TRADE 100 {sym} @ 10.4" in mon
    assert "bob <- carol" in mon
    assert "TRADE" in ex
    assert "no match - added to book" in ex


# you can't run 2 exchanges at the same time
def test_only_one_exchange(exchange):
    res = run("task2_trading/exchange.py", BROKER, timeout=15)

    assert res.returncode == 1
    assert "only one allowed" in res.stderr


# HOLD is not BUY or SELL so sendOrder gives an error
def test_send_order_checks_input():
    res = run("task2_trading/sendOrder.py", "a", BROKER, "HOLD", "100", "1")

    assert res.returncode == 2
    assert "BUY or SELL" in res.stderr


# orders sent while the exchange is off wait in the queue
# and get matched when the exchange starts again
def test_orders_wait_while_exchange_is_off():
    # start the exchange once so the queue exists, then stop it
    probe = spawn("task2_trading/exchange.py", BROKER)
    time.sleep(2.5)
    if probe.poll() is not None:
        pytest.skip("another exchange is already running")
    stop(probe)
    time.sleep(1)

    # send orders with no exchange running
    sym = unique("R").upper()[:10]

    res = send_order("seller", "SELL", "20.00", sym)
    assert res.returncode == 0, res.stderr

    res = send_order("buyer", "BUY", "20.50", sym)
    assert res.returncode == 0, res.stderr

    # start the exchange again
    monitor = spawn("task2_trading/trade_monitor.py", BROKER, "--symbol", sym)
    time.sleep(2)
    restarted = spawn("task2_trading/exchange.py", BROKER)
    time.sleep(4)

    mon = stop(monitor)
    stop(restarted)

    assert f"TRADE 100 {sym} @ 20.0" in mon
    assert "buyer <- seller" in mon


# ================= task 3 - contact tracing =================

# a and b start on the same square (contact), c is far away
def test_contact_tracing_query():
    a = unique("a")
    b = unique("b")
    c = unique("c")

    tracker = spawn("task3_contact_tracing/tracker.py", BROKER)
    time.sleep(2)

    # speed 30 seconds so nobody moves during the test
    # (a contact needs both people on the square at the same time)
    people = [
        spawn("task3_contact_tracing/person.py", BROKER, a, "30", "--start", "2,2"),
        spawn("task3_contact_tracing/person.py", BROKER, b, "30", "--start", "2,2"),
        spawn("task3_contact_tracing/person.py", BROKER, c, "30", "--start", "7,7"),
    ]
    time.sleep(2.5)

    res_a = run("task3_contact_tracing/query.py", BROKER, a)
    res_c = run("task3_contact_tracing/query.py", BROKER, c)
    res_ghost = run("task3_contact_tracing/query.py", BROKER, unique("ghost"))

    for p in people:
        stop(p)
    tr = stop(tracker)

    # a met b
    assert res_a.returncode == 0
    assert b in res_a.stdout

    # c met nobody
    assert "not come into contact" in res_c.stdout

    # ghost was never there
    assert "unknown" in res_ghost.stdout

    # the tracker printed the contact
    assert "CONTACT" in tr
    assert a in tr
    assert b in tr
    assert "at (2,2)" in tr


# no tracker running = query gives up after the timeout
def test_query_times_out_without_tracker():
    res = run("task3_contact_tracing/query.py", BROKER, unique("q"), "--timeout", "1.5")

    if res.returncode == 0:
        pytest.skip("a tracker is already running on this broker")

    assert res.returncode == 3
    assert "No response" in res.stderr
