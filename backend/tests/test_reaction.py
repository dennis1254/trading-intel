"""News Shock Retest v5 market reaction: DXY / US10Y / VIX from MT5 and the per-pair weight."""
import asyncio
import math
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from app.data import reaction as rx
from app.data.base import CandleSet, DataUnavailable
from app.engine import setups
from app.instruments import INSTRUMENTS


def _idx(n):
    return pd.date_range("2026-11-02", periods=n, freq="h", tz="UTC")


def test_z_sum_matches_the_script():
    idx = _idx(80)
    rng = np.random.default_rng(1)
    close = pd.Series(100 + rng.normal(0, 0.1, 80).cumsum(), index=idx)
    out = rx.z_sum(close, idx, 50)
    ch = close.diff()
    i = 70
    z = [ch.iloc[j] / ch.iloc[j - 49:j + 1].std(ddof=0) for j in range(i - 5, i + 1)]
    assert out.iloc[i] == pytest.approx(sum(z) / math.sqrt(6))
    assert out.iloc[10] == 0.0                       # not enough candles yet: counted as 0 (nz)


def test_react_mix_per_class():
    z = {"DXY": 1.0, "US10Y": 0.5, "VIX": -1.0}
    assert rx.react(INSTRUMENTS["EURUSD"], "FX", z) == -1.0
    assert rx.react(INSTRUMENTS["USDJPY"], "FX", z) == 1.0
    assert rx.react(INSTRUMENTS["EURJPY"], "FX", z) == 0.0
    assert rx.react(INSTRUMENTS["XAUUSD"], "GOLD", z) == pytest.approx(-0.6 - 0.3 - 0.3)
    assert rx.react(INSTRUMENTS["NAS100"], "INDEX", z) == pytest.approx(0.7 - 0.15)


def test_table_reaction_weights():
    for sym, w in (("EURUSD", 2.0), ("NZDUSD", 0.5), ("GBPUSD", 0.8), ("NAS100", 10.0), ("JP225", 2.1)):
        if sym in INSTRUMENTS:
            assert setups.nsr_settings(INSTRUMENTS[sym], None)[0]["react_w"] == w
    p, _ = setups.nsr_settings(INSTRUMENTS["EURUSD"], {"pair_table": {"EURUSD": {"shock": 2, "retr": 0.5, "w": 3.0}}})
    assert p["react_w"] == 3.0
    p, _ = setups.nsr_settings(INSTRUMENTS["EURUSD"], {"settings_mode": "manual", "react_w": 1.2})
    assert p["react_w"] == 1.2


class Ctx:
    def __init__(self, sym, reaction, news=None, strength=None):
        self.inst, self.reaction, self.news, self.strength_diff = INSTRUMENTS[sym], reaction, news, strength


def _dxy_jump(idx, up=True):
    """Flat DXY with small noise, then a sharp move in the last candles."""
    rng = np.random.default_rng(2)
    v = 100 + rng.normal(0, 0.01, len(idx)).cumsum()
    v[-3:] += (0.2 if up else -0.2) * np.arange(1, 4)
    return pd.Series(v, index=idx)


def test_reaction_vote_and_v5_rule():
    idx = _idx(120)
    p, _ = setups.nsr_settings(INSTRUMENTS["EURUSD"], None)
    ctx = Ctx("EURUSD", {"DXY": _dxy_jump(idx, up=True)})          # dollar up -> EURUSD bearish
    score, why = setups.nsr_reaction(ctx, p, idx, idx[-1])
    assert score < -0.5 and "weight 2" in why and "zDXY" in why
    assert not setups.nsr_bias(ctx, "BUY", p, (score, why))[0]          # default: reaction disagrees -> skip
    assert setups.nsr_bias(ctx, "SELL", p, (score, why))[0]
    v5 = {**p, "bias_filter": "reaction"}
    assert setups.nsr_bias(ctx, "SELL", v5, (score, why))[0] and not setups.nsr_bias(ctx, "BUY", v5, (score, why))[0]
    # no feed from MT5: no reaction vote; v5 rule cannot pass
    none = setups.nsr_reaction(Ctx("EURUSD", {}), p, idx, idx[-1])
    assert none[0] is None and "no DXY" in none[1]
    assert setups.nsr_bias(Ctx("EURUSD", {}), "BUY", p, none)[0]
    assert not setups.nsr_bias(Ctx("EURUSD", {}), "BUY", v5, none)[0]
    # crosses have no DXY reaction, as in the script
    assert setups.nsr_reaction(Ctx("EURJPY", {"DXY": _dxy_jump(idx)}), p, idx, idx[-1])[0] is None
    # switched off
    assert setups.nsr_reaction(ctx, {**p, "use_reaction": False}, idx, idx[-1])[0] is None


def test_reaction_read_at_the_shock_candle_not_later():
    idx = _idx(120)
    p, _ = setups.nsr_settings(INSTRUMENTS["EURUSD"], None)
    ctx = Ctx("EURUSD", {"DXY": _dxy_jump(idx, up=True)})
    early, _ = setups.nsr_reaction(ctx, p, idx, idx[-10])               # before the dollar move
    cut = Ctx("EURUSD", {"DXY": ctx.reaction["DXY"].iloc[:-9]})          # feed known only up to then
    assert early == pytest.approx(setups.nsr_reaction(cut, p, idx[:-9], idx[-10])[0])
    assert early != pytest.approx(setups.nsr_reaction(ctx, p, idx, idx[-1])[0])


def test_live_feeds_from_the_mt5_bridge():
    class FakeMT5:
        async def candles(self, inst, tf, count):
            if inst.symbol == "VIX":
                raise DataUnavailable("mt5 bridge HTTP 404: VIX is not offered by this MT5 account")
            idx = _idx(5)
            return CandleSet(inst.symbol, tf, pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0,
                                                            "volume": 1.0}, index=idx), "mt5")

    class MD:
        providers = {"mt5": FakeMT5()}
    got = asyncio.run(rx.live(MD()))
    assert sorted(got) == ["DXY", "US10Y"]
    assert asyncio.run(rx.live(type("NoMT5", (), {"providers": {}})())) == {}
