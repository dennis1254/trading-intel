"""Overbought / oversold (H1 RSI) in the score and as an auto-trading filter."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from test_execution import FakeMD, NOW, add_signal, logs, make, run, sf, trader  # noqa: F401

from app.analysis.mtf import MTFResult
from app.engine import setups
from app.engine.risk import RiskConfig
from app.engine.trade_rules import TradeRules
from app.instruments import INSTRUMENTS


def _generate(monkeypatch, direction, rsi, rules=None):
    sign = 1 if direction == "BUY" else -1
    mtf = MTFResult(indicators={"H1": {"rsi": rsi, "atr": 0.001, "macd_hist": 0.1 * sign, "atr_ratio": 1.0}})
    ctx = setups.Context(INSTRUMENTS["EURUSD"], mtf, [], 1.1, 0.0001,
                         datetime(2026, 12, 9, 14, 0, tzinfo=timezone.utc), "London", 1.0, None, None, RiskConfig(), rules=rules)
    s = setups.Setup("EURUSD", direction, "t", "market", "actionable", 1.1, (1.1, 1.1), 1.1 - sign * 0.002,
                     [], [], "M15", 1.1)
    monkeypatch.setattr(setups, "_candidates", lambda *a: [s])
    return setups.generate(ctx, {})[0]


@pytest.mark.parametrize("direction, rsi, state, points", [
    ("BUY", 75, "overbought", -5), ("BUY", 70, "overbought", -5), ("BUY", 69.9, "neutral", 3),
    ("BUY", 45, "neutral", 3), ("BUY", 40, "neutral", 1), ("BUY", 25, "oversold", 3),
    ("SELL", 25, "oversold", -5), ("SELL", 30, "oversold", -5), ("SELL", 30.1, "neutral", 3),
    ("SELL", 55, "neutral", 3), ("SELL", 60, "neutral", 1), ("SELL", 75, "overbought", 3),
    ("BUY", None, None, 0),
])
def test_score_and_warning(monkeypatch, direction, rsi, state, points):
    s = _generate(monkeypatch, direction, rsi)
    assert s.rsi_state == state and s.score_breakdown["overbought_oversold"] == points
    assert s.score == pytest.approx(sum(s.score_breakdown.values()))
    assert any("RSI" in w for w in s.warnings) == (points == -5)
    d = s.to_dict()                                  # what the published signal's payload carries
    assert d["rsi_state"] == state and d["rsi_h1"] == rsi


@pytest.mark.parametrize("direction, rsi, state, points", [
    ("BUY", 75, "neutral", 3), ("BUY", 80, "overbought", -8), ("SELL", 25, "neutral", 3), ("SELL", 20, "oversold", -8),
])
def test_saved_levels_and_penalty_are_used(monkeypatch, direction, rsi, state, points):
    rules = TradeRules(rsi_overbought=80, rsi_oversold=20, stretched_penalty=8)
    s = _generate(monkeypatch, direction, rsi, rules)
    assert s.rsi_state == state and s.score_breakdown["overbought_oversold"] == points
    assert any("-8 points" in w for w in s.warnings) == (points == -8)


def test_defaults_and_limits():
    r = TradeRules.model_validate({"block_tp": True})      # rules saved before these settings existed
    assert (r.rsi_overbought, r.rsi_oversold, r.stretched_penalty) == (70, 30, 5)
    for bad in ({"rsi_overbought": 50}, {"rsi_oversold": 50}, {"stretched_penalty": -1}):
        with pytest.raises(ValueError):
            TradeRules(**bad)


def test_weights_still_add_up_to_100():
    assert sum(setups.SCORE_WEIGHTS.values()) == 100


@pytest.mark.parametrize("direction, state, rsi, skipped", [
    ("BUY", "overbought", 74.0, True), ("BUY", "oversold", 26.0, False), ("BUY", "neutral", 55.0, False),
    ("SELL", "oversold", 26.0, True), ("SELL", "overbought", 74.0, False), ("BUY", None, None, True),
])
def test_auto_trading_filter(sf, direction, state, rsi, skipped):  # noqa: F811
    levels = {} if direction == "BUY" else dict(stop=1.1020, tp1=1.0960, tp2=1.0940, tp3=1.0920)
    tr = trader()
    e = make(sf, tr, FakeMD(), skip_stretched=True)
    r = run(e.execute(add_signal(sf, direction=direction, payload={"rsi_state": state, "rsi_h1": rsi}, **levels), NOW))
    if skipped:
        assert r["status"] == "skipped" and "RSI" in r["reason"] and tr.fake.calls == []
        assert ("skip", r["reason"]) in logs(sf)
    else:
        assert r["status"] == "open"


def test_filter_is_off_by_default(sf):  # noqa: F811
    e = make(sf)
    assert e.settings().skip_stretched is False
    assert run(e.execute(add_signal(sf, payload={"rsi_state": "overbought", "rsi_h1": 80.0}), NOW))["status"] == "open"
