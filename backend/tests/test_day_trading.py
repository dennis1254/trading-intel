"""Day-trading stop and take-profit limits (a setting on every strategy)."""
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from app.analysis.mtf import MTFResult
from app.engine import setups
from app.engine.risk import RiskConfig
from app.engine.strategies import (BASE_PARAMS, BUILTIN, CustomStrategy, StrategySet, day_limits, duplicate_builtin)
from app.instruments import get

ENTRY, ATR = 1.1000, 0.0010


def ctx():
    mtf = MTFResult(indicators={tf: {"atr": ATR * k} for tf, k in (("M15", .5), ("H1", 1), ("H4", 2))}, bias="bullish")
    return setups.Context(get("EURUSD"), mtf, [], ENTRY, 0.00001, datetime(2026, 12, 14, 10, tzinfo=timezone.utc),
                          "London", 1.0, None, None, RiskConfig())


def make(sign=1, stop_atr=4.0, rs=(), tf="M15", **kw):
    """A setup whose stop is stop_atr H1 ATRs away, with targets at rs times that distance."""
    risk = stop_atr * ATR
    s = setups.Setup("EURUSD", "BUY" if sign > 0 else "SELL", "x", "market", "actionable", ENTRY, (ENTRY, ENTRY),
                     ENTRY - sign * risk, [ENTRY + sign * r * risk for r in rs], ["level"] * len(rs), tf, ENTRY)
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def run(monkeypatch, key, setup, params=None, custom=None):
    monkeypatch.setitem(setups.BUILDERS, key, lambda c, d, f, p=None: setup if d == setup.direction else None)
    active = StrategySet([], [custom]) if custom else StrategySet([key], builtin_params={key: params} if params else {})
    return setups.generate(ctx(), {}, active)[0]


@pytest.mark.parametrize("sign", [1, -1])
def test_wide_stop_and_far_targets_come_in(monkeypatch, sign):
    s = run(monkeypatch, "h4_trend_choch", make(sign, 4, (2, 5, 9)))
    if sign < 0:
        assert s.direction == "SELL"
    assert abs(s.entry - s.stop) == pytest.approx(1.5 * ATR)
    assert s.rr == [2, 3, 4] and "Day-trading stop" in s.technical[-1]


def test_small_stop_and_near_targets_are_left_alone(monkeypatch):
    s = run(monkeypatch, "h4_trend_choch", make(1, 1, (2, 2.6, 3.2)))
    assert abs(s.entry - s.stop) == pytest.approx(ATR) and s.rr == [2, 2.6, 3.2] and s.target_sources == ["level"] * 3


def test_single_target_is_capped_at_the_limit_and_never_under_the_minimum(monkeypatch):
    assert run(monkeypatch, "mmxm_continuation", make(1, 1, (6, 6, 6), min_rr=1.5)).rr == [3, 3, 3]
    s = run(monkeypatch, "mmxm_continuation", make(1, 1, (6, 6, 6), min_rr=1.5), {"day_target_r": 1.0})
    assert s.rr == [1.5] * 3 and s.rejected_reason is None


def test_off_or_zero_changes_nothing(monkeypatch):
    for p in ({"day_trading": False}, {"day_stop_atr": 0, "day_target_r": 0}):
        s = run(monkeypatch, "h4_trend_choch", make(1, 4, (2, 5, 9)), p)
        assert abs(s.entry - s.stop) == pytest.approx(4 * ATR) and s.rr == [2, 5, 9]


def test_swing_entries_use_their_own_timeframe(monkeypatch):
    assert abs(ENTRY - run(monkeypatch, "mtf_alignment", make(tf="H4")).stop) == pytest.approx(3 * ATR)
    # Trend pullback's timeframe is its zone's, not its entry's.
    assert abs(ENTRY - run(monkeypatch, "zone_pullback", make(tf="H4", zone_tf="H4")).stop) == pytest.approx(1.5 * ATR)


def test_break_even_keeps_its_share_of_the_way(monkeypatch):
    s = run(monkeypatch, "news_shock_retest", make(1, 3, (2.5,) * 3, be_r=1.25), {"day_trading": True})
    assert s.rr == [3, 3, 3] and s.be_r == pytest.approx(1.5)


def test_every_builtin_has_the_setting_and_news_shock_starts_off(monkeypatch):
    for key in BUILTIN:
        d = BASE_PARAMS[key]().model_dump()
        assert {"day_trading", "day_stop_atr", "day_target_r"} <= set(d)
        assert day_limits(key, None) == day_limits(key, d) == ((0, 0) if key == "news_shock_retest" else (1.5, 3))
    s = run(monkeypatch, "news_shock_retest", make(1, 3, (2.5,) * 3, be_r=1.25))
    assert abs(s.entry - s.stop) == pytest.approx(3 * ATR) and s.rr == [2.5] * 3 and s.be_r == 1.25


def test_copy_keeps_your_own_fixed_target(monkeypatch):
    d = duplicate_builtin("h4_trend_choch", "My copy") | {"targets": {"type": "fixed_rr", "rr": 5}, "direction": "buy"}
    s = run(monkeypatch, "h4_trend_choch", make(), custom=CustomStrategy.model_validate(d))
    assert abs(s.entry - s.stop) == pytest.approx(1.5 * ATR) and s.rr == [5, 5, 5]


def test_strategy_built_from_conditions():
    base = {"name": "Mine", "direction": "buy", "conditions": [{"type": "session", "in": ["London"]}],
            "entry": {"type": "market"}, "stop": {"type": "atr", "multiple": 4}}
    c = ctx()
    def go(**kw):
        return setups.generate(c, {}, StrategySet([], [CustomStrategy.model_validate(base | kw)]))[0]
    assert abs(ENTRY - go().stop) == pytest.approx(4 * ATR)             # off unless you switch it on
    assert abs(ENTRY - go(day_sizes={"day_trading": True}).stop) == pytest.approx(1.5 * ATR)
    with pytest.raises(ValidationError):
        go(day_sizes={"day_stop_atr": -1})


def test_a_take_profit_offset_does_not_reject_a_limited_target(monkeypatch):
    d = duplicate_builtin("h4_trend_choch", "My copy") | {"offsets": {"tp_pips": 1}, "direction": "buy"}
    s = run(monkeypatch, "h4_trend_choch", make(1, 1, (5, 6, 7)), custom=CustomStrategy.model_validate(d))
    assert s.rejected_reason is None and s.rr == [1.9, 2.9, 3.9]
