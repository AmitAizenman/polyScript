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


def test_below_threshold_does_not_buy(monkeypatch):
    buy = mock.Mock()
    monkeypatch.setattr(bot.auto_buyer, "market_buy_fak", buy)
    assert bot.maybe_buy("MMMX ...", 24, obs_now(), {"bought": {}}, {str(TODAY): "tok"}) is None
    buy.assert_not_called()


def test_live_buys_once_per_day(monkeypatch):
    monkeypatch.setattr(bot, "LIVE", True)
    buy = mock.Mock(return_value={"success": True, "making_amount": "5", "taking_amount": "5.2", "orderID": "o1"})
    monkeypatch.setattr(bot.auto_buyer, "market_buy_fak", buy)
    state, tokens = {"bought": {}}, {str(TODAY): "tok"}
    assert bot.maybe_buy("MMMX ...", 25, obs_now(), state, tokens)["success"]
    buy.assert_called_once_with("tok", bot.BET_USD)
    assert bot.maybe_buy("MMMX ...", 26, obs_now(), state, tokens) is None
    assert buy.call_count == 1
    assert "o1" in state["bought"][str(TODAY)]["result"]


def test_dry_run_places_no_order(monkeypatch):
    monkeypatch.setattr(bot, "LIVE", False)
    buy = mock.Mock()
    monkeypatch.setattr(bot.auto_buyer, "market_buy_fak", buy)
    bot.maybe_buy("MMMX ...", 25, obs_now(), {"bought": {}}, {str(TODAY): "tok"})
    buy.assert_not_called()
    assert "dry run" in bot.notify_background.call_args[0][0]


def test_stale_metar_from_another_day_is_ignored(monkeypatch):
    monkeypatch.setattr(bot, "LIVE", True)
    buy = mock.Mock()
    monkeypatch.setattr(bot.auto_buyer, "market_buy_fak", buy)
    old = datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)
    assert bot.maybe_buy("MMMX ...", 30, old, {"bought": {}}, {str(TODAY): "tok"}) is None
    buy.assert_not_called()


def test_missing_token_alerts_and_buys_nothing(monkeypatch):
    monkeypatch.setattr(bot, "LIVE", True)
    buy = mock.Mock()
    monkeypatch.setattr(bot.auto_buyer, "market_buy_fak", buy)
    state = {"bought": {}}
    assert bot.maybe_buy("MMMX ...", 25, obs_now(), state, {}) is None
    buy.assert_not_called()
    assert state["bought"] == {}
    bot.notify_background.assert_called_once()
