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

- `turnaround.py` — the strategy rules, pure functions/classes with no I/O: `LeaderTracker` (turnaround detection on the live-book mid from `book_price`: new leader, gap >= 10 points over the runner-up, held for `CONFIRM_SCANS` scans, currently 0 = fire at once), `book_check` (decides from the **live order book**), `sell_target`, the 16:30 watch window. All tunables are constants at the top.
- `turnaround_bot.py` — the runtime loop around it. `scan` fetches every city past 16:30 local time (in parallel), then one batched `/books` for all their YES tokens (`fetch_book_prices`; if that fails the scan is skipped and alerted, never falling back to Gamma) → `LeaderTracker.check` → `handle_signal` (book check → `record_buy` → `place_sell`). Each loop iteration also runs `check_sells` (live only), `paper_sells` (dry run only) and `check_resolutions`. Each part runs inside `step()` so one failure doesn't stop the rest, and `alert_error` sends rate-limited Telegram alerts.
- `util/auto_buyer.py` — the four order functions (`market_buy_fak`, `limit_buy`, `market_sell_fak`, `limit_sell`) on top of `polymarket-client`'s `SecureClient`. Each returns `{"success", "orderID", "status", "making_amount", "taking_amount", "errorMsg"}` and sends its own Telegram message via `_finish`.
- `util/token_getter.py` — Gamma API: `fetch_tokens` (buckets + YES/NO token ids for a city's *local* date) and `fetch_resolution` (1.0 / 0.0 / None once the market is resolved).
- `trade_log.py` — append-only CSV (`data/trades_{live,dry}.csv`); `BUY`/`SELL` rows per fill and a `CLOSED` row carrying the trade's final P&L.
- `util/cities.py` — `CITIES`, `CITY_UNITS`, `CITY_TIMEZONES` must stay consistent; a new city needs an entry in all three.
- State lives in `data/` (`state_{live,dry}.json`, trade CSVs, `logs/bot.log`). Live and dry run use separate state files on purpose.

## Things that are easy to get wrong

- `auto_buyer.py` functions place **real orders regardless of `LIVE_TRADING`**. Only `turnaround_bot.py` honors dry run.
- Gamma prices (`outcomePrices`) lag the real book (e.g. 0.52 vs a 0.59 best ask). Gamma is only used for bucket labels and token ids; turnaround detection ranks buckets by the live book mid (`book_price`; empty/settled books wider than `MAX_BOOK_SPREAD` get no price), and buy decisions and the price cap use the book too (`book_check`). Polymarket's own page shows the mid at tight spreads but the last trade above ~0.10, so a thin leader can read lower there (Istanbul: mid 0.79, page 71%); the alert flags leaders with spread > `WIDE_SPREAD`.
- `making_amount`/`taking_amount`: for a BUY they are USD spent / shares received; for a SELL they are shares sold / USD received. A resting limit order reports 0/0 until it fills.
- FAK orders can partially fill and still return `success: True`; compare amounts. Orders below the market's minimum size (`book.min_order_size`, 5 shares on these markets) are rejected, so a position under that can't be sold. The SDK raises `RequestRejectedError` on rejection; the order functions catch exceptions and return an error dict.
- The SDK's `get_order` only returns *open* orders, so a closed sell is inferred from the wallet's holdings (`holding()`), not from the order.
- Float math bit us once: use `Decimal` (see `truncate`) for prices and sizes.
- Empty env values (`HOST=`) must fall back to defaults; `constants.py` uses `os.getenv(...) or default` for that reason.
- Polymarket geoblocks by **IP country**. The Netherlands is blocked; the VM in Zurich passes. Check any new host with `curl https://polymarket.com/api/geoblock` before trading from it.
- Winning shares are not auto-redeemed; that is manual on Polymarket.

## Secrets

`.env` (gitignored) holds a live wallet key and the Telegram bot token. Never print or echo its values (mask them when inspecting), and use obviously fake values in tests.

## Infrastructure (as built, 2026-10-25)

**Deploy flow.** Merging a PR into `main` runs `.github/workflows/deploy.yml`: tests → build image → Artifact Registry → swap the container on the VM over IAP SSH, authenticated with Workload Identity (no stored GCP key). The bot handles SIGTERM by finishing its current cycle. `docs/DEPLOY.md` has the generic one-time setup, rollback and log commands.

**GCP** (a separate Google account/project named "polyScripts"; `gcloud auth list` may show the wrong account active, so run `gcloud projects list` to confirm you can see it, and pass `--project=<id>` instead of changing the config; the id is in `gh variable list --repo AmitAizenman/polyScript`):
- VM `polyscript-bot`: e2-micro (1 GB), Debian 12, zone `europe-west6-a` (Zurich), Docker installed, container `polyscript`. Docker needs `sudo`.
- Secrets only in `/opt/polyscript/.env` on the VM (root, mode 600); `/opt/polyscript/data` is the mounted volume (state, trade CSVs, `logs/bot.log`) and must not be deleted on redeploy.
- Artifact Registry repo `polyscript` (europe-west4); deployer service account `polyscript-deployer`; Workload Identity pool `github-pool` / provider `github-provider`, restricted to two repos: `AmitAizenman/polyScript` (may impersonate `polyscript-deployer`) and `AmitAizenman/polyScripts-research` (may impersonate only `research-deployer`).
- Firewall: `allow-iap-ssh` exists. The default `default-allow-ssh` and `default-allow-rdp` rules are still open to `0.0.0.0/0` and should be deleted (IAP SSH works).
- Connect: `gcloud compute ssh polyscript-bot --zone=europe-west6-a --project=<id> --tunnel-through-iap`. Bot log: `sudo tail -f /opt/polyscript/data/logs/bot.log` (quiet is normal: it only logs events). Container: `sudo docker ps`, `sudo docker logs polyscript`.
- Why Zurich: Polymarket's origin is AWS London. Measured median `/book` latency from europe-west6 32 ms, europe-southwest1 40, europe-north2 46, europe-north1 48 (all passed the geoblock check); europe-west4 (Netherlands) is reported `blocked: true`. Cost is about $10-12/month.

**GitHub:** repo `AmitAizenman/polyScript`. The workflow reads repository *variables* (not secrets): `GCP_PROJECT_ID`, `GCP_WIF_PROVIDER`, `GCP_SERVICE_ACCOUNT`, `GCP_VM_NAME`, `GCP_ZONE`. `gh` is logged in as the repo owner. Changing the VM means updating `GCP_VM_NAME`/`GCP_ZONE`.

**Telegram:** bot `@polyScriptBot`. Env vars `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_IDS` (comma-separated) in both the local `.env` and the VM's `.env`; with either empty, notifications are silently disabled. A new chat id appears in `https://api.telegram.org/bot<token>/getUpdates` after messaging the bot. Messages: start-up, every order (from `auto_buyer._finish`), the turnaround plan, each sell fill, trade closed with P&L, skips, and 🚨 error alerts (`alert_error`: rate-limited per source, secrets redacted, crash cooldown persisted in `data/alert_cooldown.json`).

**Research side (separate repo `AmitAizenman/polyScripts-research`, private; local clone `~/Desktop/polyScripts-research`, PyCharm project `polyScriptResearch`).** It holds a copy of `turnaround.py`, `util/cities.py` and `util/token_getter.py` (see its `SYNCED_FROM.md`): re-copy them there when the strategy changes, or backtests test old rules. `auto_buyer.py` and anything touching the wallet key are deliberately not copied.
- VM `polyscript-research`: e2-small (2 GB), 20 GB disk, Debian 12, same zone, no service account and no secrets, **OS Login on** (the bot VM does not use it). The SSH user is your Google identity, e.g. `aizenmanirit_gmail_com`.
- `collect_books.py` runs there as the systemd service `polyscripts-collector` (user `collector`, code in `/opt/collector`, `Restart=always`). It polls the batched CLOB `/books` every 5 s for every city's YES tokens and saves top-3 buckets plus the leader's neighbours with 5 levels per side (a row only when the book changed) and a best bid/ask row for the rest every 60 s. Output is hourly JSONL under `/opt/collector/data/books/YYYY-MM-DD/HH.jsonl`, gzipped to `.jsonl.gz` once the hour is over (a restart appends a gzip member, so read all `.gz` files plus the live `.jsonl`). It reloads a city's market when its local date changes and stops cleanly on SIGTERM. About 250 MB/day raw, 35 MB gzipped. Logs: `sudo journalctl -u polyscripts-collector`.
- Deploy: merging a PR into the research repo's `main` runs its `deploy-research.yml` (scp + restart over IAP) as `research-deployer`, which only has rights on the research VM: instance admin, an IAP tunnel grant set per VM through the IAP API (not project-wide), and a custom read-only role `compute.projects.get`. **Never reuse `polyscript-deployer` there:** it can SSH into the bot VM that holds the wallet key. IAM changes take a few minutes to propagate (a first deploy fails with `4033 not authorized` until then).
- Polymarket has no historical order book, only live books and price history; hence this collector.

**Known gaps:** nothing redeems winning shares; no heartbeat (a dead VM or OOM kill sends no alert); the order message for a *resting* limit sell reads like a fill ("sold 0 shares for $0"); the bot has only run in dry-run mode so far (`LIVE_TRADING=0` on the VM); the collector's top-3 ranking ties at ~0.001 in settled markets, so it saves worthless buckets (needs a minimum-mid floor).
