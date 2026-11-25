# wallet.py - the made-up money each account trades with
# every account starts with 20,000. A buy needs enough free cash and a sell needs enough
# free shares; money and shares in waiting orders are reserved until they fill or are cancelled

from __future__ import annotations

import threading

STARTING_CASH = 20000.0


# the order can't be accepted; code is what the api sends back
class WalletError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Wallets:
    def __init__(self, starting_cash: float = STARTING_CASH) -> None:
        self.starting_cash = starting_cash
        self._lock = threading.Lock()
        self._accounts: dict[str, dict] = {}

    # fills: (symbol, quantity, price) from stored trades, quantity < 0 for a sale
    def open(self, username: str, fills=()) -> None:
        account = {"cash": self.starting_cash, "shares": {}, "orders": {}}
        for symbol, quantity, price in fills:
            self._fill(account, symbol, quantity, price)
        with self._lock:
            self._accounts[username] = account

    def has(self, username: str) -> bool:
        with self._lock:
            return username in self._accounts

    # everyone back to the starting cash, e.g. after the trade records are deleted
    def reset(self) -> None:
        with self._lock:
            for account in self._accounts.values():
                account.update(cash=self.starting_cash, shares={}, orders={})

    @staticmethod
    def _fill(account: dict, symbol: str, quantity: int, price: float) -> None:
        account["cash"] -= quantity * price
        shares = account["shares"].get(symbol, 0) + quantity
        if shares:
            account["shares"][symbol] = shares
        else:
            account["shares"].pop(symbol, None)

    @staticmethod
    def _reserved_cash(account: dict) -> float:
        return sum(o["price"] * o["quantity"] for o in account["orders"].values() if o["side"] == "BUY")

    @staticmethod
    def _reserved_shares(account: dict, symbol: str) -> int:
        return sum(o["quantity"] for o in account["orders"].values()
                   if o["side"] == "SELL" and o["symbol"] == symbol)

    @staticmethod
    def _remember(account: dict, o: dict) -> None:
        account["orders"][str(o["order_id"])] = {
            "order_id": str(o["order_id"]),
            "symbol": o["symbol"],
            "side": o["side"],
            "price": float(o["price"]),
            "quantity": int(o["quantity"]),
            "timestamp": o.get("timestamp"),
        }

    # checks the account can afford the order and reserves the money or the shares
    def reserve(self, o: dict) -> None:
        with self._lock:
            account = self._accounts[o["username"]]
            quantity = int(o["quantity"])
            if o["side"] == "BUY":
                cost = float(o["price"]) * quantity
                free = account["cash"] - self._reserved_cash(account)
                if cost > free + 1e-9:
                    raise WalletError(
                        "insufficient_funds",
                        f"this order costs {cost:,.2f} but you have {max(free, 0):,.2f} available",
                    )
            else:
                owned = account["shares"].get(o["symbol"], 0)
                free = owned - self._reserved_shares(account, o["symbol"])
                if quantity > free:
                    raise WalletError(
                        "insufficient_shares",
                        f"you can sell {max(free, 0)} {o['symbol']} but this order is for {quantity}",
                    )
            self._remember(account, o)

    # an order that did not come through reserve(), e.g. from sendOrder.py
    def on_order(self, o: dict) -> None:
        with self._lock:
            account = self._accounts.get(str(o.get("username", "")))
            if account is not None and str(o.get("order_id", "")) not in account["orders"]:
                self._remember(account, o)

    def on_trade(self, t: dict) -> None:
        quantity = int(t["quantity"])
        price = float(t["price"])
        sides = ((t["buyer"], quantity, t.get("buy_order_id")), (t["seller"], -quantity, t.get("sell_order_id")))
        with self._lock:
            for username, signed, order_id in sides:
                account = self._accounts.get(username)
                if account is None:
                    continue
                self._fill(account, t["symbol"], signed, price)
                order = account["orders"].get(str(order_id))
                if order is not None:
                    order["quantity"] -= quantity
                    if order["quantity"] <= 0:
                        del account["orders"][str(order_id)]

    # the exchange took the order out of its book (or says it isn't there)
    def release(self, username: str, order_id: str) -> None:
        with self._lock:
            account = self._accounts.get(username)
            if account is not None:
                account["orders"].pop(str(order_id), None)

    def open_order(self, username: str, order_id: str) -> dict | None:
        with self._lock:
            account = self._accounts.get(username)
            order = account["orders"].get(str(order_id)) if account else None
            return dict(order) if order else None

    def all_open_orders(self) -> list[tuple[str, dict]]:
        with self._lock:
            return [(name, dict(o)) for name, account in self._accounts.items()
                    for o in account["orders"].values()]

    # every account's value, for the competition leaderboard
    def standings(self, last_price) -> list[dict]:
        with self._lock:
            names = list(self._accounts)
        rows = []
        for name in names:
            s = self.summary(name, last_price)
            rows.append({"trader": name, "equity": s["equity"], "pnl": s["pnl"]})
        return rows

    # last_price(symbol) -> the price used to value the shares, or None
    def summary(self, username: str, last_price) -> dict:
        with self._lock:
            account = self._accounts[username]
            cash = account["cash"]
            reserved = self._reserved_cash(account)
            shares = dict(account["shares"])
            held = {symbol: self._reserved_shares(account, symbol) for symbol in shares}
            orders = [dict(o) for o in account["orders"].values()]

        positions = []
        holdings = 0.0
        for symbol in sorted(shares):
            price = last_price(symbol)
            value = round(shares[symbol] * price, 2) if price is not None else None
            holdings += value or 0.0
            positions.append({
                "symbol": symbol,
                "quantity": shares[symbol],
                "reserved": held[symbol],
                "sellable": shares[symbol] - held[symbol],
                "last": price,
                "value": value,
            })
        equity = cash + holdings
        orders.sort(key=lambda o: o["timestamp"] or 0, reverse=True)
        return {
            "enabled": True,
            "trader": username,
            "starting_cash": self.starting_cash,
            "cash": round(cash, 2),
            "reserved": round(reserved, 2),
            "available": round(cash - reserved, 2),
            "holdings_value": round(holdings, 2),
            "equity": round(equity, 2),
            "pnl": round(equity - self.starting_cash, 2),
            "positions": positions,
            "open_orders": orders,
        }
