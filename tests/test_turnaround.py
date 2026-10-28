from datetime import datetime, timezone
from decimal import Decimal
from unittest import mock

import pytest

import trade_log

import turnaround_bot as bot
import turnaround as t


def book(*prices):
    return [{"label": f"{20 + i}°C", "yes_price": p, "yes_token": f"tok{i}"} for i, p in enumerate(prices)]


@pytest.fixture(autouse=True)
def two_scans(request, monkeypatch):
    # the tracker tests below exercise the confirmation logic; the default is 0 (see test_no_scans_*)
    if "no_scans" not in request.node.name:
        monkeypatch.setattr(t, "CONFIRM_SCANS", 2)


def run(tracker, *snapshots):
    return [tracker.check("nyc", "2026-10-25", book(*s)) for s in snapshots]


# ── tracker ──
def test_first_scan_only_sets_baseline():
    assert run(t.LeaderTracker(), (0.2, 0.6, 0.1)) == [None]


def test_confirmed_turnaround_fires_after_two_holding_scans():
    out = run(t.LeaderTracker(),
              (0.2, 0.6, 0.1),      # baseline: leader 21°C
              (0.1, 0.3, 0.6),      # 22°C overtakes by 0.30 -> pending
              (0.1, 0.3, 0.6),      # scan 1
              (0.1, 0.3, 0.62))     # scan 2 -> fire
    assert out[:3] == [None, None, None]
    sig = out[3]
    assert sig["new_leader"] == "22°C" and sig["prev_leader"] == "21°C"
    assert sig["yes_token"] == "tok2" and sig["gap"] == pytest.approx(0.32)


def test_price_drop_cancels_pending():
    out = run(t.LeaderTracker(), (0.2, 0.6, 0.1), (0.1, 0.3, 0.6), (0.1, 0.3, 0.55), (0.1, 0.3, 0.6), (0.1, 0.3, 0.6))
    assert not any(out)


def test_small_gap_is_not_a_turnaround_and_keeps_old_leader():
    tr = t.LeaderTracker()
    out = run(tr, (0.2, 0.6, 0.1), (0.1, 0.5, 0.55), (0.1, 0.5, 0.55), (0.1, 0.5, 0.55))
    assert not any(out) and tr.data["nyc|2026-10-25"]["leader"] == "21°C"


def test_leader_changing_again_cancels_pending():
    out = run(t.LeaderTracker(), (0.2, 0.6, 0.1), (0.1, 0.3, 0.6), (0.7, 0.1, 0.1), (0.7, 0.1, 0.1))
    assert not any(out)


def test_one_signal_per_confirmation_not_every_scan():
    out = run(t.LeaderTracker(), (0.2, 0.6, 0.1), (0.1, 0.3, 0.6), (0.1, 0.3, 0.6), (0.1, 0.3, 0.6), (0.1, 0.3, 0.6))
    assert sum(1 for s in out if s) == 1


def test_no_scans_fires_on_first_sight():
    assert t.CONFIRM_SCANS == 0
    tr = t.LeaderTracker()
    out = run(tr, (0.2, 0.6, 0.1), (0.1, 0.3, 0.6), (0.1, 0.3, 0.6))
    assert out[0] is None and out[2] is None
    assert out[1]["new_leader"] == "22°C" and out[1]["prev_leader"] == "21°C"
    assert tr.data["nyc|2026-10-25"]["leader"] == "22°C"


def test_no_scans_still_requires_min_gap():
    assert not any(run(t.LeaderTracker(), (0.2, 0.6, 0.1), (0.1, 0.5, 0.55)))


# ── sell target ──
@pytest.mark.parametrize("avg,tick,expected", [
    ("0.60", "0.01", "0.66"),
    ("0.71", "0.01", "0.79"),       # 0.781 rounds UP
    ("0.714286", "0.001", "0.786"),
    ("0.90", "0.01", "0.99"),       # 0.99 is the highest reachable price
    ("0.91", "0.01", None),         # 1.001 -> unreachable
])
def test_sell_target(avg, tick, expected):
    assert t.sell_target(avg, tick) == (Decimal(expected) if expected else None)


