"""Jump bot: polls the live order books of every city in its watch window once a second and, when a bucket's
price leaps from a long shot to a likely winner (see jump.py), paper-buys $5 of its YES and rests a paper
sell at SELL_PRICE. DRY RUN ONLY: it never places real orders. Own state/trade files (data/*_jump*).

Run:  python jump_bot.py
"""
import csv
import json
import re
import signal
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import requests

import jump
import trade_log
from turnaround import in_watch_window
from util import feature_flags
from util.cities import CITIES
from util.telegram_notifier import notify_sync
from util.token_getter import fetch_resolution, fetch_tokens, today_for_city

CLOB_BOOKS = "https://clob.polymarket.com/books"
POLL_INTERVAL = 1.0          # seconds between book polls
CHUNK = 200                  # tokens per /books request
FETCH_WORKERS = 4
MARKET_REFRESH = 600         # seconds between re-reading a city's buckets from Gamma
RESOLUTION_INTERVAL = 300
JUMP_CITIES = ["madrid", "seattle", "munich"]   # only these are watched for now (must exist in util/cities.CITIES)
BACKOFF = 5                 # seconds to wait after a rate limit / failed poll
STATE_PATH = Path(__file__).parent / "data" / "state_jump_dry.json"
TRADES_PATH = Path(__file__).parent / "data" / "trades_jump.csv"
COOLDOWN_PATH = Path(__file__).parent / "data" / "alert_cooldown_jump.json"   # crash alerts survive restarts
ALERT_COOLDOWN = 600         # seconds: the same alert is sent at most this often
D = Decimal
stop_requested = False
_local = threading.local()
_last_alert = {}             # where -> time of the last Telegram alert
_suppressed = {}             # where -> alerts skipped since then
_SECRET = re.compile(r"0x[0-9a-fA-F]{64}|\d{8,}:AA[\w-]{30,}")   # private keys, bot tokens


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def redact(text):
    return _SECRET.sub("<redacted>", text)


def alert_error(where, exc=None, detail="", cooldown=ALERT_COOLDOWN, persist=False):
    """Telegram an error, at most once per cooldown per `where`: a loop that fails every second would
    otherwise message every second. persist=True keeps the cooldown across restarts (crash loops)."""
    now = time.time()
    if persist:
        try:
            _last_alert.update(json.loads(COOLDOWN_PATH.read_text()))
        except (OSError, ValueError):
            pass
    if now - _last_alert.get(where, 0) < cooldown:
        _suppressed[where] = _suppressed.get(where, 0) + 1
        return
    lines = [f"🚨 jump bot: {where} (DRY RUN)"]
    if exc is not None:
        lines.append(f"{type(exc).__name__}: {exc}")
        frames = traceback.extract_tb(exc.__traceback__)[-3:]
        lines += [f"  at {Path(f.filename).name}:{f.lineno} in {f.name}" for f in frames]
    if detail:
        lines.append(detail)
    if _suppressed.get(where):
        lines.append(f"(+{_suppressed.pop(where)} similar alerts suppressed)")
    notify_sync(redact("\n".join(lines))[:1500])
    _last_alert[where] = now
    if persist:
        try:
            COOLDOWN_PATH.parent.mkdir(exist_ok=True)
            COOLDOWN_PATH.write_text(json.dumps(_last_alert))
        except OSError:
            pass


def load_state():
    try:
        return json.loads(STATE_PATH.read_text())
    except FileNotFoundError:
        return {"trades": {}}


