# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A bot for Polymarket's daily temperature markets ("Highest temperature in <city> on <date>"). Strategy: from 16:30 city-local time, watch for a *turnaround* (a different bucket takes the lead), buy $5 of the new leader's YES, then rest a limit sell at +10%. It runs in **dry-run (paper) mode unless `LIVE_TRADING=1`**. The strategy and its definitions come from the older repo at `~/Desktop/PolyKesef` (`bots/weather_turnaround_buyer.py`), which is a useful reference but not part of this project.

## Commands

The shell aliases `python`/`pip` to Homebrew's Python (externally managed), so always use the venv binaries.

```bash
.venv/bin/pip install -r requirements.txt
.venv/bin/python turnaround_bot.py                         # run the bot (dry run by default)
.venv/bin/python -m pytest tests -q                        # all tests
.venv/bin/python -m pytest tests/test_turnaround.py::test_book_check_rejects_thin_book -q   # one test
.venv/bin/python trade_log.py dry                          # P&L report (or `live`)
.venv/bin/python -m util.telegram_notifier "hello"         # send a test Telegram message
```

There is no linter or formatter configured.

## Architecture

- `turnaround.py` — the strategy rules, pure functions/classes with no I/O: `LeaderTracker` (turnaround detection: new leader, gap >= 10 points over the runner-up, held for 2 scans), `book_check` (decides from the **live order book**), `sell_target`, the 16:30 watch window. All tunables are constants at the top.
- `turnaround_bot.py` — the runtime loop around it. `scan` fetches every city past 16:30 local time (in parallel) → `LeaderTracker.check` → `handle_signal` (book check → `record_buy` → `place_sell`). Each loop iteration also runs `check_sells` (live only), `paper_sells` (dry run only) and `check_resolutions`. Each part runs inside `step()` so one failure doesn't stop the rest, and `alert_error` sends rate-limited Telegram alerts.
- `util/auto_buyer.py` — the four order functions (`market_buy_fak`, `limit_buy`, `market_sell_fak`, `limit_sell`) on top of `polymarket-client`'s `SecureClient`. Each returns `{"success", "orderID", "status", "making_amount", "taking_amount", "errorMsg"}` and sends its own Telegram message via `_finish`.
- `util/token_getter.py` — Gamma API: `fetch_tokens` (buckets + YES/NO token ids for a city's *local* date) and `fetch_resolution` (1.0 / 0.0 / None once the market is resolved).
- `trade_log.py` — append-only CSV (`data/trades_{live,dry}.csv`); `BUY`/`SELL` rows per fill and a `CLOSED` row carrying the trade's final P&L.
- `util/cities.py` — `CITIES`, `CITY_UNITS`, `CITY_TIMEZONES` must stay consistent; a new city needs an entry in all three.
- State lives in `data/` (`state_{live,dry}.json`, trade CSVs, `logs/bot.log`). Live and dry run use separate state files on purpose.

## Things that are easy to get wrong

- `auto_buyer.py` functions place **real orders regardless of `LIVE_TRADING`**. Only `turnaround_bot.py` honors dry run.
- Gamma prices (`outcomePrices`) lag the real book (e.g. 0.52 vs a 0.59 best ask). Turnaround *detection* uses Gamma; buy decisions and the price cap use the live book (`book_check`).
- `making_amount`/`taking_amount`: for a BUY they are USD spent / shares received; for a SELL they are shares sold / USD received. A resting limit order reports 0/0 until it fills.
- FAK orders can partially fill and still return `success: True`; compare amounts. Orders below the market's minimum size (`book.min_order_size`, 5 shares on these markets) are rejected, so a position under that can't be sold. The SDK raises `RequestRejectedError` on rejection; the order functions catch exceptions and return an error dict.
- The SDK's `get_order` only returns *open* orders, so a closed sell is inferred from the wallet's holdings (`holding()`), not from the order.
- Float math bit us once: use `Decimal` (see `truncate`) for prices and sizes.
- Empty env values (`HOST=`) must fall back to defaults; `constants.py` uses `os.getenv(...) or default` for that reason.
- Polymarket geoblocks by **IP country**. The Netherlands is blocked; the VM in Zurich passes. Check any new host with `curl https://polymarket.com/api/geoblock` before trading from it.
- Winning shares are not auto-redeemed; that is manual on Polymarket.

## Secrets

`.env` (gitignored) holds a live wallet key and the Telegram bot token. Never print or echo its values (mask them when inspecting), and use obviously fake values in tests.

## Deploy

Merging a PR into `main` runs `.github/workflows/deploy.yml`: tests → build image → Artifact Registry → swap the container on the GCP VM `polyscript-bot` (zone `europe-west6-a`) over IAP SSH using Workload Identity. Secrets live only in `/opt/polyscript/.env` on the VM; `/opt/polyscript/data` is a mounted volume, so state, trade CSVs and logs survive deploys. The bot handles SIGTERM by finishing its current cycle. One-time setup, rollback and log commands are in `docs/DEPLOY.md`.