# ── watch window ──
def test_window_uses_city_local_time():
    # Oct 25 2026 is after Israel's DST ends, so Tel Aviv is UTC+2
    before = datetime(2026, 10, 25, 14, 29, tzinfo=timezone.utc)   # 16:29 Asia/Jerusalem (UTC+2)
    after = datetime(2026, 10, 25, 14, 30, tzinfo=timezone.utc)    # 16:30
    assert not t.in_watch_window("tel-aviv", before) and t.in_watch_window("tel-aviv", after)
    assert t.in_watch_window("tokyo", before)                       # 23:29 in Tokyo
    assert not t.in_watch_window("los-angeles", after)              # morning there


# ── book_check ──
class L:
    def __init__(self, price, size):
        self.price, self.size = price, size


def test_book_check_ok_uses_best_ask_and_walks_depth():
    asks = [L("0.66", "100"), L("0.62", "4"), L("0.63", "20")]          # unordered on purpose
    c = t.book_check(asks, 5)
    assert c["ok"] and c["best_ask"] == Decimal("0.62") and c["cap"] == Decimal("0.65")
    assert c["depth"] == Decimal("0.62") * 4 + Decimal("0.63") * 20      # 0.66 is above the cap
    assert Decimal("0.62") < c["avg_price"] < Decimal("0.63") and c["shares"] * c["avg_price"] == Decimal("5")


def test_book_check_rejects_high_ask_even_if_gamma_looked_fine():
    c = t.book_check([L("0.93", "500")], 5)
    assert not c["ok"] and "above max" in c["reason"]


def test_book_check_rejects_thin_book():
    c = t.book_check([L("0.60", "3"), L("0.80", "500")], 5)            # only $1.80 within 0.63
    assert not c["ok"] and "thin book" in c["reason"]


def test_book_check_empty():
    assert not t.book_check([])["ok"]


# ── trade flow ──
SIG = {"city": "nyc", "date": "2026-10-25", "prev_leader": "21°C", "prev_pct": 0.6,
       "new_leader": "22°C", "new_pct": 0.62, "yes_token": "tokY", "runner_up": "21°C",
       "runner_up_pct": 0.3, "gap": 0.32}
KEY = "nyc|2026-10-25"


class Book:
    tick_size = Decimal("0.01")

    def __init__(self, *asks):
        self.asks = [L(p, s) for p, s in asks]


