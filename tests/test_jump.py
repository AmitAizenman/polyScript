from decimal import Decimal

import jump


def feed(det, series, token="t"):
    return [det.update(token, ts, mid) for ts, mid in series]


def test_mid_of():
    assert jump.mid_of([(0.002, 5)], [(0.028, 5)]) == 0.015
    assert jump.mid_of([], [(0.3, 1)]) == 0.3
    assert jump.mid_of([], []) is None


def test_munich_style_jump_fires_once():
    det = jump.JumpDetector()
    out = feed(det, [(0, 0.015), (1, 0.015), (10, 0.79), (11, 0.80)])
    assert out[2] == {"from": 0.015, "to": 0.79, "secs": 10}
    assert out[3] is None and out[:2] == [None, None]


def test_slow_rise_is_not_a_jump():
    det = jump.JumpDetector()
    assert not any(feed(det, [(0, 0.05), (20, 0.3), (40, 0.6), (60, 0.8)]))


def test_low_point_older_than_window_is_forgotten():
    det = jump.JumpDetector()
    assert not any(feed(det, [(0, 0.02), (35, 0.6)]))


def test_never_a_long_shot_is_not_a_jump():
    det = jump.JumpDetector()
    assert not any(feed(det, [(0, 0.35), (5, 0.8)]))


def test_plan_buy_refuses_munich_book():
    plan = jump.plan_buy([(0.96, 1.83), (0.97, 10), (0.98, 80)])
    assert not plan["ok"] and "above max" in plan["reason"]


def test_plan_buy_walks_the_book_below_the_cap():
    plan = jump.plan_buy([(0.95, 100), (0.90, 3), (0.92, 100)])
    assert plan["ok"]
    assert plan["best_ask"] == Decimal("0.90")
    assert plan["avg_price"] < Decimal("0.93")      # never touches the 0.95 level
    assert plan["shares"] * plan["avg_price"] == Decimal("5")


def test_plan_buy_thin_book():
    plan = jump.plan_buy([(0.90, 2)])
    assert not plan["ok"] and "thin" in plan["reason"]


def test_plan_buy_no_asks():
    assert not jump.plan_buy([])["ok"]


def test_jump_cities_are_known_cities():
    import jump_bot
    from util.cities import CITIES, CITY_TIMEZONES
    assert jump_bot.JUMP_CITIES == ["madrid", "seattle", "munich"]
    assert all(c in CITIES and c in CITY_TIMEZONES for c in jump_bot.JUMP_CITIES)
