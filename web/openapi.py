# openapi.py - every api endpoint in OpenAPI 3 format, shown at /api/docs

from __future__ import annotations


def _object(props: dict, required: list[str] | None = None, example: dict | None = None):
    schema: dict = {"type": "object", "properties": props}
    if required:
        schema["required"] = required
    if example:
        schema["example"] = example
    return schema


STRING = {"type": "string"}
NUMBER = {"type": "number"}
INTEGER = {"type": "integer"}
BOOLEAN = {"type": "boolean"}


def _json(schema_or_ref) -> dict:
    return {"application/json": {"schema": schema_or_ref}}


def _ref(name: str) -> dict:
    return {"$ref": f"#/components/schemas/{name}"}


def _response(desc: str, schema=None) -> dict:
    r: dict = {"description": desc}
    if schema is not None:
        r["content"] = _json(schema)
    return r


ERROR_RESPONSE = _response("Error", _ref("Error"))


def _operation(tag, summary, responses, *, params=None, body=None, description=None):
    op: dict = {"tags": [tag], "summary": summary, "responses": responses}
    if description:
        op["description"] = description
    if params:
        op["parameters"] = params
    if body is not None:
        op["requestBody"] = {"required": True, "content": _json(body)}
    return op


def _path(name: str, desc: str) -> dict:
    return {
        "name": name,
        "in": "path",
        "required": True,
        "description": desc,
        "schema": STRING,
    }


def _query(name: str, desc: str, schema=None) -> dict:
    return {
        "name": name,
        "in": "query",
        "required": False,
        "description": desc,
        "schema": schema or INTEGER,
    }


ROOM = _path("room", "Room name (letters, digits, _ or -)")
SYMBOL = _path("symbol", "Stock symbol, e.g. XYZ")
PERSON = _path("name", "Person identifier")
AFTER = _query("after", "Only return items with an id greater than this")


