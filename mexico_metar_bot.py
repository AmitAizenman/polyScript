"""Mexico City METAR sniper: when MMMX reports 25 C or higher, buy $5 of that day's "25°C or higher" YES at once.

Polls the allmetsat.com MMMX page every second. The market's tokens are looked up ahead of time and the order client
is created at start, so a trigger only has to send the order. At most one buy per Mexico City date, remembered in
data/ so a restart cannot buy twice. Dry run unless MEXICO_METAR_LIVE=1 (not LIVE_TRADING, which only controls
turnaround_bot.py): a dry run does everything except the order and says so in Telegram. A Telegram message follows every attempt.

    .venv/bin/python mexico_metar_bot.py                   # dry run
    MEXICO_METAR_LIVE=1 .venv/bin/python mexico_metar_bot.py    # real orders
"""
import json
import os
import re
import signal
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from util import auto_buyer
from util.telegram_notifier import notify_background
from util.token_getter import fetch_tokens

CITY = "mexico-city"
TZ = ZoneInfo("America/Mexico_City")
URL = "https://en.allmetsat.com/metar-taf/north-america.php?icao=MMMX"
HEADERS = {"User-Agent": "polyscripts-bot"}
INTERVAL = 1
THRESHOLD_C = 25
BUCKET_PREFIX = "25°C"             # the market's label is "25°C or higher"
BET_USD = 5
TOKEN_RETRY = 30                   # seconds between market lookups while the token is missing
ALERT_FIRST, ALERT_EVERY = 30, 600  # consecutive poll failures before the first Telegram alert, then every N
LIVE = (os.getenv("MEXICO_METAR_LIVE") or "0") == "1"      # its own switch: LIVE_TRADING belongs to turnaround_bot
STATE_PATH = Path(__file__).parent / "data" / ("mexico_metar_live.json" if LIVE else "mexico_metar_dry.json")

METAR_LINE = re.compile(r"<b>METAR:</b>\s*(MMMX (\d{2})(\d{2})(\d{2})Z[^<]*)")
TEMP = re.compile(r"\s(M?\d{2})/(?:M?\d{2})\s")


def log(msg):
    print(f"[{datetime.now(timezone.utc):%H:%M:%S}Z] {msg}", flush=True)


def obs_time(now, day, hour, minute):
    """UTC observation time from a METAR's day-hour-minute: this month, or last month if that day is still ahead."""
    for back in (0, 1):
        month_start = (now.replace(day=1) - timedelta(days=28 * back)).replace(day=1)
        try:
            obs = month_start.replace(day=day, hour=hour, minute=minute, second=0, microsecond=0)
        except ValueError:
            continue
        if obs <= now + timedelta(minutes=5):
            return obs
    return None


def fetch_metar(session, now=None):
    """(raw METAR, whole-degree temperature or None, observation time in UTC or None)."""
    resp = session.get(URL, timeout=10)
    resp.raise_for_status()
    m = METAR_LINE.search(resp.text)
    if not m:
        raise ValueError("no METAR line on the page")
    raw = m.group(1).strip()
    t = TEMP.search(raw)
    temp = int(t.group(1).replace("M", "-")) if t else None
    return raw, temp, obs_time(now or datetime.now(timezone.utc), *map(int, m.group(2, 3, 4)))


def load_state():
    try:
        return json.loads(STATE_PATH.read_text())
    except (OSError, ValueError):
        return {"bought": {}}


def save_state(state):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2))


def find_token(day):
    """YES token of the "25°C or higher" bucket for a Mexico City date, or None."""
    data = fetch_tokens(CITY, day)
    if "error" in data:
        log(f"market lookup failed: {data['error']}")
        return None
    for b in data["buckets"]:
        if b["label"].startswith(BUCKET_PREFIX) and b["yes_token"]:
            return b["yes_token"]
    log(f"no {BUCKET_PREFIX} bucket in {data['slug']}")
    return None


def maybe_buy(raw, temp, obs, state, tokens):
    """Buy once per date if this METAR is from today (Mexico City) and shows THRESHOLD_C or more. Returns the result or None."""
    if temp is None or temp < THRESHOLD_C or obs is None:
        return None
    day = str(obs.astimezone(TZ).date())
    if day != str(datetime.now(TZ).date()) or day in state["bought"]:
        return None
    token = tokens.get(day)
    if not token:
        notify_background(f"⚠️ MMMX {temp}°C ({raw}) but no token for {day}: nothing bought")
        log(f"trigger for {day} but no token cached")
        return None
    state["bought"][day] = {"metar": raw, "temp": temp, "ts": time.time()}      # recorded first: a crash must not rebuy
    save_state(state)
    if LIVE:
        resp = auto_buyer.market_buy_fak(token, BET_USD)
        summary = (f"spent ${resp.get('making_amount')}, got {resp.get('taking_amount')} shares, order {resp.get('orderID')}"
                   if resp.get("success") else f"FAILED: {resp.get('errorMsg')}")
    else:
        resp, summary = {"success": None}, "dry run, no order placed"
    state["bought"][day]["result"] = summary
    save_state(state)
    notify_background(f"🌡️ MMMX {temp}°C ≥ {THRESHOLD_C} ({'LIVE' if LIVE else 'DRY RUN'})\n"
                      f"{raw}\nBuy ${BET_USD} {BUCKET_PREFIX} or higher YES: {summary}")
    log(f"buy attempt for {day}: {summary}")
    return resp


def main():
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    if LIVE:
        auto_buyer.get_client()         # built now so the first order does not pay for the login
    state, tokens, last_lookup = load_state(), {}, 0
    session = requests.Session()
    session.headers.update(HEADERS)
    last, fails = None, 0
    mode = "LIVE" if LIVE else "DRY RUN"
    log(f"mexico_metar_bot {mode}: ${BET_USD} on {BUCKET_PREFIX} or higher at >= {THRESHOLD_C} C")
    notify_background(f"🚀 Mexico METAR bot started ({mode}): ${BET_USD} on {BUCKET_PREFIX} or higher when MMMX reads >= {THRESHOLD_C}°C")

    while not stop.is_set():
        started = time.time()
        today = str(datetime.now(TZ).date())
        if today not in tokens and today not in state["bought"] and started - last_lookup >= TOKEN_RETRY:
            last_lookup = started
            token = find_token(datetime.now(TZ).date())
            if token:
                tokens[today] = token
                log(f"token cached for {today}")
        try:
            raw, temp, obs = fetch_metar(session)
            if fails:
                log(f"fetch ok again after {fails} failures")
            fails = 0
            if raw != last:
                last = raw
                log(f"{raw}  (temp {temp})" + ("  <-- trigger" if temp is not None and temp >= THRESHOLD_C else ""))
            maybe_buy(raw, temp, obs, state, tokens)
        except Exception as e:
            fails += 1
            log(f"fetch failed x{fails}: {type(e).__name__}: {e}")
            if fails == ALERT_FIRST or (fails > ALERT_FIRST and (fails - ALERT_FIRST) % ALERT_EVERY == 0):
                notify_background(f"⚠️ mexico_metar_bot: {fails} polls failed in a row ({type(e).__name__}: {e})")
        stop.wait(max(0, INTERVAL - (time.time() - started)))


if __name__ == "__main__":
    main()
