"""Mexico City METAR sniper: when MMMX reports T C, buy $5 of NO on the exact "(T-1)°C" bucket of that day's market (if
T-1 >= MIN_BUCKET_C). The day's high is already above that bucket, so its NO wins. Only that one bucket, and never an
open-ended one ("27°C or higher", "18°C or below").

Polls the allmetsat.com MMMX page every second. The market's tokens are looked up ahead of time and the order client
is created at start, so a trigger only has to send the order. At most one buy per bucket per Mexico City date, remembered in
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
MIN_BUCKET_C = 24                  # lowest exact bucket we buy NO on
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


EXACT_BUCKET = re.compile(r"(-?\d+)°C")      # "25°C", not "26°C or higher" / "18°C or below"


def find_tokens(day):
    """{N: NO token} of the exact "N°C" buckets with N >= MIN_BUCKET_C for a Mexico City date (empty on failure)."""
    data = fetch_tokens(CITY, day)
    if "error" in data:
        log(f"market lookup failed: {data['error']}")
        return {}
    tokens = {}
    for b in data["buckets"]:
        m = EXACT_BUCKET.fullmatch(b["label"])
        if m and b["no_token"] and int(m.group(1)) >= MIN_BUCKET_C:
            tokens[int(m.group(1))] = b["no_token"]
    if not tokens:
        log(f"no exact bucket >= {MIN_BUCKET_C}°C in {data['slug']}")
    return tokens


def maybe_buy(raw, temp, obs, state, tokens):
    """Buy NO on the exact bucket one degree below this METAR's temperature, once per bucket and date, if the METAR is from today (Mexico City). Returns the results."""
    if temp is None or obs is None:
        return []
    day = str(obs.astimezone(TZ).date())
    if day != str(datetime.now(TZ).date()):
        return []
    day_tokens = tokens.get(day, {})
    n = temp - 1
    due = [n] if n >= MIN_BUCKET_C and f"{day}:{n}" not in state["bought"] else []
    if due and not day_tokens:
        notify_background(f"⚠️ MMMX {temp}°C ({raw}) but no tokens for {day}: nothing bought")
        log(f"METAR {temp} for {day} but no tokens cached")
        return []
    results = []
    for n in due:
        token = day_tokens.get(n)
        if not token:
            continue
        key = f"{day}:{n}"
        state["bought"][key] = {"metar": raw, "temp": temp, "ts": time.time()}      # recorded first: a crash must not rebuy
        save_state(state)
        if LIVE:
            resp = auto_buyer.market_buy_fak(token, BET_USD)
            summary = (f"spent ${resp.get('making_amount')}, got {resp.get('taking_amount')} shares, order {resp.get('orderID')}"
                       if resp.get("success") else f"FAILED: {resp.get('errorMsg')}")
        else:
            resp, summary = {"success": None}, "dry run, no order placed"
        state["bought"][key]["result"] = summary
        save_state(state)
        notify_background(f"🌡️ MMMX {temp}°C > {n} ({'LIVE' if LIVE else 'DRY RUN'})\n"
                          f"{raw}\nBuy ${BET_USD} {n}°C NO: {summary}")
        log(f"buy attempt for {key}: {summary}")
        results.append(resp)
    return results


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
    rule = f"${BET_USD} of NO on the exact bucket one degree below the METAR temperature (from {MIN_BUCKET_C}°C up)"
    log(f"mexico_metar_bot {mode}: {rule}")
    notify_background(f"🚀 Mexico METAR bot started ({mode}): {rule}")

    while not stop.is_set():
        started = time.time()
        today = str(datetime.now(TZ).date())
        if today not in tokens and started - last_lookup >= TOKEN_RETRY:
            last_lookup = started
            found = find_tokens(datetime.now(TZ).date())
            if found:
                tokens[today] = found
                log(f"tokens cached for {today}: buckets {sorted(found)}")
        try:
            raw, temp, obs = fetch_metar(session)
            if fails:
                log(f"fetch ok again after {fails} failures")
            fails = 0
            if raw != last:
                last = raw
                log(f"{raw}  (temp {temp})" + ("  <-- trigger" if temp is not None and temp > MIN_BUCKET_C else ""))
            maybe_buy(raw, temp, obs, state, tokens)
        except Exception as e:
            fails += 1
            log(f"fetch failed x{fails}: {type(e).__name__}: {e}")
            if fails == ALERT_FIRST or (fails > ALERT_FIRST and (fails - ALERT_FIRST) % ALERT_EVERY == 0):
                notify_background(f"⚠️ mexico_metar_bot: {fails} polls failed in a row ({type(e).__name__}: {e})")
        stop.wait(max(0, INTERVAL - (time.time() - started)))


if __name__ == "__main__":
    main()
