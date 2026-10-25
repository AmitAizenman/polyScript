"""Polymarket weather market -> bucket/token-id resolution via the Gamma API."""
import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import requests

from util.cities import CITY_TIMEZONES

GAMMA_API = "https://gamma-api.polymarket.com/events"

MONTHS = ["", "january", "february", "march", "april", "may", "june",
          "july", "august", "september", "october", "november", "december"]

_FALLBACK_TZ = "America/Chicago"


def build_slug(city: str, target_date: date, kind: str = "highest") -> str:
    """kind: "highest" or "lowest"."""
    return (
        f"{kind}-temperature-in-{city}-on-"
        f"{MONTHS[target_date.month]}-{target_date.day}-{target_date.year}"
    )


def today_for_city(city: str) -> date:
    return datetime.now(ZoneInfo(CITY_TIMEZONES.get(city, _FALLBACK_TZ))).date()


def _json_list(raw):
    return json.loads(raw) if isinstance(raw, str) else (raw or [])


def fetch_tokens(city: str, day: date | str | None = None, kind: str = "highest") -> dict:
    """
    Return all buckets of a city's daily temperature market with YES/NO token IDs.

    Args:
        city: market slug, e.g. "nyc", "paris", "hong-kong"
        day:  date or ISO string; defaults to today in the city's timezone
        kind: "highest" or "lowest"

    Returns:
        {"slug": ..., "date": "YYYY-MM-DD",
         "buckets": [{"label", "yes_price", "yes_token", "no_token"}, ...]}
        or {"error": "<reason>"} on failure.
    """
    if day is None:
        day = today_for_city(city)
    elif isinstance(day, str):
        day = date.fromisoformat(day)

    market_slug = build_slug(city, day, kind)

    try:
        resp = requests.get(GAMMA_API, params={"slug": market_slug}, timeout=10)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        return {"error": str(e)}

    if not data:
        return {"error": f"no event found for slug={market_slug}"}

    evt = data[0] if isinstance(data, list) else data
    buckets = []
    for m in evt.get("markets", []):
        prices = _json_list(m.get("outcomePrices"))
        tokens = [str(t) for t in _json_list(m.get("clobTokenIds"))]
        buckets.append({
            "label": m.get("groupItemTitle", ""),
            "yes_price": float(prices[0]) if prices else None,
            "yes_token": tokens[0] if len(tokens) > 0 else None,
            "no_token": tokens[1] if len(tokens) > 1 else None,
        })

    return {"slug": market_slug, "date": str(day), "buckets": buckets}


def fetch_resolution(city: str, day: date | str, label: str, kind: str = "highest"):
    """Final outcome of one bucket's YES: 1.0 (won), 0.0 (lost), or None if not resolved yet."""
    if isinstance(day, str):
        day = date.fromisoformat(day)
    try:
        resp = requests.get(GAMMA_API, params={"slug": build_slug(city, day, kind)}, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        evt = data[0] if isinstance(data, list) else data
    except Exception:
        return None
    for m in evt.get("markets", []):
        if m.get("groupItemTitle") == label and m.get("closed") and m.get("umaResolutionStatus") == "resolved":
            prices = _json_list(m.get("outcomePrices"))
            if prices and float(prices[0]) in (0.0, 1.0):
                return float(prices[0])
    return None
