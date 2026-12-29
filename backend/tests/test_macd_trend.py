"""MACD trend crossover: only in trending markets, only with the trend, on closed H1 candles."""
import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from app.analysis.indicators import macd, summary
from app.analysis.mtf import MTFResult
from app.data.base import resample
from app.engine import setups
from app.engine import strategies as strat
from app.engine.risk import RiskConfig
from app.instruments import INSTRUMENTS


def _h1(mid):
    idx = pd.date_range("2026-01-01", periods=len(mid), freq="1h", tz="UTC")
    df = pd.DataFrame({"open": np.r_[mid[0], mid[:-1]], "close": mid}, index=idx)
    df["high"] = df[["open", "close"]].max(axis=1) + 0.0003
    df["low"] = df[["open", "close"]].min(axis=1) - 0.0003
    df["volume"] = 1.0
    return df


def _trend(sign=1, n=900):
    x = np.arange(n)
    return _h1(1.5 + sign * (0.0002 * x + 0.004 * np.sin(x / 9.0)))


def _range(n=900):
    x = np.arange(n)
    return _h1(1.5 + 0.002 * np.sin(x / 5.0) + 0.001 * np.sin(x / 1.7))


def _run(h1, params=None, ind=None):
    """Every setup over the last 400 candles, with the frames cut at each candle's close."""
    out = []
    for end in range(len(h1) - 400, len(h1)):
        cut = h1.iloc[end - 400:end]
        fr = {"H1": cut, "H4": resample(cut, "H4", "H1")}
        ctx = setups.Context(INSTRUMENTS["EURUSD"], MTFResult(indicators={"H1": {**summary(cut), **(ind or {})}}), [],
                             float(cut["close"].iloc[-1]), 0.0001, cut.index[-1].to_pydatetime() + pd.Timedelta(hours=1),
                             "London", 1.0, None, None, RiskConfig())
        for side in ("BUY", "SELL"):
            s = setups._macd_trend(ctx, side, fr, params)
            if s:
                out.append((s, cut, ctx))
    return out


@pytest.mark.parametrize("sign, side", [(1, "BUY"), (-1, "SELL")])
def test_trades_crossovers_with_the_trend_only(sign, side):
    hits = _run(_trend(sign))
    assert hits and all(s.direction == side for s, _, _ in hits)
    for s, cut, ctx in hits:
        m = macd(cut["close"])
        assert m["hist"].iloc[-1] * sign > 0 >= m["hist"].iloc[-2] * sign      # crossed on the last closed candle
        assert m["macd"].iloc[-1] * sign > 0                                    # on the trade's side of zero
        assert setups.market_condition(ctx.mtf.indicators) == "trending"
        assert s.status == "actionable" and s.entry_timeframe == "H1"
        a = ctx.mtf.indicators["H1"]["atr"]
        assert 0.999 * a <= (s.entry - s.stop) * sign <= 3.001 * a


def test_no_trade_in_a_ranging_market():
    h1 = _range()
    hist = macd(h1["close"])["hist"].tail(400)
    assert ((hist > 0) != (hist.shift() > 0)).sum() > 10        # plenty of crossovers to be fooled by
    assert _run(h1) == []
    # The filter does it: with trend-timeframe and zero-line rules off there are trades only if ADX is called trending.
    loose = {"trend_tf": "off", "zero_line": False}
    assert _run(h1, loose, {"adx": 24.9}) == []
    assert _run(h1, loose, {"adx": 30.0})


def test_high_volatility_is_skipped_unless_allowed():
    h1 = _trend()
    assert _run(h1, None, {"atr_ratio": 2.0}) == []
    assert _run(h1, {"skip_high_volatility": False}, {"atr_ratio": 2.0})


def test_older_crossover_counts_only_while_it_holds():
    one, three = _run(_trend()), _run(_trend(), {"cross_within_bars": 3})
    assert len(three) > len(one)
    for s, cut, _ in three:
        h = macd(cut["close"])["hist"]
        assert h.iloc[-1] > 0 and (h.iloc[-4:-1] <= 0).any()


def test_switched_off_builtin_with_settings_and_copies():
    assert "macd_trend" in strat.DEFAULT_OFF and "macd_trend" not in strat.StrategySet().builtins
    assert strat.SELF_DIRECTED_KEYS == setups.SELF_DIRECTED
    assert strat.strategy_key("MACD trend crossover") == "macd_trend"
    d = strat.duplicate_builtin("macd_trend", "MACD copy")
    assert d["direction"] == "both" and d["entry_timeframe"] == "H1" and d["base_params"]["adx_min"] == 25
    with pytest.raises(ValidationError, match="shorter than the slow"):
        strat.MacdTrendParams(fast=26, slow=12)