def build_spec() -> dict:
    schemas = {
        "Error": _object(
            {"error": _object({"code": STRING, "message": STRING})},
            ["error"],
            {
                "error": {
                    "code": "invalid_order",
                    "message": "price must be a positive, finite number",
                }
            },
        ),
        "ChatMessage": _object(
            {
                "id": INTEGER,
                "type": {"type": "string", "enum": ["message", "join", "leave"]},
                "room": STRING,
                "username": STRING,
                "client_id": STRING,
                "text": STRING,
                "timestamp": NUMBER,
            }
        ),
        "NewChatMessage": _object(
            {"username": STRING, "client_id": STRING, "text": STRING},
            ["username", "text"],
            {"username": "alice", "client_id": "tab-1", "text": "Hello everyone"},
        ),
        "Presence": _object(
            {
                "username": STRING,
                "client_id": STRING,
                "status": {"type": "string", "enum": ["join", "leave"]},
            },
            ["username", "status"],
            {"username": "alice", "client_id": "tab-1", "status": "join"},
        ),
        "Typing": _object({"username": STRING, "client_id": STRING}, ["username"]),
        "NewOrder": _object(
            {
                "username": STRING,
                "side": {"type": "string", "enum": ["BUY", "SELL"]},
                "price": NUMBER,
                "quantity": {"type": "integer", "minimum": 1, "default": 100},
                "symbol": STRING,
            },
            ["username", "side", "price"],
            {
                "username": "alice",
                "side": "BUY",
                "price": 10.5,
                "quantity": 100,
                "symbol": "XYZ",
            },
        ),
        "Order": _object(
            {
                "order_id": STRING,
                "username": STRING,
                "side": STRING,
                "quantity": INTEGER,
                "price": NUMBER,
                "symbol": STRING,
                "timestamp": NUMBER,
            }
        ),
        "Trade": _object(
            {
                "trade_id": STRING,
                "symbol": STRING,
                "price": NUMBER,
                "quantity": INTEGER,
                "buyer": STRING,
                "seller": STRING,
                "buy_order_id": STRING,
                "sell_order_id": STRING,
                "aggressor": STRING,
                "timestamp": NUMBER,
            }
        ),
        "SymbolStats": _object(
            {
                "symbol": STRING,
                "last": NUMBER,
                "open": NUMBER,
                "high": NUMBER,
                "low": NUMBER,
                "change": NUMBER,
                "change_pct": NUMBER,
                "volume": INTEGER,
                "trades": INTEGER,
                "vwap": NUMBER,
                "best_bid": NUMBER,
                "best_ask": NUMBER,
                "orders_received": INTEGER,
                "spark": {"type": "array", "items": NUMBER},
                "reference": NUMBER,
                "feed_live": BOOLEAN,
                "gap_pct": NUMBER,
                "buys": INTEGER,
                "sells": INTEGER,
                "buy_volume": NUMBER,
                "sell_volume": NUMBER,
                "buyers": INTEGER,
                "sellers": INTEGER,
            }
        ),
        "Account": _object(
            {
                "enabled": BOOLEAN,
                "trader": STRING,
                "starting_cash": NUMBER,
                "cash": NUMBER,
                "reserved": NUMBER,
                "available": NUMBER,
                "holdings_value": NUMBER,
                "equity": NUMBER,
                "pnl": NUMBER,
                "positions": {
                    "type": "array",
                    "items": _object(
                        {
                            "symbol": STRING,
                            "quantity": INTEGER,
                            "reserved": INTEGER,
                            "sellable": INTEGER,
                            "last": NUMBER,
                            "value": NUMBER,
                        }
                    ),
                },
                "open_orders": {"type": "array", "items": _ref("Order")},
            }
        ),
        "Competition": _object(
            {
                "enabled": BOOLEAN,
                "me": STRING,
                "state": {"type": "string", "enum": ["idle", "running", "ended"]},
                "lengths": {"type": "array", "items": INTEGER},
                "default_length": INTEGER,
                "starting_cash": NUMBER,
                "round": _object(
                    {
                        "id": INTEGER,
                        "started_by": STRING,
                        "started_at": NUMBER,
                        "ends_at": NUMBER,
                        "seconds": INTEGER,
                        "remaining": NUMBER,
                    }
                ),
                "leaderboard": {
                    "type": "array",
                    "items": _object(
                        {
                            "rank": INTEGER,
                            "trader": STRING,
                            "equity": NUMBER,
                            "pnl": NUMBER,
                            "trades": INTEGER,
                        }
                    ),
                },
                "hold": _object({"symbol": STRING, "start": NUMBER, "now": NUMBER, "pnl": NUMBER}),
            }
        ),
        "Feed": _object(
            {
                "live": BOOLEAN,
                "stale_after_seconds": NUMBER,
                "symbols": {
                    "type": "array",
                    "items": _object(
                        {
                            "symbol": STRING,
                            "price": NUMBER,
                            "source": STRING,
                            "age_seconds": NUMBER,
                            "live": BOOLEAN,
                        }
                    ),
                },
            }
        ),
        "Level": _object({"price": NUMBER, "quantity": INTEGER}),
        "Book": _object(
            {
                "symbol": STRING,
                "bids": {"type": "array", "items": _ref("Level")},
                "asks": {"type": "array", "items": _ref("Level")},
                "timestamp": NUMBER,
            }
        ),
        "Candle": _object(
            {
                "start": INTEGER,
                "open": NUMBER,
                "high": NUMBER,
                "low": NUMBER,
                "close": NUMBER,
                "volume": INTEGER,
            }
        ),
        "Portfolio": _object(
            {
                "trader": STRING,
                "realised": NUMBER,
                "unrealised": NUMBER,
                "total_pnl": NUMBER,
                "positions": {
                    "type": "array",
                    "items": _object(
                        {
                            "symbol": STRING,
                            "position": INTEGER,
                            "avg_cost": NUMBER,
                            "last": NUMBER,
                            "realised": NUMBER,
                            "unrealised": NUMBER,
                        }
                    ),
                },
            }
        ),
        "Simulation": _object(
            {
                "running": BOOLEAN,
                "symbols": {"type": "array", "items": STRING},
                "interval_seconds": NUMBER,
                "orders_sent": INTEGER,
                "traders": {"type": "array", "items": STRING},
                "price_source": {"type": "object", "additionalProperties": STRING},
            }
        ),
        "SimulationUpdate": _object(
            {
                "running": BOOLEAN,
                "symbols": {"type": "array", "items": STRING},
                "interval_seconds": NUMBER,
            },
            ["running"],
            {"running": True, "symbols": ["XYZ"], "interval_seconds": 0.8},
        ),
        "Board": _object(
            {
                "width": INTEGER,
                "height": INTEGER,
                "people": {
                    "type": "array",
                    "items": _object(
                        {
                            "person": STRING,
                            "x": INTEGER,
                            "y": INTEGER,
                            "contacts": INTEGER,
                            "simulated": BOOLEAN,
                            "trail": {
                                "type": "array",
                                "items": {"type": "array", "items": INTEGER},
                            },
                        }
                    ),
                },
                "shared_cells": {
                    "type": "array",
                    "items": _object(
                        {"x": INTEGER, "y": INTEGER, "people": {"type": "array", "items": STRING}}
                    ),
                },
            }
        ),
        "NewPerson": _object(
            {"person": STRING, "board_size": INTEGER, "speed": STRING},
            ["person"],
            {"person": "ann", "board_size": 10, "speed": "fast"},
        ),
        "Contacts": _object(
            {
                "person": STRING,
                "names": {"type": "array", "items": STRING},
                "contacts": {
                    "type": "array",
                    "items": _object(
                        {"name": STRING, "x": INTEGER, "y": INTEGER, "timestamp": NUMBER}
                    ),
                },
                "answered_by": STRING,
            }
        ),
        "ContactEvent": _object(
            {
                "id": INTEGER,
                "people": {"type": "array", "items": STRING},
                "x": INTEGER,
                "y": INTEGER,
                "timestamp": NUMBER,
            }
        ),
        "RecordPage": _object(
            {
                "kind": STRING,
                "total": INTEGER,
                "limit": INTEGER,
                "offset": INTEGER,
                "items": {"type": "array", "items": {"type": "object"}},
            },
            example={
                "kind": "trades",
                "total": 1,
                "limit": 50,
                "offset": 0,
                "items": [
                    {
                        "id": 1,
                        "trade_id": "T-1",
                        "symbol": "XYZ",
                        "price": 10.4,
                        "quantity": 100,
                        "buyer": "bob",
                        "seller": "carol",
                        "timestamp": 1760400000.0,
                    }
                ],
            },
        ),
    }

    kind = _path("kind", "messages, orders, trades or contacts")
    record_filters = [
        _query("q", "Text search (names, rooms, symbols, ids, message text)", STRING),
        _query("room", "Exact room (messages)", STRING),
        _query("symbol", "Exact symbol (orders, trades)", STRING),
        _query("username", "Exact user (messages, orders)", STRING),
        _query("side", "BUY or SELL (orders)", STRING),
        _query("since", "Only records at or after this Unix time", NUMBER),
    ]

    paths = {
        "/health": {
            "get": _operation(
                "System",
                "Is the gateway connected to RabbitMQ?",
                {"200": _response("Healthy"), "503": _response("Not connected to the broker")},
            )
        },
        "/stats": {
            "get": _operation(
                "System",
                "Message counts and rates per exchange",
                {"200": _response("Statistics")},
            )
        },
        "/messages": {
            "get": _operation(
                "System",
                "Recent messages seen on the middleware",
                {"200": _response("Messages"), "400": ERROR_RESPONSE},
                params=[
                    AFTER,
                    _query("exchange", "chat, trading or tracing", STRING),
                    _query("limit", "Maximum items (1-300)"),
                ],
                description="The message inspector: every message the gateway received, "
                "with its exchange, routing key, a readable summary and the raw "
                "JSON payload.",
            )
        },
        "/chat/rooms": {
            "get": _operation("Chat", "List rooms", {"200": _response("Rooms")}),
            "post": _operation(
                "Chat",
                "Create a room (private: true makes a group only its members can use)",
                {"201": _response("Created"), "400": ERROR_RESPONSE, "409": ERROR_RESPONSE},
                body=_object(
                    {"name": STRING, "private": BOOLEAN},
                    ["name"],
                    {"name": "team5", "private": True},
                ),
            ),
        },
        "/chat/rooms/{room}/messages": {
            "get": _operation(
                "Chat",
                "Messages in a room",
                {
                    "200": _response(
                        "Messages",
                        _object(
                            {
                                "room": STRING,
                                "messages": {
                                    "type": "array",
                                    "items": _ref("ChatMessage"),
                                },
                            }
                        ),
                    ),
                    "400": ERROR_RESPONSE,
                },
                params=[ROOM, AFTER],
            ),
            "post": _operation(
                "Chat",
                "Send a message",
                {
                    "201": _response("Published to room.<room>"),
                    "400": ERROR_RESPONSE,
                    "503": ERROR_RESPONSE,
                },
                params=[ROOM],
                body=_ref("NewChatMessage"),
            ),
        },
        "/chat/rooms/{room}/presence": {
            "post": _operation(
                "Chat",
                "Join or leave a room",
                {"202": _response("Published"), "400": ERROR_RESPONSE},
                params=[ROOM],
                body=_ref("Presence"),
            )
        },
        "/chat/rooms/{room}/typing": {
            "post": _operation(
                "Chat",
                "Signal that a user is typing",
                {"202": _response("Published to typing.<room>")},
                params=[ROOM],
                body=_ref("Typing"),
            )
        },
        "/chat/rooms/{room}/members": {
            "get": _operation(
                "Chat",
                "Members (with online status), who is online and who is typing",
                {"200": _response("Members"), "403": ERROR_RESPONSE},
                params=[ROOM],
            ),
            "post": _operation(
                "Chat",
                "Add an existing account to a private group room",
                {
                    "201": _response("Added"),
                    "400": ERROR_RESPONSE,
                    "403": ERROR_RESPONSE,
                    "404": ERROR_RESPONSE,
                    "409": ERROR_RESPONSE,
                },
                params=[ROOM],
                body=_object({"username": STRING}, ["username"], {"username": "sara"}),
                description="Only members of the group can add people. Open rooms (#general…) "
                "are for everyone and take no members.",
            ),
        },
        "/users": {
            "get": _operation(
                "Accounts", "Usernames of everyone with an account", {"200": _response("Usernames")}
            ),
        },
        "/users/{username}": {
            "get": _operation(
                "Accounts",
                "Profile of an account (plus Team page details when linked)",
                {"200": _response("Profile"), "404": ERROR_RESPONSE},
                params=[_path("username", "Account username")],
            )
        },
        "/chat/rooms/{room}/members/{username}": {
            "delete": _operation(
                "Chat",
                "Remove a member from a private group room",
                {"204": _response("Removed"), "403": ERROR_RESPONSE, "404": ERROR_RESPONSE},
                params=[ROOM, _path("username", "Member's username")],
            )
        },
        "/chat/simulated": {
            "get": _operation(
                "Chat", "Demo chat users added from the console", {"200": _response("Users")}
            ),
            "post": _operation(
                "Chat",
                "Add a demo user who joins a room and chats by themselves",
                {
                    "201": _response("Created"),
                    "400": ERROR_RESPONSE,
                    "409": ERROR_RESPONSE,
                    "503": ERROR_RESPONSE,
                },
                body=_object(
                    {"username": STRING, "room": STRING},
                    ["username"],
                    {"username": "bob", "room": "general"},
                ),
                description="The demo user publishes join, messages and leave to room.<room> "
                "on RabbitMQ exactly like chat.py, so terminal users see them too.",
            ),
        },
        "/chat/simulated/{name}": {
            "delete": _operation(
                "Chat",
                "Remove a demo chat user (publishes 'leave')",
                {"204": _response("Removed"), "404": ERROR_RESPONSE},
                params=[_path("name", "Demo user name")],
            )
        },
        "/trading/symbols": {
            "get": _operation(
                "Trading",
                "All symbols with statistics",
                {
                    "200": _response(
                        "Symbols",
                        _object({"symbols": {"type": "array", "items": _ref("SymbolStats")}}),
                    )
                },
            )
        },
        "/trading/symbols/{symbol}": {
            "get": _operation(
                "Trading",
                "Statistics for one symbol",
                {"200": _response("Statistics", _ref("SymbolStats")), "404": ERROR_RESPONSE},
                params=[SYMBOL],
            )
        },
        "/trading/symbols/{symbol}/trades": {
            "get": _operation(
                "Trading",
                "Recent trades, newest first",
                {"200": _response("Trades"), "404": ERROR_RESPONSE},
                params=[SYMBOL, _query("limit", "Maximum items (1-500)")],
            )
        },
        "/trading/symbols/{symbol}/book": {
            "get": _operation(
                "Trading",
                "Order book (top 5 levels each side)",
                {"200": _response("Book", _ref("Book")), "404": ERROR_RESPONSE},
                params=[SYMBOL],
            )
        },
        "/trading/symbols/{symbol}/candles": {
            "get": _operation(
                "Trading",
                "OHLCV candles built from trades",
                {"200": _response("Candles"), "404": ERROR_RESPONSE},
                params=[
                    SYMBOL,
                    _query("interval", "Seconds per candle (default 10)"),
                    _query("limit", "Maximum candles (1-500)"),
                ],
            )
        },
        "/trading/feed": {
            "get": _operation(
                "Trading",
                "Live price feed status",
                {"200": _response("Feed", _ref("Feed"))},
                description="Real market prices arrive on prices.<symbol>. A price older "
                "than stale_after_seconds is ignored and the simulator falls back to a "
                "random walk.",
            )
        },
        "/trading/orders": {
            "post": _operation(
                "Trading",
                "Place a limit order",
                {
                    "202": _response(
                        "Accepted - published to orders.<symbol>; the exchange "
                        "matches it asynchronously",
                        _object({"order": _ref("Order"), "status": STRING}),
                    ),
                    "400": ERROR_RESPONSE,
                    "503": ERROR_RESPONSE,
                },
                body=_ref("NewOrder"),
                description="Returns 202 Accepted, not 201: the order is handed to the "
                "exchange process through RabbitMQ and matched there. Watch "
                "/trading/symbols/{symbol}/trades for the result.",
            )
        },
        "/trading/orders/{order_id}": {
            "delete": _operation(
                "Trading",
                "Cancel one of your waiting orders",
                {
                    "202": _response(
                        "Accepted - published to cancel.<symbol>; the exchange removes "
                        "the order and answers on cancelled.<symbol>",
                        _object({"order": _ref("Order"), "status": STRING}),
                    ),
                    "404": ERROR_RESPONSE,
                    "503": ERROR_RESPONSE,
                },
                params=[_path("order_id", "Order id returned when the order was placed")],
            )
        },
        "/trading/competition": {
            "get": _operation(
                "Trading",
                "The trading round and its leaderboard",
                {"200": _response("Competition", _ref("Competition"))},
                description="state is idle, running or ended. While a round runs the "
                "leaderboard ranks accounts by value (cash plus shares at the latest price). "
                "After it ends the final leaderboard is kept until the next round starts.",
            ),
            "post": _operation(
                "Trading",
                "Start a trading round",
                {
                    "201": _response("Started - announced on round.started", _ref("Competition")),
                    "400": ERROR_RESPONSE,
                    "409": ERROR_RESPONSE,
                    "503": ERROR_RESPONSE,
                },
                body=_object({"seconds": INTEGER}, example={"seconds": 300}),
                description="Withdraws every waiting order and puts every account back to "
                "the starting cash, so everyone starts level. Only one round runs at a "
                "time: a second start is refused with round_running. The result is "
                "announced on round.ended.",
            ),
        },
        "/trading/competition/history": {
            "get": _operation(
                "Trading",
                "Results of earlier rounds, newest first",
                {"200": _response("Rounds", _object({"rounds": {"type": "array", "items": _ref("Competition")}}))},
                params=[_query("limit", "How many rounds (1-50, default 10)")],
            )
        },
        "/trading/account": {
            "get": _operation(
                "Trading",
                "Your wallet: cash, shares and waiting orders",
                {"200": _response("Account", _ref("Account"))},
                description="Every account starts with 20,000 of made-up money. A buy is "
                "refused with insufficient_funds and a sell with insufficient_shares when "
                "the account can't cover it. Returns enabled=false when accounts are off.",
            )
        },
        "/trading/portfolios": {
            "get": _operation(
                "Trading",
                "Positions and profit/loss per trader",
                {
                    "200": _response(
                        "Portfolios",
                        _object({"traders": {"type": "array", "items": _ref("Portfolio")}}),
                    )
                },
            )
        },
        "/trading/simulation": {
            "get": _operation(
                "Trading",
                "Market simulator status",
                {"200": _response("Status", _ref("Simulation"))},
            ),
            "put": _operation(
                "Trading",
                "Start or stop the market simulator",
                {
                    "200": _response("Status", _ref("Simulation")),
                    "400": ERROR_RESPONSE,
                    "503": ERROR_RESPONSE,
                },
                body=_ref("SimulationUpdate"),
            ),
        },
        "/tracing/board": {
            "get": _operation(
                "Contact tracing",
                "Live board with trails",
                {"200": _response("Board", _ref("Board"))},
            )
        },
        "/tracing/stats": {
            "get": _operation(
                "Contact tracing", "Board statistics", {"200": _response("Statistics")}
            )
        },
        "/tracing/heatmap": {
            "get": _operation("Contact tracing", "Visits per square", {"200": _response("Heatmap")})
        },
        "/tracing/events": {
            "get": _operation(
                "Contact tracing",
                "Contact events, newest first",
                {
                    "200": _response(
                        "Events",
                        _object({"events": {"type": "array", "items": _ref("ContactEvent")}}),
                    )
                },
                params=[AFTER],
            )
        },
        "/tracing/graph": {
            "get": _operation(
                "Contact tracing",
                "Who-met-whom network",
                {"200": _response("Nodes and edges")},
            )
        },
        "/tracing/people": {
            "get": _operation(
                "Contact tracing", "People on the board", {"200": _response("People")}
            ),
            "post": _operation(
                "Contact tracing",
                "Add a simulated person",
                {
                    "201": _response("Created"),
                    "400": ERROR_RESPONSE,
                    "409": ERROR_RESPONSE,
                    "503": ERROR_RESPONSE,
                },
                body=_ref("NewPerson"),
            ),
        },
        "/tracing/people/{name}": {
            "delete": _operation(
                "Contact tracing",
                "Remove a simulated person",
                {"204": _response("Removed"), "404": ERROR_RESPONSE},
                params=[PERSON],
            )
        },
        "/tracing/people/{name}/contacts": {
            "get": _operation(
                "Contact tracing",
                "Ask the tracker who this person met",
                {
                    "200": _response("Contacts, newest first", _ref("Contacts")),
                    "400": ERROR_RESPONSE,
                    "404": ERROR_RESPONSE,
                    "504": ERROR_RESPONSE,
                },
                params=[PERSON],
                description="Publishes to the 'query' topic and waits up to 5 s for the "
                "tracker's reply on 'query-response' (correlated by request_id).",
            )
        },
        "/auth/register": {
            "post": _operation(
                "Accounts",
                "Create an account and sign in",
                {
                    "201": _response("Created; session cookie set"),
                    "400": ERROR_RESPONSE,
                    "409": ERROR_RESPONSE,
                },
                body=_object(
                    {
                        "username": STRING,
                        "password": STRING,
                        "confirm": STRING,
                        "remember": BOOLEAN,
                    },
                    ["username", "password"],
                    {"username": "alice", "password": "correct-horse-42"},
                ),
                description="Passwords: 8-128 characters, not the same as the username. "
                "Stored only as a salted PBKDF2-SHA256 hash.",
            )
        },
        "/auth/login": {
            "post": _operation(
                "Accounts",
                "Sign in (sets the session cookie)",
                {
                    "200": _response("Signed in"),
                    "400": ERROR_RESPONSE,
                    "401": ERROR_RESPONSE,
                    "429": ERROR_RESPONSE,
                },
                body=_object(
                    {"username": STRING, "password": STRING, "remember": BOOLEAN},
                    ["username", "password"],
                    {"username": "alice", "password": "correct-horse-42", "remember": True},
                ),
                description="5 wrong passwords in 5 minutes for a username or address "
                "returns 429 until the window passes.",
            )
        },
        "/auth/logout": {
            "post": _operation("Accounts", "Sign out", {"204": _response("Signed out")}),
        },
        "/auth/me": {
            "get": _operation(
                "Accounts",
                "The signed-in account",
                {"200": _response("Account"), "401": ERROR_RESPONSE},
            ),
        },
        "/share": {
            "get": _operation(
                "System",
                "Addresses for invite links (network addresses when started with --share)",
                {"200": _response("Base URLs")},
            )
        },
        "/team": {
            "get": _operation(
                "Team", "Group members and contact details", {"200": _response("Members")}
            ),
            "post": _operation(
                "Team",
                "Add a group member",
                {"201": _response("Created"), "400": ERROR_RESPONSE},
                body=_object(
                    {
                        "name": STRING,
                        "student_id": STRING,
                        "email": STRING,
                        "phone": STRING,
                        "role": STRING,
                        "username": STRING,
                    },
                    ["name"],
                    {
                        "name": "Ann Lee",
                        "student_id": "A001234",
                        "email": "ann@example.com",
                        "phone": "0400 000 000",
                        "role": "Chat prototype lead",
                    },
                ),
            ),
        },
        "/team/{member_id}": {
            "put": _operation(
                "Team",
                "Update a group member",
                {"200": _response("Updated"), "400": ERROR_RESPONSE, "404": ERROR_RESPONSE},
                params=[_path("member_id", "Member id (integer)")],
                body=_object(
                    {
                        "name": STRING,
                        "student_id": STRING,
                        "email": STRING,
                        "phone": STRING,
                        "role": STRING,
                    },
                    ["name"],
                ),
            ),
            "delete": _operation(
                "Team",
                "Remove a group member",
                {"204": _response("Removed"), "404": ERROR_RESPONSE},
                params=[_path("member_id", "Member id (integer)")],
            ),
        },
        "/records": {
            "get": _operation(
                "Records",
                "Database summary: stored rows per type, file size, recorder status",
                {"200": _response("Summary")},
            ),
            "delete": _operation(
                "Records",
                "Delete stored history (all types, or one with ?kind=)",
                {"204": _response("Deleted"), "404": ERROR_RESPONSE},
                params=[_query("kind", "Only this type", STRING)],
            ),
        },
        "/records/{kind}": {
            "get": _operation(
                "Records",
                "Search stored records (newest first, paginated)",
                {
                    "200": _response("A page of records", _ref("RecordPage")),
                    "400": ERROR_RESPONSE,
                    "404": ERROR_RESPONSE,
                },
                params=[
                    kind,
                    *record_filters,
                    _query("limit", "Page size (1-500, default 50)"),
                    _query("offset", "Rows to skip"),
                    _query("order", "desc (default) or asc", STRING),
                ],
                description="Everything the console has seen on RabbitMQ is saved to "
                "the database (SQLite by default) and kept across restarts.",
            )
        },
        "/records/{kind}/export.csv": {
            "get": _operation(
                "Records",
                "Download records as CSV (same filters, oldest first)",
                {
                    "200": {
                        "description": "CSV file",
                        "content": {"text/csv": {"schema": STRING}},
                    },
                    "404": ERROR_RESPONSE,
                },
                params=[kind, *record_filters],
            )
        },
    }

    return {
        "openapi": "3.0.3",
        "info": {
            "title": "PBT205 Middleware Console API",
            "version": "1.2.0",
            "description": "REST interface to the chat, trading and contact-tracing "
            "prototypes. Every write is published to RabbitMQ; the "
            "command-line programs and this API interoperate. Every endpoint except "
            "/health and /auth/login|register needs a signed-in session (401 otherwise); "
            "chat messages and orders are sent as the signed-in account.",
        },
        "servers": [{"url": "/api/v1"}],
        "tags": [
            {"name": t}
            for t in ("Accounts", "System", "Chat", "Trading", "Contact tracing", "Records", "Team")
        ],
        "paths": paths,
        "components": {"schemas": schemas},
    }