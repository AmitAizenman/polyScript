import pytest

import jump_bot
import turnaround_bot
from util import feature_flags as ff


@pytest.mark.parametrize("value,default,expected", [
    (None, True, True), (None, False, False), ("", True, True), ("  ", False, False),
    ("1", False, True), ("true", False, True), ("TRUE", False, True), ("yes", False, True), ("on", False, True),
    ("0", True, False), ("false", True, False), ("no", True, False), ("garbage", True, False),
])
def test_is_enabled(monkeypatch, value, default, expected):
    monkeypatch.delenv("X_FLAG", raising=False)
    if value is not None:
        monkeypatch.setenv("X_FLAG", value)
    assert ff.is_enabled("X_FLAG", default) is expected


def test_defaults_keep_current_behaviour(monkeypatch):
    monkeypatch.delenv(ff.TURNAROUND_BOT, raising=False)
    monkeypatch.delenv(ff.JUMP_BOT, raising=False)
    assert ff.is_enabled(ff.TURNAROUND_BOT, default=True)       # the existing bot keeps running
    assert not ff.is_enabled(ff.JUMP_BOT, default=False)        # the new one is opt-in


def test_disabled_turnaround_bot_idles_and_never_starts(monkeypatch):
    monkeypatch.setenv(ff.TURNAROUND_BOT, "0")
    idled = []
    monkeypatch.setattr(ff, "idle_until_stopped", lambda name, log=print: idled.append(name))
    monkeypatch.setattr(turnaround_bot, "setup_file_logging", lambda: pytest.fail("bot started"))
    turnaround_bot.main()
    assert idled == [ff.TURNAROUND_BOT]


def test_disabled_jump_bot_idles_and_never_polls(monkeypatch):
    monkeypatch.delenv(ff.JUMP_BOT, raising=False)
    idled = []
    monkeypatch.setattr(ff, "idle_until_stopped", lambda name, log=print: idled.append(name))
    monkeypatch.setattr(jump_bot, "Markets", lambda: pytest.fail("bot started"))
    jump_bot.main()
    assert idled == [ff.JUMP_BOT]
