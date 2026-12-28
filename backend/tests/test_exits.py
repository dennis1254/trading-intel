"""Backtests that close trades the way auto-trading would (engine/exits.py)."""
from datetime import timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from app.engine.backtest import BTTrade, _flips, auto_exits, simulate_trade
from app.engine.exits import ExitSettings

T = pd.Timestamp("2026-12-14 10:00", tz="UTC")


def candles(closes, start=T, freq="15min", wick=0.0001):
    """Candles that open at the previous close."""
    opens = [closes[0], *closes[:-1]]
    idx = pd.date_range(start, periods=len(closes), freq=freq)
    return pd.DataFrame({"open": opens, "high": [max(a, b) + wick for a, b in zip(opens, closes)],
                         "low": [min(a, b) - wick for a, b in zip(opens, closes)], "close": closes, "volume": 1.0}, index=idx)


def setup(**kw):
    d = dict(direction="BUY", entry=1.1000, stop=1.0980, targets=[1.1050, 1.1060, 1.1080], tp_weights=None, be_r=None,
             tp_capped=None, follow_exits=False, close_reason=None, expiry=(T + timedelta(hours=4)).to_pydatetime())
    return SimpleNamespace(**{**d, **kw})


def outcome(s, closes, **cfg):
    cfg = ExitSettings(**{"partial_tp1": True, "exit_on_choch": False, "breakeven_at_r": 0, **cfg})
    m15 = candles(closes)
    targets, extra = auto_exits(s, cfg, {"M15": m15}, T)
    tr = BTTrade("EURUSD", T.isoformat(), s.direction, "x", "M15", "London", 80, "High", {}, "trending", s.entry, s.stop,
                 targets, [0, 0, 0])
    simulate_trade(tr, "market", m15, T.to_pydatetime(), s.expiry, None, extra)
    return tr


UP_THEN_STOP = [1.1000, 1.1020, 1.1045, 1.1010, 1.0970]


def test_part_at_the_2r_limit_then_the_rest_stopped():
    tr = outcome(setup(), UP_THEN_STOP)                         # TP1 is 2.5R, limited to 2R
    assert tr.gross_r == pytest.approx(0.5 * 2 - 0.5 * 1) and tr.reason == "Stop-loss hit after TP1."


def test_break_even_setting_decides_what_the_rest_risks():
    tr = outcome(setup(), UP_THEN_STOP, breakeven_at_r=1)
    assert tr.gross_r == pytest.approx(1.0) and tr.reason == "Stopped at break-even after TP1."


def test_share_target_and_limit_are_adjustable():
    run = [1.1000, 1.1030, 1.1085]
    assert outcome(setup(), run, partial_tp1_pct=70, take_profit="tp3").gross_r == pytest.approx(0.7 * 2 + 0.3 * 4)
    assert outcome(setup(), run, tp1_max_r=0).gross_r == pytest.approx(0.5 * 2.5 + 0.5 * 3)
    assert outcome(setup(), run, partial_tp1=False, take_profit="tp1").gross_r == pytest.approx(2.5)


def test_strategies_that_follow_their_own_exits_are_not_split():
    tr = outcome(setup(targets=[1.1050] * 3, follow_exits=True, tp_weights=[1, 0, 0]), [1.1000, 1.1030, 1.1085])
    assert tr.gross_r == pytest.approx(2.5)


def zigzag(n=60):
    """A rise with regular pullbacks, so swing lows form."""
    out, p = [], 1.0900
    for i in range(n):
        p += 0.0006 if i % 10 < 6 else -0.0005
        out.append(round(p, 5))
    return out


def test_change_of_direction_closes_at_the_next_candle_and_never_looks_ahead():
    before = zigzag()
    after = [before[-1] - 0.0008 * i for i in range(1, 15)]
    m15 = candles(before + after, start=T - pd.Timedelta(minutes=15 * len(before)))
    expiry = (T + timedelta(hours=1)).to_pydatetime()
    flips = _flips({"M15": m15}, "M15", "BUY", T, expiry)
    assert flips and flips[0][0] >= T and flips[0][1] - flips[0][0] == pd.Timedelta(minutes=15)
    seen, done = flips[0]
    # The same event is found with only the candles that had closed by then.
    assert _flips({"M15": m15.loc[:seen]}, "M15", "BUY", T, expiry)[0] == (seen, done)
    entry = before[-1]
    s = setup(entry=entry, stop=entry - 0.05, targets=[entry + 0.2] * 3)
    targets, extra = auto_exits(s, ExitSettings(partial_tp1=True), {"M15": m15}, T)
    tr = BTTrade("EURUSD", T.isoformat(), "BUY", "x", "M15", "London", 80, "High", {}, "trending", s.entry, s.stop, targets, [0] * 3)
    simulate_trade(tr, "market", m15.loc[T:], T.to_pydatetime(), expiry, None, extra)
    assert pd.Timestamp(tr.closed) == done and "CHOCH" in tr.reason
    assert tr.gross_r == pytest.approx((m15.loc[done, "open"] - entry) / 0.05, abs=1e-3)
