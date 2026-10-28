"""Turnaround strategy: for each city, from 16:30 local time watch for a leader turnaround, buy $5 of
the new leader (YES) and rest a limit sell at +10%. Dry run unless LIVE_TRADING=1.

Every buy, sell fill and final result is logged to data/trades_{live,dry}.csv (see trade_log.py).
A sell that only partly fills stays on the book until it is all sold or the market resolves; any
unsold shares are then settled at the resolution payout (win = $1 each, loss = $0).

Run:  python turnaround_bot.py
"""
import json
import logging
import re
import signal
import sys
import time
import traceback
from logging.handlers import RotatingFileHandler
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import requests

import constants
import trade_log
from polymarket import PublicClient
from util import auto_buyer
from util.cities import CITIES
from util.telegram_notifier import notify_sync
from util.token_getter import fetch_resolution, fetch_tokens
from turnaround import (
    BET_USD, WIDE_SPREAD, LeaderTracker, book_check, book_price, in_watch_window, sell_target,
)

POLL_INTERVAL = 3            # seconds between scan cycles
FETCH_WORKERS = 8
SELL_CHECK_INTERVAL = 60     # seconds between open-sell checks
RESOLUTION_INTERVAL = 300    # seconds between market-resolution checks
MAX_BUY_ATTEMPTS = 3         # per city per day, only counted when the order did not fill
SELL_RETRIES = 4             # fresh shares can take a moment to settle before they can be sold
SELL_RETRY_DELAY = 2
DUST = Decimal("0.01")       # share amounts below this count as zero
ALERT_COOLDOWN = 600         # seconds: the same alert is sent at most this often
FETCH_ALERT_MIN_CITIES = 3   # alert when this many cities fail to fetch in one scan

STATE_PATH = Path(__file__).parent / "data" / ("state_live.json" if constants.LIVE_TRADING else "state_dry.json")
COOLDOWN_PATH = Path(__file__).parent / "data" / "alert_cooldown.json"   # only used by crash alerts (survive restarts)
LOG_PATH = Path(__file__).parent / "data" / "logs" / "bot.log"   # in the mounted volume: survives redeploys
D = Decimal
stop_requested = False
_last_alert = {}             # where -> time of the last Telegram alert
_suppressed = {}             # where -> alerts skipped since then
_SECRET = re.compile(r"0x[0-9a-fA-F]{64}|\d{8,}:AA[\w-]{30,}")   # private keys, bot tokens


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def redact(text):
    return _SECRET.sub("<redacted>", text)


def alert_error(where, exc=None, detail="", cooldown=ALERT_COOLDOWN, persist=False):
    """Telegram an error, at most once per cooldown per `where`: a loop that keeps failing would
    otherwise message every few seconds. persist=True keeps the cooldown across restarts (crash loops)."""
    now = time.time()
    if persist:
        try:
            _last_alert.update(json.loads(COOLDOWN_PATH.read_text()))
        except (OSError, ValueError):
            pass
    if now - _last_alert.get(where, 0) < cooldown:
        _suppressed[where] = _suppressed.get(where, 0) + 1
        return
    lines = [f"🚨 {where} ({'LIVE' if constants.LIVE_TRADING else 'DRY RUN'})"]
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


def tlog(key, trade, event, **kw):
    city, date = key.split("|")
    trade_log.log_event(constants.LIVE_TRADING, city, date, trade.get("bucket", ""), event, **kw)


# ==========================================
# STATE (survives restarts: baselines, one-buy-per-day guard, open trades)
# ==========================================
def load_state():
    try:
        text = STATE_PATH.read_text()
    except FileNotFoundError:
        return {"leaders": {}, "trades": {}}
    try:
        return json.loads(text)
    except ValueError as e:
        # Starting fresh would drop open trades and the one-buy-per-day guard.
        raise SystemExit(f"state file {STATE_PATH} is corrupt ({e}); fix or remove it to start fresh")


