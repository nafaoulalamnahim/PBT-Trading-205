# PBT205 Group 3: middleware prototype suite and live trading system

Three middleware-based prototypes — **chat**, **trading** and **contact tracing** —
built on a shared RabbitMQ messaging layer, with a Flask web console, SQLite
records and an automated test suite.

**Group 3:** Khadyatillo Abdurasulov · Mehedi Hasan · Ammar Ali Khan · Nafaoul Alam Nahim

## Requirements
- Docker (to run RabbitMQ)
- Python 3.9+

## Setup
```
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Start the middleware (RabbitMQ)
```
docker run -d --name rabbitmq -p 5672:5672 -p 15672:15672 rabbitmq:3-management
```
Management UI: http://localhost:15672 (guest / guest).

## Run the command-line applications
```
# Task 1 - Chat
python3 task1_chat/chat.py alice localhost:5672

# Task 2 - Trading
python3 task2_trading/exchange.py localhost:5672
python3 task2_trading/sendOrder.py bob localhost:5672 BUY 100 10.60
python3 task2_trading/trade_monitor.py localhost:5672 --orders
python3 task2_trading/price_feed.py localhost:5672      # live prices -> prices.<SYMBOL>

# Task 3 - Contact tracing
python3 task3_contact_tracing/tracker.py localhost:5672
python3 task3_contact_tracing/person.py localhost:5672 alice 1 --size 10
python3 task3_contact_tracing/query.py localhost:5672 alice
```

## Run the integrated web console
```
python3 start.py        # then open http://localhost:8000
```
`start.py` launches the trading exchange, the live price feed, the contact
tracker and the web console together (`--no-feed` skips the feed). It can also start RabbitMQ automatically if Docker is
available and no broker is running.

## Run the tests
```
python3 -m pytest --cov
```
Expected: every test passes. The integration tests need RabbitMQ running and are
skipped without it; the unit tests pass either way.

## Third-party code
The trading chart uses TradingView Lightweight Charts 5.3.0 (Apache License 2.0),
stored in `web/static/js/vendor/`. Its licence needs the TradingView mark on the
chart to stay visible.

## Project layout
```
common/              reusable RabbitMQ messaging module (mq.py)
task1_chat/          chat CLI + shared chat core
task2_trading/       sendOrder, exchange, order book, trade monitor, live price feed
task3_contact_tracing/  person, tracker, query + tracing core
web/                 Flask REST API, web console, SQLite records
tests/               pytest unit + integration tests, headless UI test
```