def save_state(state):
    STATE_PATH.parent.mkdir(exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(STATE_PATH)


def tlog(key, trade, event, shares="", price="", usd="", pnl=""):
    """Append a BUY / SELL / CLOSED row to this bot's own CSV (same columns as trade_log.py)."""
    city, date = key.split("|")
    new = not TRADES_PATH.exists()
    TRADES_PATH.parent.mkdir(exist_ok=True)
    with TRADES_PATH.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(trade_log.COLUMNS)
        w.writerow([datetime.now().isoformat(timespec="seconds"), city, date, trade["bucket"], event,
                    shares, price, usd, pnl, "", "simulated"])


# ==========================================
# MARKETS + BOOKS
# ==========================================
class Markets:
    """token -> (city, date, label) for every city in its watch window, refreshed from Gamma."""

    def __init__(self):
        self.cities = {}     # city -> {"date", "fetched", "buckets"}

    def refresh(self, pool):
        active = [c for c in JUMP_CITIES if in_watch_window(c)]
        stale = [c for c in active
                 if c not in self.cities
                 or time.time() - self.cities[c]["fetched"] > MARKET_REFRESH
                 or self.cities[c]["date"] != str(today_for_city(c))]
        for city, res in zip(stale, pool.map(fetch_tokens, stale)):
            if "error" in res:
                log(f"{city}: {res['error']}")
                self.cities.setdefault(city, {"date": "", "buckets": []})["fetched"] = time.time() - MARKET_REFRESH + 60
                continue
            self.cities[city] = {"date": res["date"], "fetched": time.time(), "buckets": res["buckets"]}
        return {b["yes_token"]: (c, self.cities[c]["date"], b["label"])
                for c in active if c in self.cities for b in self.cities[c]["buckets"] if b.get("yes_token")}


def post_books(tokens):
    s = getattr(_local, "session", None)
    if s is None:
        s = _local.session = requests.Session()
    resp = s.post(CLOB_BOOKS, json=[{"token_id": t} for t in tokens], timeout=10)
    resp.raise_for_status()
    return resp.json()


def fetch_books(pool, tokens):
    tokens = list(tokens)
    out = {}
    for books in pool.map(post_books, [tokens[i:i + CHUNK] for i in range(0, len(tokens), CHUNK)]):
        for b in books:
            out[b["asset_id"]] = (
                [(float(x["price"]), float(x["size"])) for x in b.get("bids", [])],
                [(float(x["price"]), float(x["size"])) for x in b.get("asks", [])],
            )
    return out


# ==========================================
# TRADES
# ==========================================
def close_trade(key, trade, note, payout=D(0)):
    pnl = D(trade["proceeds"]) + payout - D(trade["spent"])
    trade["status"] = "closed"
    tlog(key, trade, "CLOSED", pnl=f"{pnl:.4f}")
    notify_sync(f"{'✅' if pnl > 0 else '❌'} JUMP {key} closed: {note}\nP&L ${pnl:+.2f} (spent ${D(trade['spent']):.2f})")


def handle_jump(state, key, label, token, asks, jmp):
    head = f"{key} {label}: price jumped {jmp['from']:.3f} -> {jmp['to']:.2f} in {jmp['secs']:.0f}s"
    trade = state["trades"].get(key)
    if trade:
        log(f"{head} (already traded this market)")
        return
    plan = jump.plan_buy(asks)
    if not plan["ok"]:
        log(f"{head}: skipped, {plan['reason']}")
        notify_sync(f"⚡⏭ JUMP {head}\nskipped: {plan['reason']}")
        return
    state["trades"][key] = trade = {
        "bucket": label, "token": token, "status": "open", "shares": str(plan["shares"]),
        "avg_price": str(plan["avg_price"]), "spent": str(plan["shares"] * plan["avg_price"]),
        "sold_shares": "0", "proceeds": "0", "target": str(jump.SELL_PRICE)}
    tlog(key, trade, "BUY", shares=trade["shares"], price=trade["avg_price"], usd=trade["spent"])
    notify_sync(f"⚡🧪 DRY RUN JUMP {head}\nwould buy ${jump.BET_USD:g} YES: best ask {plan['best_ask']}, "
                f"depth ${plan['depth']:.2f}\nsimulated fill {plan['shares']:.2f} sh @ {plan['avg_price']:.4f}, "
                f"sell at {jump.SELL_PRICE}")
    log(f"{head}: PAPER BUY {plan['shares']:.2f} sh @ {plan['avg_price']:.4f}")


def paper_sell(state, tokens_to_books):
    """A resting sell at SELL_PRICE counts as filled once the best bid reaches it."""
    for key, trade in state["trades"].items():
        if trade["status"] != "open" or trade["token"] not in tokens_to_books:
            continue
        bids = tokens_to_books[trade["token"]][0]
        if bids and D(str(max(p for p, _ in bids))) >= D(trade["target"]):
            shares = D(trade["shares"])
            trade["sold_shares"], trade["proceeds"] = str(shares), str(shares * D(trade["target"]))
            tlog(key, trade, "SELL", shares=str(shares), price=trade["target"], usd=trade["proceeds"])
            close_trade(key, trade, f"paper sell at {trade['target']}")


def check_resolutions(state):
    for key, trade in state["trades"].items():
        if trade["status"] != "open":
            continue
        city, date = key.split("|")
        outcome = fetch_resolution(city, date, trade["bucket"])
        if outcome is not None:
            payout = max(D(trade["shares"]) - D(trade["sold_shares"]), D(0)) * D(str(outcome))
            close_trade(key, trade, f"market resolved {'WIN' if outcome else 'LOSS'}", payout)


# ==========================================
# MAIN LOOP
# ==========================================
def request_stop(signum, frame):
    global stop_requested
    stop_requested = True
    log("stop requested, finishing the current poll...")


def main():
    if not feature_flags.is_enabled(feature_flags.JUMP_BOT, default=False):
        return feature_flags.idle_until_stopped(feature_flags.JUMP_BOT, log)
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    state, markets, detector = load_state(), Markets(), jump.JumpDetector()
    notify_sync(f"⚡ jump bot started (DRY RUN only), poll every {POLL_INTERVAL:g}s, cities: {', '.join(JUMP_CITIES)}")
    last_resolution = 0
    with ThreadPoolExecutor(FETCH_WORKERS) as pool:
        while not stop_requested:
            started = time.time()
            try:
                index = markets.refresh(pool)
                books = fetch_books(pool, index) if index else {}
                now = time.time()
                for token, (bids, asks) in books.items():
                    jmp = detector.update(token, now, jump.mid_of(bids, asks))
                    if jmp:
                        city, date, label = index[token]
                        handle_jump(state, f"{city}|{date}", label, token, asks, jmp)
                paper_sell(state, books)
                if now - last_resolution > RESOLUTION_INTERVAL:
                    check_resolutions(state)
                    last_resolution = now
                save_state(state)
            except requests.HTTPError as e:
                log(f"poll failed: {e}")
                alert_error("polling order books", e)
                time.sleep(BACKOFF if e.response is not None and e.response.status_code == 429 else 1)
            except Exception as e:
                log(f"poll failed: {type(e).__name__}: {e}")
                alert_error("poll loop error", e)
                time.sleep(BACKOFF)
            time.sleep(max(0.0, POLL_INTERVAL - (time.time() - started)))
    log("stopped")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"FATAL: {type(e).__name__}: {e}")
        alert_error("FATAL: bot crashed and stopped", e, persist=True)   # docker restarts it; don't spam a crash loop
        raise