def save_state(state, tracker):
    state["leaders"] = tracker.data
    STATE_PATH.parent.mkdir(exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(STATE_PATH)


def fetch_book_prices(tokens, chunk=200):
    """{token: (mid, spread)} for the tokens whose live book gives a price, via the batched /books."""
    prices = {}
    for i in range(0, len(tokens), chunk):
        resp = requests.post(f"{constants.HOST}/books", json=[{"token_id": t} for t in tokens[i:i + chunk]], timeout=15)
        resp.raise_for_status()
        for b in resp.json():
            prices[b["asset_id"]] = book_price(b.get("bids", []), b.get("asks", []))
    return prices


def get_book(token_id):
    with PublicClient() as c:
        return c.get_order_book(asset_id=token_id)


def holding(token_id):
    """Shares of this token currently held by the wallet (Data API)."""
    with PublicClient() as c:
        return sum((p.current_size for p in c.list_positions(user=constants.POLYMARKET_PROXY_ADDRESS).iter_items()
                    if p.asset_id == token_id), D(0))


# ==========================================
# TRADE LIFECYCLE
# ==========================================
def record_sell_fill(key, trade, delta, price):
    """Book a (partial) sell fill: log it and tell Telegram how much is sold so far."""
    if delta <= DUST:
        return
    trade["sold_shares"] = str(D(trade["sold_shares"]) + delta)
    trade["proceeds"] = str(D(trade["proceeds"]) + delta * price)
    tlog(key, trade, "SELL", shares=str(delta), price=str(price), usd=str(delta * price),
         order_id=trade.get("sell_order", ""), note="" if constants.LIVE_TRADING else "simulated fill")
    sold, total = D(trade["sold_shares"]), D(trade["shares"])
    kind = "all sold" if total - sold <= DUST else f"partial, {total - sold:.2f} still resting"
    notify_sync(f"💰 {key}: sold {sold:.2f}/{total:.2f} shares @ {price} ({kind})")


def close_trade(key, trade, note, payout=D(0)):
    pnl = D(trade["proceeds"]) + payout - D(trade["spent"])
    trade["status"] = "closed"
    tlog(key, trade, "CLOSED", pnl=f"{pnl:.4f}", note=note)
    notify_sync(f"{'✅' if pnl > 0 else '❌'} {key} closed: {note}\nP&L ${pnl:+.2f} "
                f"(spent ${D(trade['spent']):.2f}, sells ${D(trade['proceeds']):.2f}, settlement ${payout:.2f})")


def place_sell(trade, token_id, shares, target):
    """Rest a limit sell at the target; retries while the bought shares settle."""
    resp = {}
    for _ in range(SELL_RETRIES):
        resp = auto_buyer.limit_sell(token_id, float(target), float(shares))
        if resp.get("success"):
            trade["sell_order"] = resp["orderID"]
            trade["sell_status"] = "open"
            return True
        time.sleep(SELL_RETRY_DELAY)
    trade["sell_status"] = f"failed: {resp.get('errorMsg')}"
    return False


def record_buy(key, trade, token, spent, shares, tick, order_id=""):
    avg = spent / shares
    target = sell_target(avg, tick)
    trade.update(bought=True, status="open", token=token, spent=str(spent), shares=str(shares),
                 avg_price=str(avg), target=str(target) if target else None,
                 sold_shares="0", proceeds="0", sell_status="none", misses=0)
    tlog(key, trade, "BUY", shares=str(shares), price=str(avg), usd=str(spent), order_id=order_id,
         note="" if constants.LIVE_TRADING else "simulated fill")
    return avg, target


def handle_signal(sig, state, persist):
    city, date = sig["city"], sig["date"]
    key = LeaderTracker.key(city, date)
    trade = state["trades"].setdefault(key, {"attempts": 0})
    head = (f"🔄 {city} {date}: turnaround {sig['prev_leader']} ({sig['prev_pct']:.0%}) -> "
            f"{sig['new_leader']} ({sig['new_pct']:.0%}), gap {sig['gap']:.0%}")
    if (sig.get("spread") or 0) > WIDE_SPREAD:
        head += f" (thin book: spread {sig['spread']:.2f})"
    log(head)
    if trade.get("bought") or trade["attempts"] >= MAX_BUY_ATTEMPTS:
        return

    token = sig["yes_token"]
    try:
        book = get_book(token)
    except Exception as e:
        notify_sync(f"{head}\n⚠️ could not read the order book ({type(e).__name__}); no trade")
        return
    chk = book_check(book.asks)
    if not chk["ok"]:
        notify_sync(f"{head}\n⏭ skipped: {chk['reason']}")
        return
    trade["bucket"] = sig["new_leader"]
    tick = book.tick_size
    live_line = f"best ask {chk['best_ask']}, cap {chk['cap']}, depth ${chk['depth']:.2f}"

    if not constants.LIVE_TRADING:
        avg, target = record_buy(key, trade, token, D(str(BET_USD)), chk["shares"], tick)
        trade["dry_run"] = True
        notify_sync(f"🧪 DRY RUN {head}\nwould buy ${BET_USD:g} YES: {live_line}\n"
                    f"simulated fill {chk['shares']:.2f} sh @ {avg:.4f}, sell target {target}")
        return

    trade["attempts"] += 1
    persist()  # attempt is on disk before the order, so a crash can't loop buys
    resp = auto_buyer.market_buy_fak(token, BET_USD, max_price=float(chk["cap"]))
    if not resp.get("success"):
        return  # nothing filled; a later signal may retry (auto_buyer already sent the failure alert)
    spent, shares = D(resp["making_amount"]), D(resp["taking_amount"])
    if shares <= 0:
        trade["bought"] = True  # accepted but unfilled/delayed: do not buy again blindly
        notify_sync(f"⚠️ {head}\nbuy accepted but nothing filled yet (status {resp.get('status')}); check manually")
        return
    avg, target = record_buy(key, trade, token, spent, shares, tick, resp["orderID"])
    persist()  # the fill is on disk before anything slow, so a crash can't orphan the position
    sell_failed = target is not None and not place_sell(trade, token, shares, target)
    persist()
    partial = f"\n⚠️ PARTIAL BUY: ${spent:.2f} of ${BET_USD:g}" if spent < D(str(BET_USD)) * D("0.95") else ""
    notify_sync(f"{head}\n{live_line}\nbought {shares:.2f} sh @ avg {avg:.4f}, sell target {target}{partial}")
    if target is None:
        notify_sync(f"⚠️ {key}: +10% is above the max price. Holding to resolution.")
    elif sell_failed:
        notify_sync(f"⚠️ {key}: sell at {target} failed ({trade['sell_status']}). "
                    f"Holding to resolution; sell manually if you want out.")


def check_sells(state):
    """Live: follow each resting sell. Partial fills are booked as they happen; the order stays on the book."""
    client = auto_buyer.get_client()
    for key, trade in state["trades"].items():
        if trade.get("status") != "open" or trade.get("sell_status") != "open" or client is None:
            continue
        try:
            order = client.get_order(order_id=trade["sell_order"])
        except Exception:
            trade["misses"] = trade.get("misses", 0) + 1
            if trade["misses"] < 2:  # one failed lookup may be transient
                continue
            # The order is no longer open. What we still hold tells us what sold in the meantime.
            try:
                remaining = holding(trade["token"])
            except Exception:
                continue
            record_sell_fill(key, trade, D(trade["shares"]) - remaining - D(trade["sold_shares"]), D(trade["target"]))
            if D(trade["shares"]) - D(trade["sold_shares"]) > DUST:
                trade["sell_status"] = "gone"
                notify_sync(f"⚠️ {key}: sell order no longer open, {remaining:.2f} shares still held. "
                            f"Holding to resolution.")
        else:
            trade["misses"] = 0
            record_sell_fill(key, trade, order.size_matched - D(trade["sold_shares"]), order.price)
        if trade["status"] == "open" and D(trade["shares"]) - D(trade["sold_shares"]) <= DUST:
            close_trade(key, trade, "sold out at target")


def paper_sells(state, city, date, buckets):
    """Dry run: treat the +10% sell as filled once the bucket's price reaches the target."""
    key = LeaderTracker.key(city, date)
    trade = state["trades"].get(key)
    if not trade or not trade.get("dry_run") or trade.get("status") != "open" or not trade.get("target"):
        return
    price = next((b["yes_price"] for b in buckets if b["label"] == trade["bucket"]), None)
    if price is not None and D(str(price)) >= D(trade["target"]):
        record_sell_fill(key, trade, D(trade["shares"]) - D(trade["sold_shares"]), D(trade["target"]))
        close_trade(key, trade, "paper sell reached target")


def check_resolutions(state):
    """Settle trades whose market resolved: unsold shares pay $1 (win) or $0 (loss)."""
    for key, trade in state["trades"].items():
        if trade.get("status") != "open":
            continue
        city, date = key.split("|")
        outcome = fetch_resolution(city, date, trade["bucket"])
        if outcome is None:
            continue
        remaining = max(D(trade["shares"]) - D(trade["sold_shares"]), D(0))
        payout = remaining * D(str(outcome))
        note = f"market resolved {'WIN' if outcome else 'LOSS'}; {remaining:.2f} unsold shares settled at {outcome:g}"
        if outcome and remaining > DUST and constants.LIVE_TRADING:
            note += " (redeem them on Polymarket)"
        close_trade(key, trade, note, payout)


# ==========================================
# MAIN LOOP
# ==========================================
def scan(tracker, state, pool):
    active = [c for c in CITIES if in_watch_window(c)]
    failed = []
    results = list(zip(active, pool.map(fetch_tokens, active)))
    tokens = [b["yes_token"] for _, res in results if "error" not in res for b in res["buckets"] if b["yes_token"]]
    try:   # Gamma's prices lag the real book, so only the book decides who leads: no book, no scan
        prices = fetch_book_prices(tokens) if tokens else {}
    except Exception as e:
        log(f"order books: {type(e).__name__}: {e}")
        alert_error("fetching order books", e)
        return len(active)
    for city, res in results:
        if "error" in res:
            log(f"{city}: {res['error']}")
            failed.append((city, res["error"]))
            if "429" in res["error"]:
                time.sleep(5)
            continue
        for b in res["buckets"]:
            b["yes_price"], b["spread"] = prices.get(b["yes_token"], (None, None))
        try:  # one city's failure must not stop the others
            if not constants.LIVE_TRADING:
                paper_sells(state, city, res["date"], res["buckets"])
            sig = tracker.check(city, res["date"], res["buckets"])
            if sig:
                handle_signal(sig, state, lambda: save_state(state, tracker))
        except Exception as e:
            log(f"{city}: {type(e).__name__}: {e}")
            alert_error(f"{city}: error while handling the market", e)
    if len(failed) >= FETCH_ALERT_MIN_CITIES:
        alert_error("fetching markets", detail=f"{len(failed)}/{len(active)} cities failed, e.g. {failed[0][0]}: {failed[0][1]}")
    return len(active)


def step(name, fn):
    """Run one part of the loop; a failure is logged and alerted, and the other parts still run."""
    try:
        fn()
    except Exception as e:
        log(f"{name} error: {type(e).__name__}: {e}")
        alert_error(name, e)


class _Tee:
    """Copy everything printed (by this bot and by auto_buyer etc.) into the rotating log file."""

    def __init__(self, stream, logger):
        self.stream, self.logger, self.buf = stream, logger, ""

    def write(self, text):
        self.stream.write(text)
        self.buf += text
        *lines, self.buf = self.buf.split("\n")
        for line in lines:
            if line.strip():
                self.logger.info(line)

    def flush(self):
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def setup_file_logging():
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(LOG_PATH, maxBytes=5_000_000, backupCount=10, encoding="utf-8")  # ~55 MB max
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    logger = logging.getLogger("turnaround_bot.file")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(handler)
    sys.stdout, sys.stderr = _Tee(sys.stdout, logger), _Tee(sys.stderr, logger)


def request_stop(signum, frame):
    """docker stop / deploys send SIGTERM: finish the current cycle (never cut a trade in half) and exit."""
    global stop_requested
    stop_requested = True
    log("stop requested, finishing the current cycle...")


def main():
    setup_file_logging()
    if constants.LIVE_TRADING:
        constants.validate_trading_config()
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    state = load_state()
    tracker = LeaderTracker(state.get("leaders", {}))
    mode = "LIVE" if constants.LIVE_TRADING else "DRY RUN"
    notify_sync(f"🚀 turnaround bot started ({mode}), {len(CITIES)} cities, ${BET_USD:g} per trade")
    log(f"started ({mode}), state: {STATE_PATH}")
    last_sell_check = last_resolution_check = 0
    with ThreadPoolExecutor(FETCH_WORKERS) as pool:
        while not stop_requested:
            step("scan", lambda: scan(tracker, state, pool))
            if constants.LIVE_TRADING and time.time() - last_sell_check > SELL_CHECK_INTERVAL:
                step("checking open sells", lambda: check_sells(state))
                last_sell_check = time.time()
            if time.time() - last_resolution_check > RESOLUTION_INTERVAL:
                step("checking market resolutions", lambda: check_resolutions(state))
                last_resolution_check = time.time()
            step("saving state", lambda: save_state(state, tracker))
            for _ in range(POLL_INTERVAL * 10):  # sleep in slices so a stop request is honoured quickly
                if stop_requested:
                    break
                time.sleep(0.1)
    log("stopped")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"FATAL: {type(e).__name__}: {e}")
        alert_error("FATAL: bot crashed and stopped", e, persist=True)   # docker restarts it; don't spam a crash loop
        raise
