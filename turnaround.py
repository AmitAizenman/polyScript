"""Turnaround detection for Polymarket daily-temperature markets.

For each city and local date we track the leading bucket (highest YES price, from the live order book mid, never Gamma, whose prices lag). A turnaround is a
different bucket taking over the lead while it leads the runner-up by at least MIN_GAP, and holding
that lead for CONFIRM_SCANS further scans without its price dropping (0 = fire on first sight).
Same rules as PolyKesef, except that CONFIRM_SCANS is 0 here.
"""
from datetime import datetime, time
from decimal import Decimal, ROUND_CEILING
from zoneinfo import ZoneInfo

from util.cities import CITY_TIMEZONES

# ── STRATEGY ──
WATCH_FROM = time(16, 30)      # local time: record the baseline leader, then watch for a turnaround
MIN_GAP = 0.10                 # new leader must lead the runner-up by >= 10 points
CONFIRM_SCANS = 0              # scans the new leader must hold (price not dropping) before we act; 0 = act at once
MAX_YES_PRICE = 0.90           # skip when YES is above this: the +10% target would not be reachable
BET_USD = 5.0
PROFIT_TARGET = Decimal("1.10")
MAX_SLIPPAGE = Decimal("0.03")   # buy price cap = live best ask + this
MAX_BOOK_SPREAD = 0.50         # a book wider than this (0.001 / 0.999) is empty or settled: no price
WIDE_SPREAD = 0.10             # leader spreads above this are flagged in the alert


def local_now(city, now=None):
    """Current time in the city's timezone (now: a tz-aware datetime, for tests)."""
    tz = ZoneInfo(CITY_TIMEZONES[city])
    return now.astimezone(tz) if now else datetime.now(tz)


def in_watch_window(city, now=None):
    return local_now(city, now).time() >= WATCH_FROM


def sell_target(avg_price, tick):
    """avg_price * 1.10 rounded UP to the tick grid, or None if it would exceed the max price."""
    tick = Decimal(str(tick))
    target = Decimal(str(avg_price)) * PROFIT_TARGET
    target = (target / tick).to_integral_value(rounding=ROUND_CEILING) * tick
    return target if target <= 1 - tick else None


class LeaderTracker:
    """Per city+date leader tracking. `data` is plain JSON so the caller can persist it."""

    def __init__(self, data=None):
        self.data = data if data is not None else {}   # key -> {"leader", "leader_pct"}
        self.pending = {}                              # key -> confirmation in progress

    @staticmethod
    def key(city, date):
        return f"{city}|{date}"

    @staticmethod
    def _signal(rec, city, date, leader, runner_up, gap, prev_leader, prev_pct):
        rec["leader"], rec["leader_pct"] = leader["label"], leader["yes_price"]
        return {
            "city": city, "date": date,
            "prev_leader": prev_leader, "prev_pct": prev_pct,
            "new_leader": leader["label"], "new_pct": leader["yes_price"],
            "yes_token": leader["yes_token"],
            "runner_up": runner_up["label"] if runner_up else "?",
            "runner_up_pct": runner_up["yes_price"] if runner_up else 0,
            "gap": round(gap, 4), "spread": leader.get("spread"),
        }

    def check(self, city, date, buckets):
        """buckets: [{"label", "yes_price", "yes_token"}, ...]. Returns a signal dict once a
        turnaround is confirmed, else None. The first call for a city+date only sets the baseline."""
        priced = [b for b in buckets if b.get("yes_price") is not None]
        if not priced:
            return None
        ranked = sorted(priced, key=lambda b: b["yes_price"], reverse=True)
        leader = ranked[0]
        runner_up = ranked[1] if len(ranked) > 1 else None
        gap = leader["yes_price"] - (runner_up["yes_price"] if runner_up else 0)

        k = self.key(city, date)
        rec = self.data.get(k)
        if rec is None:
            self.data[k] = {"leader": leader["label"], "leader_pct": leader["yes_price"]}
            self.pending.pop(k, None)
            return None

        pend = self.pending.get(k)
        if pend is not None:
            if leader["label"] != pend["bucket"]:
                del self.pending[k]            # lead changed again: re-evaluate below
            elif leader["yes_price"] < pend["price"]:
                del self.pending[k]            # price dropped: transient flip
                return None
            else:
                pend["price"] = leader["yes_price"]
                pend["scans_left"] -= 1
                if pend["scans_left"] > 0:
                    return None
                del self.pending[k]
                return self._signal(rec, city, date, leader, runner_up, gap,
                                    pend["prev_leader"], pend["prev_pct"])

        if leader["label"] == rec["leader"]:
            rec["leader_pct"] = leader["yes_price"]
            return None
        if gap < MIN_GAP:
            return None                        # too close to call; keep the old leader
        if CONFIRM_SCANS <= 0:
            return self._signal(rec, city, date, leader, runner_up, gap, rec["leader"], rec["leader_pct"])
        self.pending[k] = {
            "bucket": leader["label"], "price": leader["yes_price"],
            "scans_left": CONFIRM_SCANS,
            "prev_leader": rec["leader"], "prev_pct": rec["leader_pct"],
        }
        return None


def book_price(bids, asks):
    """(price, spread) of a bucket's YES from its live book, for leader detection.

    levels are dicts with "price". The price is the mid of best bid and best ask; a book with bids
    but no asks (a near-certain bucket) is priced at its best bid. No bids, or a spread wider than
    MAX_BOOK_SPREAD (empty or settled bucket), gives (None, None): it must not look like a leader.
    """
    if not bids:
        return None, None
    bid = max(float(b["price"]) for b in bids)
    if not asks:
        return bid, 0.0
    ask = min(float(a["price"]) for a in asks)
    if ask - bid > MAX_BOOK_SPREAD:
        return None, None
    return (bid + ask) / 2, ask - bid


def book_check(asks, bet_usd=BET_USD):
    """Decide from the LIVE ask side of the book whether a buy is worth placing.

    asks: objects with .price and .size (the SDK's OrderBookLevel), any order.
    Returns {"ok", "reason", "best_ask", "cap", "depth", "avg_price", "shares"}. cap is the price
    limit for the order; depth is the USD resting at or below it; avg_price/shares are what walking
    the book for bet_usd would give.
    """
    out = {"ok": False, "reason": None, "best_ask": None, "cap": None, "depth": Decimal(0),
           "avg_price": None, "shares": Decimal(0)}
    levels = sorted(((Decimal(str(a.price)), Decimal(str(a.size))) for a in asks), key=lambda x: x[0])
    if not levels:
        out["reason"] = "no asks in the book"
        return out
    best = levels[0][0]
    out["best_ask"] = best
    if best > Decimal(str(MAX_YES_PRICE)):
        out["reason"] = f"best ask {best} above max {MAX_YES_PRICE}"
        return out
    cap = min(best + MAX_SLIPPAGE, Decimal("0.99"))
    out["cap"] = cap
    spent = shares = Decimal(0)
    for price, size in levels:
        if price > cap:
            break
        out["depth"] += price * size
        take = min(size, (Decimal(str(bet_usd)) - spent) / price)
        if take > 0:
            spent += take * price
            shares += take
    if out["depth"] < Decimal(str(bet_usd)):
        out["reason"] = f"thin book: ${out['depth']:.2f} within cap {cap}, need ${bet_usd:g}"
        return out
    out.update(ok=True, avg_price=spent / shares, shares=shares)
    return out
