"""Jump strategy: a bucket's YES price leaps from a long shot to a likely winner within seconds (a new
temperature reading crosses into that bucket and the market reprices at once). Buy the new favourite if the
book still has an ask low enough, and rest a sell at SELL_PRICE. Pure rules, no I/O. Dry run only so far.

Example (Munich 13°C, 2026-11-11): mid 0.015 -> 0.79 in under 10 s, but the best ask was already 0.96, so
plan_buy refuses it: buying at 0.96 to sell at 0.95 would lose money. The strategy only trades when the
book leaves a gap below SELL_PRICE.
"""
from collections import deque
from decimal import Decimal

# ── STRATEGY ──
JUMP_FROM = 0.10        # the bucket must have been at or below this mid ...
JUMP_TO = 0.50          # ... and now be at or above this one ...
JUMP_WINDOW = 30        # ... within this many seconds
MAX_BUY_ASK = Decimal("0.93")   # never buy above this: SELL_PRICE would leave no profit after the spread
SELL_PRICE = Decimal("0.95")
BET_USD = 5.0
MIN_SHARES = Decimal(5)         # the markets' minimum order size


def mid_of(bids, asks):
    """Mid price of a book, or None when it is empty. bids/asks: lists of (price, size)."""
    bid = max((p for p, _ in bids), default=None)
    ask = min((p for p, _ in asks), default=None)
    if bid is not None and ask is not None:
        return (bid + ask) / 2
    return bid if bid is not None else ask


class JumpDetector:
    """Feeds on one mid price per token per poll; fires at most once per token."""

    def __init__(self):
        self.hist = {}       # token -> deque[(ts, mid)] within JUMP_WINDOW
        self.fired = set()

    def update(self, token, ts, mid):
        """Returns {"from", "to", "secs"} when this mid completes a jump, else None."""
        if mid is None:
            return None
        h = self.hist.setdefault(token, deque())
        h.append((ts, mid))
        while h and ts - h[0][0] > JUMP_WINDOW:
            h.popleft()
        if token in self.fired or mid < JUMP_TO:
            return None
        low_ts, low = min(h, key=lambda x: x[1])
        if low > JUMP_FROM:
            return None
        self.fired.add(token)
        return {"from": low, "to": mid, "secs": ts - low_ts}


def plan_buy(asks, bet_usd=BET_USD):
    """Decide from the LIVE ask side whether to buy. asks: (price, size) pairs, any order.
    Returns {"ok", "reason", "best_ask", "depth", "avg_price", "shares"}; only levels up to MAX_BUY_ASK count."""
    out = {"ok": False, "reason": None, "best_ask": None, "depth": Decimal(0),
           "avg_price": None, "shares": Decimal(0)}
    levels = sorted(((Decimal(str(p)), Decimal(str(s))) for p, s in asks), key=lambda x: x[0])
    if not levels:
        out["reason"] = "no asks in the book"
        return out
    out["best_ask"] = levels[0][0]
    if levels[0][0] > MAX_BUY_ASK:
        out["reason"] = f"best ask {levels[0][0]} above max {MAX_BUY_ASK}"
        return out
    bet = Decimal(str(bet_usd))
    spent = shares = Decimal(0)
    for price, size in levels:
        if price > MAX_BUY_ASK:
            break
        out["depth"] += price * size
        take = min(size, (bet - spent) / price)
        if take > 0:
            spent += take * price
            shares += take
    if out["depth"] < bet:
        out["reason"] = f"thin book: ${out['depth']:.2f} up to {MAX_BUY_ASK}, need ${bet_usd:g}"
        return out
    if shares < MIN_SHARES:
        out["reason"] = f"{shares:.2f} shares is below the {MIN_SHARES} minimum order size"
        return out
    out.update(ok=True, avg_price=spent / shares, shares=shares)
    return out
