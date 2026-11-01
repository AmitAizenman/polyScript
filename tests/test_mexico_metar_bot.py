from datetime import datetime, timezone
from unittest import mock

import pytest

import mexico_metar_bot as bot

TODAY = datetime.now(bot.TZ).date()


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(bot, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(bot, "notify_background", mock.Mock())


def obs_now():
    return datetime.now(timezone.utc)


def test_obs_time_rolls_back_to_last_month():
    now = datetime(2026, 11, 1, 0, 10, tzinfo=timezone.utc)
    assert bot.obs_time(now, 31, 23, 50) == datetime(2026, 10, 31, 23, 50, tzinfo=timezone.utc)
    assert bot.obs_time(now, 1, 0, 0) == datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)


TOKENS = {str(TODAY): {n: f"no{n}" for n in range(24, 29)}}      # exact buckets 24..28


def live_buy(monkeypatch):
    monkeypatch.setattr(bot, "LIVE", True)
    buy = mock.Mock(return_value={"success": True, "making_amount": "5", "taking_amount": "5.2", "orderID": "o1"})
    monkeypatch.setattr(bot.auto_buyer, "market_buy_fak", buy)
    return buy


def bought(buy):
    return [c.args[0] for c in buy.call_args_list]


def test_reading_at_or_below_lowest_bucket_buys_nothing(monkeypatch):
    buy = live_buy(monkeypatch)
    assert bot.maybe_buy("MMMX ...", 24, obs_now(), {"bought": {}}, TOKENS) == []
    buy.assert_not_called()


def test_buys_no_on_the_bucket_one_below_the_reading_only(monkeypatch):
    buy = live_buy(monkeypatch)
    state = {"bought": {}}
    assert len(bot.maybe_buy("MMMX ...", 27, obs_now(), state, TOKENS)) == 1
    buy.assert_called_once_with("no26", bot.BET_USD)                 # not 24/25 (lower), not 27 (a high of 27 still wins it)
    assert "o1" in state["bought"][f"{TODAY}:26"]["result"]


def test_each_bucket_is_bought_once_per_day(monkeypatch):
    buy = live_buy(monkeypatch)
    state = {"bought": {}}
    for temp in (25, 26, 26, 25, 27):                                # repeats and a drop back buy nothing new
        bot.maybe_buy("MMMX ...", temp, obs_now(), state, TOKENS)
    assert bought(buy) == ["no24", "no25", "no26"]


def test_dry_run_places_no_order(monkeypatch):
    monkeypatch.setattr(bot, "LIVE", False)
    buy = mock.Mock()
    monkeypatch.setattr(bot.auto_buyer, "market_buy_fak", buy)
    bot.maybe_buy("MMMX ...", 25, obs_now(), {"bought": {}}, TOKENS)
    buy.assert_not_called()
    assert "dry run" in bot.notify_background.call_args[0][0]


def test_stale_metar_from_another_day_is_ignored(monkeypatch):
    buy = live_buy(monkeypatch)
    old = datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)
    assert bot.maybe_buy("MMMX ...", 30, old, {"bought": {}}, TOKENS) == []
    buy.assert_not_called()


def test_missing_tokens_alert_and_buy_nothing(monkeypatch):
    buy = live_buy(monkeypatch)
    state = {"bought": {}}
    assert bot.maybe_buy("MMMX ...", 26, obs_now(), state, {}) == []
    buy.assert_not_called()
    assert state["bought"] == {}
    bot.notify_background.assert_called_once()


def test_find_tokens_takes_exact_buckets_only(monkeypatch):
    labels = ["18°C or below", "23°C", "24°C", "25°C", "26°C", "27°C or higher"]
    buckets = [{"label": l, "yes_token": f"y{l}", "no_token": f"n{l}"} for l in labels]
    monkeypatch.setattr(bot, "fetch_tokens", lambda city, day: {"slug": "s", "buckets": buckets})
    assert bot.find_tokens(TODAY) == {24: "n24°C", 25: "n25°C", 26: "n26°C"}
