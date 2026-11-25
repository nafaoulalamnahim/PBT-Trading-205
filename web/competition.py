# competition.py - timed trading rounds
# everyone starts a round with the same cash and the leaderboard ranks accounts by their value

from __future__ import annotations

import threading
import time

LENGTHS = (180, 300, 600)
DEFAULT_LENGTH = 300
# "what if you had just bought this and held it" is shown next to the results
BENCHMARK = "BTCUSDT"


class CompetitionError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Competition:
    def __init__(self, starting_cash: float, clock=time.time) -> None:
        self.starting_cash = starting_cash
        self._clock = clock
        self._lock = threading.Lock()
        self._round: dict | None = None
        self._last: dict | None = None
        self._next_id = 1

    # the last finished round, loaded from the database when the site starts
    def restore(self, last: dict | None, next_id: int) -> None:
        with self._lock:
            self._last = last
            self._next_id = next_id

    def running(self) -> bool:
        with self._lock:
            return self._round is not None

    # the clock has run out but nobody has closed the round yet
    def due(self) -> bool:
        with self._lock:
            return self._round is not None and self._clock() >= self._round["ends_at"]

    def start(self, started_by: str, seconds: int, benchmark_price: float | None = None) -> dict:
        if seconds not in LENGTHS:
            choices = ", ".join(str(s) for s in LENGTHS)
            raise CompetitionError("invalid_round", f"seconds must be one of {choices}")
        with self._lock:
            if self._round is not None:
                raise CompetitionError("round_running", "a round is already running")
            now = self._clock()
            self._round = {
                "id": self._next_id,
                "started_by": started_by,
                "started_at": now,
                "ends_at": now + seconds,
                "seconds": seconds,
                "benchmark_start": benchmark_price,
                "trades": {},
            }
            self._next_id += 1
            return self._public(self._round)

    # the round could not be announced, so it never happened
    def abort(self) -> None:
        with self._lock:
            if self._round is not None:
                self._next_id = self._round["id"]
                self._round = None

    def on_trade(self, t: dict) -> None:
        with self._lock:
            if self._round is None:
                return
            for name in {t.get("buyer"), t.get("seller")}:
                if name:
                    self._round["trades"][name] = self._round["trades"].get(name, 0) + 1

    @staticmethod
    def _public(r: dict) -> dict:
        return {k: r[k] for k in ("id", "started_by", "started_at", "ends_at", "seconds")}

    # rows: [{"trader", "equity", "pnl"}], best first with rank and trade count added
    @staticmethod
    def _ranked(rows: list[dict], trades: dict) -> list[dict]:
        ordered = sorted(rows, key=lambda r: (-r["equity"], r["trader"]))
        return [dict(r, rank=i + 1, trades=trades.get(r["trader"], 0)) for i, r in enumerate(ordered)]

    def _hold(self, start: float | None, now: float | None) -> dict | None:
        if not start or not now:
            return None
        return {"symbol": BENCHMARK, "start": start, "now": now,
                "pnl": round(self.starting_cash * (now / start - 1), 2)}

    # closes the round and returns the result, or None if no round was running
    def finish(self, rows: list[dict], benchmark_price: float | None = None) -> dict | None:
        with self._lock:
            r = self._round
            if r is None:
                return None
            self._round = None
            result = self._public(r)
            result["ended_at"] = min(self._clock(), r["ends_at"])
            result["leaderboard"] = self._ranked(rows, r["trades"])
            result["hold"] = self._hold(r["benchmark_start"], benchmark_price)
            self._last = result
            return dict(result)

    def status(self, rows: list[dict], benchmark_price: float | None = None) -> dict:
        with self._lock:
            base = {"lengths": list(LENGTHS), "default_length": DEFAULT_LENGTH,
                    "starting_cash": self.starting_cash}
            r = self._round
            if r is not None:
                remaining = max(0.0, r["ends_at"] - self._clock())
                return dict(base, state="running", round=dict(self._public(r), remaining=round(remaining, 1)),
                            leaderboard=self._ranked(rows, r["trades"]),
                            hold=self._hold(r["benchmark_start"], benchmark_price))
            if self._last is not None:
                last = self._last
                info = {k: v for k, v in last.items() if k not in ("leaderboard", "hold")}
                return dict(base, state="ended", round=info, leaderboard=last["leaderboard"], hold=last["hold"])
            return dict(base, state="idle", round=None, leaderboard=self._ranked(rows, {}), hold=None)
