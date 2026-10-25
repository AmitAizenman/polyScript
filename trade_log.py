"""Append-only trade log + P&L summary. Every buy and sell is a row; a CLOSED row carries the
final P&L of a trade (all sold, or the market resolved).

Report:  python trade_log.py [live|dry]
"""
import csv
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

DATA_DIR = Path(__file__).parent / "data"
COLUMNS = ["ts", "city", "date", "bucket", "event", "shares", "price", "usd", "pnl", "order_id", "note"]


def log_path(live):
    return DATA_DIR / ("trades_live.csv" if live else "trades_dry.csv")


def log_event(live, city, date, bucket, event, shares="", price="", usd="", pnl="", order_id="", note=""):
    """event: BUY | SELL | CLOSED. For CLOSED, pnl is the whole trade's profit/loss in USD."""
    path = log_path(live)
    DATA_DIR.mkdir(exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(COLUMNS)
        w.writerow([datetime.now().isoformat(timespec="seconds"), city, date, bucket, event,
                    shares, price, usd, pnl, order_id, note])


def summary(live):
    path = log_path(live)
    if not path.exists():
        return "no trades logged yet"
    rows = list(csv.DictReader(path.open()))
    bought = sum(float(r["usd"]) for r in rows if r["event"] == "BUY")
    sold = sum(float(r["usd"]) for r in rows if r["event"] == "SELL")
    closed = [r for r in rows if r["event"] == "CLOSED"]
    pnl = sum(float(r["pnl"]) for r in closed)
    wins = sum(1 for r in closed if float(r["pnl"]) > 0)
    open_trades = len({(r["city"], r["date"]) for r in rows if r["event"] == "BUY"}) - len(closed)
    by_day = defaultdict(float)
    for r in closed:
        by_day[r["date"]] += float(r["pnl"])
    closed_keys = {(r["city"], r["date"]) for r in closed}
    closed_cost = sum(float(r["usd"]) for r in rows if r["event"] == "BUY" and (r["city"], r["date"]) in closed_keys)
    lines = [f"{'LIVE' if live else 'DRY RUN'}: {len(closed)} closed trades, {open_trades} open",
             f"bought ${bought:.2f} | sold ${sold:.2f} | realized P&L ${pnl:+.2f} "
             f"({wins}W/{len(closed) - wins}L" + (f", ROI {pnl / closed_cost:+.1%}" if closed_cost else "") + ")"]
    lines += [f"  {d}: ${v:+.2f}" for d, v in sorted(by_day.items())]
    return "\n".join(lines)


if __name__ == "__main__":
    print(summary(not (len(sys.argv) > 1 and sys.argv[1] == "dry")))