@pytest.fixture
def env(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(bot, "notify_sync", lambda m: sent.append(m))
    monkeypatch.setattr(bot, "get_book", lambda tok: Book(("0.62", "100")))
    monkeypatch.setattr(bot.time, "sleep", lambda s: None)
    monkeypatch.setattr(trade_log, "DATA_DIR", tmp_path)
    return sent


def rows(live):
    import csv
    return list(csv.DictReader(trade_log.log_path(live).open()))


def live_buyer(monkeypatch, spent="5", shares="8", sell_ok=True):
    monkeypatch.setattr(bot.constants, "LIVE_TRADING", True)
    buyer = mock.Mock()
    buyer.market_buy_fak.return_value = {"success": True, "status": "matched", "orderID": "0xbuy",
                                         "making_amount": spent, "taking_amount": shares}
    buyer.limit_sell.return_value = ({"success": True, "orderID": "0xsell"} if sell_ok
                                     else {"success": False, "errorMsg": "not enough balance"})
    monkeypatch.setattr(bot, "auto_buyer", buyer)
    return buyer


def test_dry_run_simulates_buy_from_live_book_and_places_nothing(env, monkeypatch):
    monkeypatch.setattr(bot.constants, "LIVE_TRADING", False)
    buyer = mock.Mock()
    monkeypatch.setattr(bot, "auto_buyer", buyer)
    state = {"trades": {}}
    bot.handle_signal(SIG, state, lambda: None)
    bot.handle_signal(SIG, state, lambda: None)                         # second signal: ignored
    tr = state["trades"][KEY]
    assert not buyer.method_calls and tr["bought"] and tr["dry_run"] and "DRY RUN" in env[0]
    assert [r["event"] for r in rows(False)] == ["BUY"] and rows(False)[0]["note"] == "simulated fill"
    assert Decimal(tr["shares"]) * Decimal(tr["avg_price"]) == Decimal("5")


def test_signal_skipped_when_live_book_is_bad(env, monkeypatch):
    live = live_buyer(monkeypatch)
    monkeypatch.setattr(bot, "get_book", lambda tok: Book(("0.95", "500")))     # Gamma said 0.62, book says 0.95
    bot.handle_signal(SIG, {"trades": {}}, lambda: None)
    assert not live.method_calls and "skipped" in env[0]
    monkeypatch.setattr(bot, "get_book", lambda tok: Book(("0.60", "2")))
    bot.handle_signal(SIG, {"trades": {}}, lambda: None)
    assert not live.method_calls and "thin book" in env[1]


def test_live_buy_uses_book_cap_then_rests_sell_and_logs_buy(env, monkeypatch):
    buyer = live_buyer(monkeypatch)
    state, saved = {"trades": {}}, []
    bot.handle_signal(SIG, state, lambda: saved.append(dict(state["trades"][KEY])))
    buyer.market_buy_fak.assert_called_once_with("tokY", 5.0, max_price=pytest.approx(0.65))   # best ask 0.62 + 0.03
    buyer.limit_sell.assert_called_once_with("tokY", pytest.approx(0.69), 8.0)                 # avg 0.625 * 1.10 -> 0.69
    tr = state["trades"][KEY]
    assert tr["bought"] and tr["sell_order"] == "0xsell" and tr["sell_status"] == "open" and tr["status"] == "open"
    assert saved and saved[0]["attempts"] == 1 and "bought" not in saved[0]                    # persisted BEFORE the order
    assert [r["event"] for r in rows(True)] == ["BUY"] and rows(True)[0]["order_id"] == "0xbuy"


def test_partial_buy_is_flagged_and_sold_for_the_real_amount(env, monkeypatch):
    buyer = live_buyer(monkeypatch, spent="3", shares="4.8")
    state = {"trades": {}}
    bot.handle_signal(SIG, state, lambda: None)
    assert any("PARTIAL BUY" in m for m in env)
    buyer.limit_sell.assert_called_once_with("tokY", pytest.approx(0.69), pytest.approx(4.8))
    assert state["trades"][KEY]["spent"] == "3"


def test_unfilled_buy_retries_up_to_max_attempts(env, monkeypatch):
    buyer = live_buyer(monkeypatch)
    buyer.market_buy_fak.return_value = {"success": False, "errorMsg": "fak_not_filled: x"}
    state = {"trades": {}}
    for _ in range(5):
        bot.handle_signal(SIG, state, lambda: None)
    assert buyer.market_buy_fak.call_count == bot.MAX_BUY_ATTEMPTS and not state["trades"][KEY].get("bought")


def test_sell_failure_is_reported_and_buy_not_repeated(env, monkeypatch):
    buyer = live_buyer(monkeypatch, sell_ok=False)
    state = {"trades": {}}
    bot.handle_signal(SIG, state, lambda: None)
    bot.handle_signal(SIG, state, lambda: None)
    assert buyer.market_buy_fak.call_count == 1 and buyer.limit_sell.call_count == bot.SELL_RETRIES
    assert any("sell at" in m and "failed" in m for m in env)


# ── partial sells, resolution, P&L ──
def open_trade(monkeypatch, env, shares="8", spent="5"):
    buyer = live_buyer(monkeypatch, spent=spent, shares=shares)
    state = {"trades": {}}
    bot.handle_signal(SIG, state, lambda: None)
    return buyer, state


class Order:
    def __init__(self, matched, original="8", price="0.69"):
        self.size_matched, self.original_size, self.price = Decimal(matched), Decimal(original), Decimal(price)


def test_partial_sell_keeps_order_alive_then_completes(env, monkeypatch):
    buyer, state = open_trade(monkeypatch, env)
    client = mock.Mock()
    monkeypatch.setattr(bot.auto_buyer, "get_client", lambda: client)
    client.get_order.return_value = Order("3")
    bot.check_sells(state)
    tr = state["trades"][KEY]
    assert tr["status"] == "open" and tr["sell_status"] == "open" and tr["sold_shares"] == "3"
    assert any("partial" in m and "5.00 still resting" in m for m in env)
    client.get_order.return_value = Order("8")
    bot.check_sells(state)
    assert tr["status"] == "closed" and Decimal(tr["proceeds"]) == Decimal("8") * Decimal("0.69")
    ev = [(r["event"], r["shares"]) for r in rows(True)]
    assert ev == [("BUY", "8"), ("SELL", "3"), ("SELL", "5"), ("CLOSED", "")]
    assert rows(True)[-1]["pnl"] == f"{Decimal('8') * Decimal('0.69') - 5:.4f}"      # +0.52


def test_unsold_remainder_settles_at_resolution_win_and_loss(env, monkeypatch):
    for outcome, expected in ((1.0, Decimal("3") * Decimal("0.69") + 5 * 1 - 5), (0.0, Decimal("3") * Decimal("0.69") - 5)):
        buyer, state = open_trade(monkeypatch, env)
        client = mock.Mock()
        client.get_order.return_value = Order("3")
        monkeypatch.setattr(bot.auto_buyer, "get_client", lambda: client)
        bot.check_sells(state)
        monkeypatch.setattr(bot, "fetch_resolution", lambda c, d, l, o=outcome: o)
        bot.check_resolutions(state)
        closed = rows(True)[-1]
        assert closed["event"] == "CLOSED" and Decimal(closed["pnl"]) == expected
        assert ("WIN" if outcome else "LOSS") in closed["note"] and "5.00 unsold" in closed["note"]
        trade_log.log_path(True).unlink()


def test_unresolved_market_stays_open(env, monkeypatch):
    _, state = open_trade(monkeypatch, env)
    monkeypatch.setattr(bot, "fetch_resolution", lambda *a: None)
    bot.check_resolutions(state)
    assert state["trades"][KEY]["status"] == "open"


def test_sell_order_gone_uses_wallet_holding_to_book_fills(env, monkeypatch):
    _, state = open_trade(monkeypatch, env)
    client = mock.Mock()
    client.get_order.side_effect = RuntimeError("not found")
    monkeypatch.setattr(bot.auto_buyer, "get_client", lambda: client)
    monkeypatch.setattr(bot, "holding", lambda tok: Decimal("0"))                  # everything sold in between polls
    bot.check_sells(state)                                                         # 1st miss: transient, nothing yet
    assert state["trades"][KEY]["status"] == "open"
    bot.check_sells(state)
    assert state["trades"][KEY]["status"] == "closed" and state["trades"][KEY]["sold_shares"] == "8"


def test_sell_order_gone_with_shares_still_held_waits_for_resolution(env, monkeypatch):
    _, state = open_trade(monkeypatch, env)
    client = mock.Mock()
    client.get_order.side_effect = RuntimeError("not found")
    monkeypatch.setattr(bot.auto_buyer, "get_client", lambda: client)
    monkeypatch.setattr(bot, "holding", lambda tok: Decimal("8"))
    bot.check_sells(state); bot.check_sells(state)
    assert state["trades"][KEY]["status"] == "open" and state["trades"][KEY]["sell_status"] == "gone"


def test_paper_sell_fills_when_price_reaches_target_and_logs_pnl(env, monkeypatch):
    monkeypatch.setattr(bot.constants, "LIVE_TRADING", False)
    state = {"trades": {}}
    bot.handle_signal(SIG, state, lambda: None)                                    # target 0.69
    bot.paper_sells(state, "nyc", "2026-10-25", [{"label": "22°C", "yes_price": 0.68}])
    assert state["trades"][KEY]["status"] == "open"
    bot.paper_sells(state, "nyc", "2026-10-25", [{"label": "22°C", "yes_price": 0.70}])
    assert state["trades"][KEY]["status"] == "closed"
    closed = rows(False)[-1]
    assert closed["event"] == "CLOSED" and Decimal(closed["pnl"]) > 0


def test_summary_reports_pnl(env, monkeypatch):
    _, state = open_trade(monkeypatch, env)
    client = mock.Mock()
    client.get_order.return_value = Order("8")
    monkeypatch.setattr(bot.auto_buyer, "get_client", lambda: client)
    bot.check_sells(state)
    out = trade_log.summary(True)
    assert "1 closed trades, 0 open" in out and "realized P&L $+0.52" in out and "1W/0L" in out


def test_console_output_is_persisted_to_the_rotating_log(monkeypatch, tmp_path):
    import io, logging, sys
    monkeypatch.setattr(bot, "LOG_PATH", tmp_path / "logs" / "bot.log")
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    bot.setup_file_logging()
    print("✅ Market buy OK! Order ID: 0xabc")                 # e.g. from auto_buyer, not from bot.log()
    bot.log("scanning")
    print("partial line without newline", end="")
    logging.getLogger("turnaround_bot.file").handlers[0].flush()
    text = (tmp_path / "logs" / "bot.log").read_text()
    assert "Market buy OK" in text and "scanning" in text and "without newline" not in text


# ── error alerts ──
@pytest.fixture
def alerts(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(bot, "notify_sync", lambda m: sent.append(m))
    monkeypatch.setattr(bot, "_last_alert", {})
    monkeypatch.setattr(bot, "_suppressed", {})
    monkeypatch.setattr(bot, "COOLDOWN_PATH", tmp_path / "cooldown.json")
    return sent


def boom():
    raise ValueError("bad thing")


def test_alert_has_type_message_and_location(alerts):
    try:
        boom()
    except ValueError as e:
        bot.alert_error("scan", e)
    assert len(alerts) == 1
    assert "🚨 scan" in alerts[0] and "ValueError: bad thing" in alerts[0] and "in boom" in alerts[0]


def test_alert_never_leaks_keys_or_tokens(alerts):
    key = "0x" + "ab" * 32
    token = "1234567890:AA" + "x" * 35        # fake, same shape as a bot token
    bot.alert_error("x", RuntimeError(f"failed with {key} and {token}"), detail=f"url=/bot{token}/send")
    assert key not in alerts[0] and token not in alerts[0] and alerts[0].count("<redacted>") == 3


def test_same_alert_is_rate_limited_then_reports_suppressed_count(alerts, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(bot.time, "time", lambda: now[0])
    for _ in range(5):
        bot.alert_error("scan", ValueError("x"))
    assert len(alerts) == 1
    bot.alert_error("other place", ValueError("y"))                      # different source: not limited
    assert len(alerts) == 2
    now[0] += bot.ALERT_COOLDOWN + 1
    bot.alert_error("scan", ValueError("x"))
    assert len(alerts) == 3 and "+4 similar alerts suppressed" in alerts[2]


def test_crash_alert_cooldown_survives_restarts(alerts, monkeypatch):
    bot.alert_error("FATAL", ValueError("x"), persist=True)
    monkeypatch.setattr(bot, "_last_alert", {})                          # new process after a docker restart
    bot.alert_error("FATAL", ValueError("x"), persist=True)
    assert len(alerts) == 1


def test_one_failing_city_does_not_stop_the_others(alerts, monkeypatch):
    monkeypatch.setattr(bot.constants, "LIVE_TRADING", False)
    monkeypatch.setattr(bot, "CITIES", ["tokyo", "seoul", "taipei"])
    monkeypatch.setattr(bot, "in_watch_window", lambda c: True)
    monkeypatch.setattr(bot, "fetch_tokens", lambda c: {"date": "2026-10-25", "buckets": book(0.2, 0.6)})
    monkeypatch.setattr(bot, "fetch_book_prices", lambda tokens: {})
    seen = []

    class Tracker:
        def check(self, city, date, buckets):
            seen.append(city)
            if city == "seoul":
                raise ValueError("broken")

    class Pool:
        def map(self, fn, items):
            return [fn(i) for i in items]

    bot.scan(Tracker(), {"trades": {}}, Pool())
    assert seen == ["tokyo", "seoul", "taipei"] and len(alerts) == 1 and "seoul" in alerts[0]


def test_fetch_failures_alert_once_when_many_cities_fail(alerts, monkeypatch):
    monkeypatch.setattr(bot, "CITIES", ["tokyo", "seoul", "taipei", "manila"])
    monkeypatch.setattr(bot, "in_watch_window", lambda c: True)
    monkeypatch.setattr(bot, "fetch_tokens", lambda c: {"error": "HTTP 503"})

    class Pool:
        def map(self, fn, items):
            return [fn(i) for i in items]

    for _ in range(3):
        bot.scan(None, {"trades": {}}, Pool())
    assert len(alerts) == 1 and "4/4 cities failed" in alerts[0] and "HTTP 503" in alerts[0]


def test_one_failing_loop_step_does_not_skip_the_others(alerts):
    ran = []
    bot.step("scan", boom)
    bot.step("checking market resolutions", lambda: ran.append("resolutions"))
    assert ran == ["resolutions"] and "🚨 scan" in alerts[0]


class SyncPool:
    def map(self, fn, items):
        return [fn(i) for i in items]


def test_scan_ranks_by_the_book_not_gamma(alerts, monkeypatch):
    monkeypatch.setattr(bot.constants, "LIVE_TRADING", False)
    monkeypatch.setattr(bot, "CITIES", ["tokyo"])
    monkeypatch.setattr(bot, "in_watch_window", lambda c: True)
    monkeypatch.setattr(bot, "fetch_tokens", lambda c: {"date": "2026-10-25", "buckets": book(0.42, 0.50, 0.30)})   # Gamma: tok1 leads
    monkeypatch.setattr(bot, "fetch_book_prices", lambda tokens: {"tok0": (0.90, 0.02), "tok1": (0.05, 0.02)})      # book: tok0 leads
    seen = []

    class Tracker:
        def check(self, city, date, buckets):
            seen.append({b["yes_token"]: (b["yes_price"], b["spread"]) for b in buckets})

    bot.scan(Tracker(), {"trades": {}}, SyncPool())
    assert seen == [{"tok0": (0.90, 0.02), "tok1": (0.05, 0.02), "tok2": (None, None)}]   # no book -> no price, never Gamma's


def test_scan_skips_when_the_books_cannot_be_read(alerts, monkeypatch):
    monkeypatch.setattr(bot, "CITIES", ["tokyo"])
    monkeypatch.setattr(bot, "in_watch_window", lambda c: True)
    monkeypatch.setattr(bot, "fetch_tokens", lambda c: {"date": "2026-10-25", "buckets": book(0.2, 0.6)})

    def boom(tokens):
        raise ValueError("books down")
    monkeypatch.setattr(bot, "fetch_book_prices", boom)

    bot.scan(None, {"trades": {}}, SyncPool())     # a tracker would crash on None: it must not be reached
    assert len(alerts) == 1 and "order books" in alerts[0]


def lv(*prices):
    return [{"price": str(p), "size": "10"} for p in prices]


def test_book_price_is_the_mid_and_the_spread():
    price, spread = t.book_price(lv(0.60), lv(0.64))
    assert price == pytest.approx(0.62) and spread == pytest.approx(0.04)


def test_book_price_keeps_the_mid_of_a_wide_but_real_spread():
    assert t.book_price(lv(0.71), lv(0.87))[0] == pytest.approx(0.79)          # istanbul, 16 cents wide


def test_book_price_ignores_an_empty_or_settled_book():
    assert t.book_price(lv(0.001), lv(0.999)) == (None, None)                  # 0.5 mid would look like a leader
    assert t.book_price([], lv(0.99)) == (None, None)


def test_book_price_without_asks_is_the_best_bid():
    assert t.book_price(lv(0.30, 0.25), [])[0] == pytest.approx(0.30)


def test_no_scans_signal_carries_the_leader_spread():
    tr = t.LeaderTracker()
    tr.check("nyc", "2026-10-25", book(0.6, 0.2))
    new = book(0.2, 0.8)
    new[1]["spread"] = 0.16
    assert tr.check("nyc", "2026-10-25", new)["spread"] == 0.16
