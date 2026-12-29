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


# ------------------------------------------------- Yahoo fallback for feeds the broker lacks
def _yahoo_json(ts, closes):
    return {"chart": {"result": [{"timestamp": ts, "indicators": {"quote": [
        {"open": closes, "high": closes, "low": closes, "close": closes, "volume": [None] * len(ts)}]}}]}}


def test_parse_yahoo_drops_gaps_and_the_forming_bar():
    t0 = int(datetime(2026, 12, 28, 14, 30, tzinfo=timezone.utc).timestamp())
    data = _yahoo_json([t0, t0 + 3600, t0 + 7200, t0 + 10800], [20.0, None, 21.0, 22.0])
    df = rx._parse_yahoo(data, datetime(2026, 12, 28, 18, 0, tzinfo=timezone.utc))
    assert list(df["close"]) == [20.0, 21.0]                       # null dropped, 17:30 bar still forming
    assert df.index[0] == pd.Timestamp("2026-12-28 14:30", tz="UTC") and (df["volume"] == 0).all()
    assert rx._parse_yahoo({"chart": {"result": None}}, datetime.now(timezone.utc)).empty


def test_yahoo_candles_request(monkeypatch):
    import httpx
    seen = []

    def handler(req):
        seen.append(req.url)
        if "VIX" in str(req.url):
            return httpx.Response(200, json=_yahoo_json([1_700_000_000], [15.0]))
        return httpx.Response(404, json={})
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    df = asyncio.run(rx.yahoo_candles("VIX", client=client))
    assert len(df) == 1 and seen[0].path == "/v8/finance/chart/^VIX"
    assert seen[0].params["interval"] == "60m" and seen[0].params["range"] == "3mo"
    old = datetime(2020, 1, 1, tzinfo=timezone.utc)
    asyncio.run(rx.yahoo_candles("VIX", old, datetime.now(timezone.utc), client=client))
    start = int(seen[1].params["period1"])
    assert start > (datetime.now(timezone.utc) - rx.YAHOO_MAX_AGE).timestamp() - 60     # clipped to Yahoo's 730 days
    with pytest.raises(DataUnavailable):
        asyncio.run(rx.yahoo_candles("US10Y", client=client))                          # ^TNX -> 404 here


def _fake_yahoo(calls):
    async def fake(name, start=None, end=None, client=None):
        calls.append((name, start))
        idx = _idx(5)
        return pd.DataFrame({"open": 2.0, "high": 2.0, "low": 2.0, "close": 2.0, "volume": 0.0}, index=idx)
    return fake


def test_live_falls_back_to_yahoo_for_missing_feeds(monkeypatch):
    class FakeMT5:
        async def candles(self, inst, tf, count):
            if inst.symbol != "DXY":
                raise DataUnavailable("not offered by this MT5 account")
            return CandleSet(inst.symbol, tf, pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0,
                                                            "volume": 1.0}, index=_idx(5)), "mt5")
    calls = []
    monkeypatch.setattr(rx, "yahoo_candles", _fake_yahoo(calls))

    def md(fallback, mt5=True):
        return type("MD", (), {"providers": {"mt5": FakeMT5()} if mt5 else {},
                               "settings": type("S", (), {"reaction_fallback": fallback})()})()
    got = asyncio.run(rx.live(md("yahoo")))
    assert sorted(got) == ["DXY", "US10Y", "VIX"] and got["DXY"].iloc[0] == 1.0 and got["VIX"].iloc[0] == 2.0
    assert sorted(n for n, _ in calls) == ["US10Y", "VIX"]          # DXY came from MT5
    assert sorted(asyncio.run(rx.live(md("off")))) == ["DXY"]
    assert sorted(asyncio.run(rx.live(md("yahoo", mt5=False)))) == ["DXY", "US10Y", "VIX"]   # no bridge at all


def test_history_falls_back_to_yahoo_and_stores(monkeypatch):
    from app.data import history as hist
    stored = {}
    monkeypatch.setattr(hist, "_read", lambda sf, name, tf, a, b: pd.DataFrame(columns=["close"]))
    monkeypatch.setattr(hist, "_store", lambda sf, name, tf, df, provider: stored.update({name: provider}))
    calls = []
    monkeypatch.setattr(rx, "yahoo_candles", _fake_yahoo(calls))
    md = type("MD", (), {"providers": {}, "settings": type("S", (), {"reaction_fallback": "yahoo"})()})()
    a, b = datetime(2026, 11, 1, tzinfo=timezone.utc), datetime(2026, 12, 1, tzinfo=timezone.utc)
    got = asyncio.run(rx.history(md, None, a, b))
    assert sorted(got) == ["DXY", "US10Y", "VIX"] and stored == {"DXY": "yahoo", "US10Y": "yahoo", "VIX": "yahoo"}
    assert all(s == a for _, s in calls)
