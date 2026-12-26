"""Strategy catalogue and custom strategies (fixtures only)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.data.providers import SimulatedProvider
from app.engine import backtest as bt
from app.engine import strategies as strat
from app.engine.setups import BUILDERS


def test_every_builtin_builder_has_rules_and_vice_versa():
    assert set(BUILDERS) == set(strat.BUILTIN)
    for info in strat.BUILTIN.values():
        assert info["requires"] and info["entry"] and info["stop"] and info["invalidation"]


def test_example_is_valid_and_round_trips():
    cs = strat.CustomStrategy.model_validate(strat.EXAMPLE)
    again = strat.CustomStrategy.model_validate(cs.model_dump(by_alias=True))
    assert again == cs and cs.conditions[0].is_ == "with"


@pytest.mark.parametrize("patch, msg", [
    ({"entry_timeframe": "H2"}, "entry_timeframe"),
    ({"symbols": ["NOTREAL"]}, "unknown instruments"),
    ({"stop": {"type": "zone"}}, "needs entry type 'zone'"),
    ({"targets": {"type": "r_multiples", "values": [3, 2, 4]}}, "three rising"),
    ({"conditions": [{"type": "indicator", "tf": "H1", "name": "rsi", "op": "=>", "value": 3}]}, "op"),
    ({"conditions": []}, "conditions"),
    ({"surprise": 1}, "surprise"),
])
def test_invalid_definitions_are_rejected(patch, msg):
    with pytest.raises(ValidationError, match=msg):
        strat.CustomStrategy.model_validate({**strat.EXAMPLE, **patch})


def test_backtest_runs_a_custom_strategy_only():
    sim = SimulatedProvider()

    async def loader(inst, tf, s, e):
        cs = await sim.history(inst, tf, s, e)
        return cs.df, "simulated", True

    custom = {"name": "H1 trend follower", "direction": "both", "entry_timeframe": "H1",
              "conditions": [{"type": "trend", "tf": "H1", "is": "with"},
                             {"type": "price_vs_ema", "tf": "H1", "ema": 20, "is": "with"}],
              "entry": {"type": "market"}, "stop": {"type": "atr", "multiple": 1.5},
              "targets": {"type": "r_multiples", "values": [2, 3, 4]}}
    start = datetime(2026, 11, 2, tzinfo=timezone.utc)
    cfg = bt.BTConfig(symbols=["EURUSD"], start=start, end=start + timedelta(days=4), step_hours=2,
                      record_min_score=0, strategies={"builtins": [], "custom": [custom]})
    rep = asyncio.run(bt.run(None, None, cfg, history_loader=loader))
    assert rep["config"]["strategies"] == ["Custom: H1 trend follower"]
    assert rep["trades"], "the strategy should have fired on four days of trending simulated data"
    for t in rep["trades"]:
        assert t["setup_type"] == "Custom: H1 trend follower"
        assert t["rr"][0] == pytest.approx(2.0, abs=0.01)     # fixed R targets kept
        assert (t["entry"] - t["stop"]) * (1 if t["direction"] == "BUY" else -1) > 0


def test_strategy_api(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("API_TOKEN", "tok")
    from app.config import get_settings
    get_settings.cache_clear() if hasattr(get_settings, "cache_clear") else None
    from app.api import main
    h = {"X-API-Token": "tok"}
    with TestClient(main.app) as c:
        r = c.get("/api/strategies").json()
        assert [b["key"] for b in r["builtin"]] == list(strat.BUILTIN) and r["custom"] == []
        assert c.post("/api/strategies", json={"definition": strat.EXAMPLE}).status_code == 401
        bad = c.post("/api/strategies", headers=h, json={"definition": {**strat.EXAMPLE, "entry_timeframe": "H2"}})
        assert bad.status_code == 422 and "entry_timeframe" in bad.json()["detail"]
        made = c.post("/api/strategies", headers=h, json={"definition": strat.EXAMPLE}).json()
        assert made["enabled"] and made["valid"]
        assert c.post("/api/strategies", headers=h, json={"definition": strat.EXAMPLE}).status_code == 409
        assert c.put("/api/strategies/builtin/breakout_retest", headers=h, json={"enabled": False}).status_code == 200
        active = strat.load_active(main.rt.sf)
        assert "breakout_retest" not in active.builtins and [x.name for x in active.custom] == [strat.EXAMPLE["name"]]
        c.put(f"/api/strategies/custom/{made['id']}/enabled", headers=h, json={"enabled": False})
        assert strat.load_active(main.rt.sf).custom == []
        upd = c.put(f"/api/strategies/custom/{made['id']}", headers=h,
                    json={"definition": {**strat.EXAMPLE, "name": "Renamed"}, "enabled": True}).json()
        assert upd["name"] == "Renamed"
        assert c.delete(f"/api/strategies/custom/{made['id']}", headers=h).status_code == 200
        assert c.get("/api/strategies").json()["custom"] == []


def test_default_best_sessions():
    from app.engine import sessions
    from app.instruments import INSTRUMENTS as I
    assert sessions.default_best_sessions(I["EURUSD"]) == ["London", "London/New York overlap"]
    assert sessions.default_best_sessions(I["XAUUSD"]) == ["London", "London/New York overlap"]
    assert sessions.default_best_sessions(I["AUDJPY"]) == ["Sydney", "Asian"]
    assert sessions.default_best_sessions(I["NAS100"]) == ["New York"]
    assert sessions.default_best_sessions(I["GER40"]) == ["London"]
    assert sessions.default_best_sessions(I["JPN225"]) == ["Asian"]
    # Tuesday 2026-12-08 10:00 UTC = London morning, before New York opens.
    t = datetime(2026, 12, 8, 10, tzinfo=timezone.utc)
    assert sessions.in_best_session(["London"], t) and not sessions.in_best_session(["London/New York overlap"], t)
    assert sessions.in_best_session(["London/New York overlap"], datetime(2026, 12, 8, 14, tzinfo=timezone.utc))
    assert sessions.in_best_session(["Sydney"], datetime(2026, 12, 7, 23, tzinfo=timezone.utc))   # Tue 10:00 Sydney


def test_best_sessions_only_limits_a_custom_strategy_in_backtests():
    sim = SimulatedProvider()

    async def loader(inst, tf, s, e):
        cs = await sim.history(inst, tf, s, e)
        return cs.df, "simulated", True

    base = {"name": "Any hour", "direction": "both", "entry_timeframe": "H1",
            "conditions": [{"type": "trend", "tf": "H1", "is": "with"}],
            "entry": {"type": "market"}, "stop": {"type": "atr", "multiple": 1.5},
            "targets": {"type": "r_multiples", "values": [2, 3, 4]}}
    start = datetime(2026, 11, 2, tzinfo=timezone.utc)

    def hours(custom, best=None):
        cfg = bt.BTConfig(symbols=["EURUSD"], start=start, end=start + timedelta(days=10), step_hours=1,
                          record_min_score=0, strategies={"builtins": [], "custom": [custom],
                                                          "best_sessions": best or {}})
        rep = asyncio.run(bt.run(None, None, cfg, history_loader=loader))
        return [datetime.fromisoformat(t["time"]) for t in rep["trades"]]

    from app.engine import sessions
    every = hours(base)
    only = hours({**base, "best_sessions_only": True}, {"EURUSD": ["Asian"]})   # your edit wins
    assert every and any(not sessions.in_best_session(["Asian"], t) for t in every)
    assert only and all(sessions.in_best_session(["Asian"], t) for t in only)


def test_best_sessions_api(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("API_TOKEN", "tok")
    from app.config import get_settings
    get_settings.cache_clear() if hasattr(get_settings, "cache_clear") else None
    from app.api import main
    h = {"X-API-Token": "tok"}
    with TestClient(main.app) as c:
        rows = {r["symbol"]: r for r in c.get("/api/sessions/best").json()["instruments"]}
        assert rows["EURUSD"]["sessions"] == ["London", "London/New York overlap"] and not rows["EURUSD"]["edited"]
        r = c.put("/api/sessions/best/eurusd", headers=h, json={"sessions": ["London/New York overlap", "London"]}).json()
        assert r["edited"] and r["sessions"] == ["London", "London/New York overlap"]
        assert c.put("/api/sessions/best/EURUSD", headers=h, json={"sessions": ["Mars"]}).status_code == 422
        assert c.put("/api/sessions/best/NOPE", headers=h, json={"sessions": ["London"]}).status_code == 404
        c.put("/api/sessions/best/USDJPY", headers=h, json={"sessions": ["Asian", "London"]})
        assert strat.load_active(main.rt.sf).best_for(main.get_inst("USDJPY")) == ["Asian", "London"]
        r = c.put("/api/sessions/best/USDJPY", headers=h, json={"sessions": None}).json()
        assert not r["edited"] and r["sessions"] == ["Asian", "New York"]


# ------------------------------------------------- copies of built-ins, pip offsets
def _loader():
    sim = SimulatedProvider()

    async def loader(inst, tf, s, e):
        cs = await sim.history(inst, tf, s, e)
        return cs.df, "simulated", True
    return loader


def _bt(strategies, symbols=("EURUSD", "GBPUSD"), days=30):
    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    cfg = bt.BTConfig(symbols=list(symbols), start=start, end=start + timedelta(days=days), step_hours=2,
                      record_min_score=0, strategies=strategies)
    return asyncio.run(bt.run(None, None, cfg, history_loader=_loader(), offload=False))


def test_a_copy_of_a_builtin_validates_and_takes_its_settings():
    for key in strat.BUILTIN:
        cs = strat.CustomStrategy.model_validate(strat.duplicate_builtin(key, "My copy"))
        assert cs.base == key and cs.entry is None and cs.stop is None and cs.conditions == []
        assert cs.base_params == strat.BASE_PARAMS[key]().model_dump()
    d = strat.duplicate_builtin("zone_pullback", "My copy")
    with pytest.raises(ValidationError, match="max_atr_distance"):
        strat.CustomStrategy.model_validate({**d, "base_params": {"max_atr_distance": 9}})
    with pytest.raises(ValidationError, match="surprise"):
        strat.CustomStrategy.model_validate({**d, "base_params": {"surprise": 1}})
    with pytest.raises(ValidationError, match="base_params needs base"):
        strat.CustomStrategy.model_validate({**strat.EXAMPLE, "base_params": {"zone": "fvg"}})
    with pytest.raises(ValidationError, match="entry and stop"):
        strat.CustomStrategy.model_validate({k: v for k, v in strat.EXAMPLE.items() if k != "stop"})


def test_unchanged_copies_trade_exactly_like_the_builtins():
    a = _bt({"builtins": list(strat.BUILTIN), "custom": []})
    b = _bt({"builtins": [], "custom": [strat.duplicate_builtin(k, f"Copy {k}") for k in strat.BUILTIN]})
    key = lambda t: (t["time"], t["symbol"], t["direction"], t["entry"], t["stop"], tuple(t["targets"]), t["status"])
    assert a["trades"], "simulated data should give the built-ins something to trade"
    assert sorted(map(key, a["trades"])) == sorted(map(key, b["trades"]))
    assert {t["setup_type"] for t in b["trades"]} <= {f"Custom: Copy {k}" for k in strat.BUILTIN}


def test_pip_offsets_move_entry_stop_and_targets():
    plain = strat.duplicate_builtin("sweep_mss", "Plain")
    moved = {**plain, "name": "Moved", "offsets": {"entry_pips": 2, "stop_pips": 3, "tp_pips": 0}}
    tp = {**plain, "name": "Moved TP", "offsets": {"entry_pips": 2, "stop_pips": 3, "tp_pips": 1}}
    a, b, c = ({(t["time"], t["symbol"]): t for t in _bt({"builtins": [], "custom": [d]})["trades"]}
               for d in (plain, moved, tp))
    assert a.keys() & b.keys() and b.keys() & c.keys()   # later trades can differ once fills differ
    pip = 0.0001
    for k in a.keys() & b.keys():
        x, y = a[k], b[k]
        s = 1 if x["direction"] == "BUY" else -1
        assert y["entry"] - x["entry"] == pytest.approx(s * 2 * pip, abs=1e-9)      # earlier fill
        assert x["stop"] - y["stop"] == pytest.approx(s * 3 * pip, abs=1e-9)       # wider stop
    for k in b.keys() & c.keys():
        y, z = b[k], c[k]
        s = 1 if y["direction"] == "BUY" else -1
        assert (z["entry"], z["stop"]) == (y["entry"], y["stop"])
        for ty, tz in zip(y["targets"], z["targets"]):
            assert ty - tz == pytest.approx(s * 1 * pip, abs=1e-9)                 # each target 1 pip closer


def test_offsets_apply_before_fixed_r_targets():
    d = {**strat.duplicate_builtin("sweep_mss", "R copy"), "targets": {"type": "r_multiples", "values": [2, 3, 4]},
         "offsets": {"entry_pips": 1, "stop_pips": 2, "tp_pips": 0}}
    trades = _bt({"builtins": [], "custom": [d]})["trades"]
    assert trades
    for t in trades:
        assert t["rr"][0] == pytest.approx(2.0, abs=0.01)


def test_duplicate_api(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("API_TOKEN", "tok")
    from app.api import main
    h = {"X-API-Token": "tok"}
    with TestClient(main.app) as c:
        assert c.post("/api/strategies/duplicate/sweep_mss").status_code == 401
        assert c.post("/api/strategies/duplicate/nope", headers=h).status_code == 404
        one = c.post("/api/strategies/duplicate/sweep_mss", headers=h).json()
        two = c.post("/api/strategies/duplicate/sweep_mss", headers=h).json()
        assert one["name"] == "Copy of Liquidity sweep + market structure shift"
        assert two["name"] == one["name"] + " (2)"
        assert not one["enabled"] and one["valid"] and one["definition"]["base"] == "sweep_mss"
        edited = {**one["definition"], "base_params": {"choch_within_bars": 8, "sweep_window_bars": 30},
                  "offsets": {"entry_pips": 1.5, "stop_pips": 2, "tp_pips": 1}}
        r = c.put(f"/api/strategies/custom/{one['id']}", headers=h, json={"definition": edited, "enabled": True})
        assert r.status_code == 200 and r.json()["definition"]["base_params"]["choch_within_bars"] == 8
        listed = c.get("/api/strategies").json()
        assert listed["builtin"][0]["params"] == strat.SweepParams().model_dump()


# ------------------------------------------------- H4 trend + M15 CHOCH
def test_h4_choch_strategy_trades_with_h4_trend_and_respects_tested_levels():
    base = _bt({"builtins": ["h4_trend_choch"], "custom": []})
    trades = base["trades"]
    assert trades and {t["setup_type"] for t in trades} == {"H4 trend + M15 CHOCH"}
    assert {t["direction"] for t in trades} <= {"BUY", "SELL"}
    copy = strat.duplicate_builtin("h4_trend_choch", "Copy")
    assert copy["direction"] == "both" and copy["expiry_hours"] == 2
    same = _bt({"builtins": [], "custom": [copy]})["trades"]
    assert [(t["time"], t["entry"], t["stop"]) for t in same] == [(t["time"], t["entry"], t["stop"]) for t in trades]
    # A huge clearance treats far more tested levels as "close", so fewer trades pass (only those
    # with no tested level at all ahead, e.g. at fresh highs in an uptrend).
    wide = {**copy, "name": "Wide", "base_params": {**copy["base_params"], "clearance_atr": 10}}
    assert len(_bt({"builtins": [], "custom": [wide]})["trades"]) < len(trades)
    # With an impossible touch count no level counts as tested, so the filter blocks nothing.
    loose = {**copy, "name": "Loose", "base_params": {**copy["base_params"], "min_touches": 10}}
    assert len(_bt({"builtins": [], "custom": [loose]})["trades"]) >= len(trades)


def test_new_builtin_starts_switched_off(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    assert "h4_trend_choch" not in strat.StrategySet().builtins
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("API_TOKEN", "tok")
    from app.api import main
    with TestClient(main.app) as c:
        b = {x["key"]: x["enabled"] for x in c.get("/api/strategies").json()["builtin"]}
        assert b == {"sweep_mss": True, "zone_pullback": True, "breakout_retest": True, "h4_trend_choch": False,
                     "h4_choch_quick_tp": False, "trend_momentum": False, "session_sweep_wm": False,
                     "news_shock_retest": False, "apa": False, "apa_ltf": False, "apa_mtf": False,
                     "mtf_alignment": False, "mtf_pullback_breakdown": False, "bos_choch_pullback": False,
                     "bos_choch_reverse": False}
        assert "h4_trend_choch" not in strat.load_active(main.rt.sf).builtins
        c.put("/api/strategies/builtin/h4_trend_choch", headers={"X-API-Token": "tok"}, json={"enabled": True})
        active = strat.load_active(main.rt.sf)
        assert "h4_trend_choch" in active.builtins and active.needs_neutral_bias


# ------------------------------------------------- TP: fixed pips or next major level
def _ctx_with_levels(levels):
    from types import SimpleNamespace
    from app.analysis.levels import Level
    from app.instruments import get
    lv = [Level(p, k, "major", src, "", "", "") for p, k, src in levels]
    return SimpleNamespace(inst=get("EURUSD"), levels=lv)


def test_pips_or_level_picks_whichever_comes_first():
    from app.engine.setups import pips_or_level_target
    ctx = _ctx_with_levels([(1.1050, "resistance", "H4 swing cluster (2 touches)"),
                            (1.0950, "support", "D1 swing cluster (3 touches)"),
                            (1.1012, "psychological", "Round number")])        # not a major level: ignored
    # BUY 1.1000, stop 1.0980 (20 pips). 30 pips = 1.1030 comes before the 1.1050 level.
    tp, src = pips_or_level_target(ctx, "BUY", 1.1000, 1.0980, 30)
    assert tp == pytest.approx(1.1030) and src.startswith("Fixed 30 pips")
    # 80 pips would be 1.1080: the level at 1.1050 comes first; aimed 1 pip (5% of risk) in front.
    tp, src = pips_or_level_target(ctx, "BUY", 1.1000, 1.0980, 80)
    assert tp == pytest.approx(1.1049) and "H4 swing cluster" in src
    tp, src = pips_or_level_target(ctx, "SELL", 1.1000, 1.1020, 80)
    assert tp == pytest.approx(1.0951) and "D1 swing cluster" in src
    # With a 3R minimum (60 pips) the 1.1050 level (2.45R) is skipped: the 80-pip target is used.
    tp, src = pips_or_level_target(ctx, "BUY", 1.1000, 1.0980, 80, min_rr=3)
    assert tp == pytest.approx(1.1080) and src.startswith("Fixed 80 pips")
    # A nearer level at 1.1022 (about 1.1R) is skipped at 1.5R; the next one (1.1050) is used.
    ctx2 = _ctx_with_levels([(1.1022, "liquidity", "Previous day high"), (1.1050, "resistance", "H4 swing cluster")])
    tp, src = pips_or_level_target(ctx2, "BUY", 1.1000, 1.0980, 80, min_rr=1.5)
    assert tp == pytest.approx(1.1049) and "H4" in src


def test_pips_or_level_targets_in_backtests_and_min_rr_gate():
    d = {**strat.duplicate_builtin("h4_trend_choch", "Quick"), "targets": {"type": "pips_or_level", "pips": 60}}
    cs = strat.CustomStrategy.model_validate(d)
    assert cs.targets.pips == 60 and cs.targets.min_rr == 1.5
    trades = _bt({"builtins": [], "custom": [d]})["trades"]
    assert trades
    pip = 0.0001
    for t in trades:
        assert t["targets"][0] == t["targets"][1] == t["targets"][2]              # one take-profit
        dist = abs(t["targets"][0] - t["entry"]) / pip
        assert dist <= 60 + 1e-6                                                     # never beyond the pips
        assert t["rr"][0] >= 1.5                                                     # the strategy's own 1:1.5 gate
    builtin = _bt({"builtins": ["h4_choch_quick_tp"], "custom": []})["trades"]
    for t in builtin:
        assert t["setup_type"] == "H4 trend + M15 CHOCH (quick TP)" and abs(t["targets"][0] - t["entry"]) / pip <= 30 + 1e-6


@pytest.mark.parametrize("rr", [1.3, 2.7])
def test_fixed_rr_sets_target_and_minimum(rr):
    d = {**strat.duplicate_builtin("sweep_mss", "My R:R"), "targets": {"type": "fixed_rr", "rr": rr}}
    trades = _bt({"builtins": [], "custom": [d]})["trades"]
    assert trades, "a 1:1.3 strategy must not be blocked by the account's 1:2 minimum"
    for t in trades:
        assert t["targets"][0] == t["targets"][1] == t["targets"][2]
        assert t["rr"][0] == pytest.approx(rr, abs=0.01)


def test_fixed_rr_with_tp_offset_is_not_rejected_by_its_own_gate():
    d = {**strat.duplicate_builtin("sweep_mss", "R:R offset"), "targets": {"type": "fixed_rr", "rr": 1.5},
         "offsets": {"entry_pips": 0, "stop_pips": 0, "tp_pips": 1}}
    trades = _bt({"builtins": [], "custom": [d]})["trades"]
    assert trades
    for t in trades:
        assert 1.3 < t["rr"][0] < 1.5


def test_r_multiples_tp1_is_the_minimum():
    d = {**strat.duplicate_builtin("sweep_mss", "Low R"), "targets": {"type": "r_multiples", "values": [1.2, 2, 3]}}
    trades = _bt({"builtins": [], "custom": [d]})["trades"]
    assert trades and all(t["rr"][0] == pytest.approx(1.2, abs=0.01) for t in trades)


@pytest.mark.parametrize("targets, msg", [
    ({"type": "fixed_rr", "rr": 0.8}, "greater than or equal to 1"),
    ({"type": "r_multiples", "values": [0.5, 2, 3]}, "at least 1R"),
])
def test_custom_rr_floor_is_1_to_1(targets, msg):
    with pytest.raises(ValidationError, match=msg):
        strat.CustomStrategy.model_validate({**strat.EXAMPLE, "targets": targets})


def _trend_frames(n_h1=6000, drift=0.00004):
    import numpy as np
    import pandas as pd
    from app.data.base import resample
    idx = pd.date_range("2026-01-01", periods=n_h1, freq="1h", tz="UTC")
    x = np.arange(n_h1)
    mid = 1.1 + drift * x + 0.004 * np.sin(x / 9.0)           # steady uptrend with regular pullbacks
    df = pd.DataFrame({"open": np.r_[mid[0], mid[:-1]], "close": mid}, index=idx)
    df["high"] = df[["open", "close"]].max(axis=1) + 0.0003
    df["low"] = df[["open", "close"]].min(axis=1) - 0.0003
    df["volume"] = 1.0
    d1 = df.resample("1D").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    return df, resample(df, "H4", "H1"), d1


def test_trend_momentum_rules_on_a_clean_trend():
    import pandas as pd
    from app.analysis.mtf import MTFResult
    from app.engine import setups
    from app.engine.risk import RiskConfig
    from app.instruments import INSTRUMENTS
    h1, h4, d1 = _trend_frames()
    hits = []
    for end in range(5000, 6000, 3):
        fr = {"H1": h1.iloc[:end], "H4": h4.loc[:h1.index[end - 1]], "D1": d1.loc[:h1.index[end - 1] - pd.Timedelta(days=1)]}
        price = float(fr["H1"]["close"].iloc[-1])
        ctx = setups.Context(INSTRUMENTS["EURUSD"], MTFResult(), [], price, 0.0001, fr["H1"].index[-1].to_pydatetime(),
                             "London", 1.0, None, None, RiskConfig())
        for side in ("BUY", "SELL"):
            s = setups._trend_momentum(ctx, side, fr)
            if s:
                hits.append(s)
    assert hits and all(s.direction == "BUY" for s in hits)          # never against the trend
    for s in hits:
        assert s.stop < s.entry and s.entry - s.stop >= 0.9 * 0.0006   # at least ~1 H1 ATR
        assert s.setup_type == "Trend momentum pullback" and s.status == "actionable"


def test_trend_momentum_is_a_switched_off_builtin_with_params():
    d = strat.duplicate_builtin("trend_momentum", "TM copy")
    assert d["direction"] == "both" and d["base_params"]["momentum_days"] == 63
    assert "trend_momentum" in strat.DEFAULT_OFF and strat.BUILTIN["trend_momentum"]["evidence"]


def _sweep_frames(sign: int):
    """Synthetic M15 for Wed 9 Dec 2026, 14:00 UTC: the Asian session (00:00-09:00 UTC) low at 99.5, a sweep
    to 99.3 at 12:00, neckline 99.9 at 12:45, second bottom 99.35 at 13:15 and a close through the neckline
    at 13:45. sign=-1 mirrors it around 100 (an M after a sweep of the session high)."""
    import numpy as np
    import pandas as pd
    idx = pd.date_range("2026-12-07 00:00", "2026-12-09 13:45", freq="15min", tz="UTC")
    anchors = [("2026-12-07 00:00", 100.4), ("2026-12-09 00:00", 100.4), ("2026-12-09 05:00", 99.5),
               ("2026-12-09 10:00", 100.2), ("2026-12-09 12:00", 99.3), ("2026-12-09 12:45", 99.9),
               ("2026-12-09 13:15", 99.35), ("2026-12-09 13:45", 100.0)]
    t = np.array([pd.Timestamp(a, tz="UTC").value for a, _ in anchors], dtype=float)
    px = np.interp(idx.as_unit("ns").asi8.astype(float), t, [p for _, p in anchors])
    close = 100 + sign * (px - 100)
    open_ = np.concatenate([[close[0]], close[:-1]])
    df = pd.DataFrame({"open": open_, "close": close}, index=idx)
    df["high"] = df[["open", "close"]].max(axis=1) + 0.02
    df["low"] = df[["open", "close"]].min(axis=1) - 0.02
    df["volume"] = 1.0
    return df


def _sweep_ctx(sign: int, levels, h4_trend=None):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from app.analysis.mtf import MTFResult
    from app.engine import setups
    from app.engine.risk import RiskConfig
    from app.instruments import INSTRUMENTS
    mtf = MTFResult()
    mtf.structures["H4"] = SimpleNamespace(trend=h4_trend or ("bullish" if sign > 0 else "bearish"))
    return setups.Context(INSTRUMENTS["EURUSD"], mtf, levels, 100.0, 0.0001,
                          datetime(2026, 12, 9, 14, 0, tzinfo=timezone.utc), "London", 1.0, None, None, RiskConfig())


def _lvl(price, kind, source):
    from app.analysis.levels import Level
    return Level(price, kind, "major", source, "", "", "")


def test_previous_session_is_the_latest_finished_one():
    from datetime import datetime, timezone
    from app.engine.setups import previous_session
    assert previous_session(datetime(2026, 12, 9, 14, tzinfo=timezone.utc))[0] == "Asian"
    assert previous_session(datetime(2026, 12, 9, 23, tzinfo=timezone.utc))[0] == "New York"
    name, _, end = previous_session(datetime(2026, 12, 14, 1, tzinfo=timezone.utc))    # Monday: Friday's NY
    assert name == "New York" and end.weekday() == 4


def test_session_sweep_w_buy_and_m_sell():
    from app.engine import setups
    for sign, direction, kind in ((1, "BUY", "resistance"), (-1, "SELL", "support")):
        m15 = _sweep_frames(sign)
        far, near_ltf = 100 + sign * 2.0, 100 + sign * 0.5
        ctx = _sweep_ctx(sign, [_lvl(near_ltf, kind, "M15 swing"), _lvl(far, kind, "H1 swing high")])
        s = setups._session_sweep_wm(ctx, direction, {"M15": m15}, {"pattern_tfs": ["M15"]})
        assert s is not None, direction
        assert s.direction == direction and s.setup_type == "Session sweep + W/M reversal"
        assert s.order_type == "market" and abs(s.entry - 100.0) < 1e-9
        assert abs(s.targets[0] - (100 + sign * 1.6)) < 1e-6          # 80% of the way to the H1 level, not the M15 one
        assert (s.entry - s.stop) * sign > 0.65 and s.min_rr == 1.5    # stop beyond the 99.3 sweep extreme
        assert "Asian" in s.technical[0]
        # opposite direction gives nothing
        assert setups._session_sweep_wm(ctx, "SELL" if sign > 0 else "BUY", {"M15": m15}, {"pattern_tfs": ["M15"]}) is None
        # retracement entry: a limit at the neckline
        r = setups._session_sweep_wm(ctx, direction, {"M15": m15}, {"pattern_tfs": ["M15"], "entry": "retrace"})
        assert r.order_type == "limit" and abs(r.entry - (100 + sign * (99.92 - 100))) < 1e-3   # neckline swing high incl. wick


def test_session_sweep_needs_a_level_and_a_sweep():
    from app.engine import setups
    m15 = _sweep_frames(1)
    assert setups._session_sweep_wm(_sweep_ctx(1, []), "BUY", {"M15": m15}, {"pattern_tfs": ["M15"]}) is None
    ctx = _sweep_ctx(1, [_lvl(102.0, "resistance", "H1 swing high")])
    assert setups._session_sweep_wm(ctx, "BUY", {"M15": m15}, {"pattern_tfs": ["M5"]}) is None   # no M5 data
    assert setups._session_sweep_wm(ctx, "BUY", {"M15": m15.iloc[:-12]}, {"pattern_tfs": ["M15"]}) is None


def test_session_sweep_is_a_switched_off_builtin_with_params():
    from app.engine.backtest import needs_m5
    d = strat.duplicate_builtin("session_sweep_wm", "Sweep copy")
    assert d["base_params"]["entry"] == "close" and d["base_params"]["tp_fraction"] == 0.8
    assert d["base_params"]["pattern_tfs"] == ["M5", "M15"]
    assert "session_sweep_wm" in strat.DEFAULT_OFF
    assert needs_m5({"builtins": ["session_sweep_wm"]}) and not needs_m5({"builtins": ["h4_trend_choch"]})
    assert needs_m5({"custom": [{"base": "session_sweep_wm"}]})


def test_session_sweep_skip_near_levels():
    from app.engine import setups
    m15 = _sweep_frames(1)
    ctx = _sweep_ctx(1, [_lvl(100.5, "resistance", "H1 swing high"), _lvl(102.0, "resistance", "H4 swing high")])
    near = setups._session_sweep_wm(ctx, "BUY", {"M15": m15}, {"pattern_tfs": ["M15"]})
    assert abs(near.targets[0] - 100.4) < 1e-6                   # faithful: 80% to the very next H1+ level
    far = setups._session_sweep_wm(ctx, "BUY", {"M15": m15}, {"pattern_tfs": ["M15"], "skip_near_levels": True})
    assert abs(far.targets[0] - 101.6) < 1e-6                    # that one is too close for 1:1.5, so the next


# ------------------------------------------------- News Shock Retest (v4.1 rules = v5 manual mode)
MAN = {"settings_mode": "manual"}


def _nsr_frame(after: list[tuple[float, float, float, float]]):
    """60 quiet H1 candles (range 1.0), a bullish shock candle 100 -> 104 (range 4.2, body 4), then `after`."""
    import pandas as pd
    rows = [(100.0, 100.5, 99.5, 100.0)] * 60 + [(100.0, 104.1, 99.9, 104.0)] + after
    idx = pd.date_range("2026-12-01 00:00", periods=len(rows), freq="1h", tz="UTC")
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx)
    df["volume"] = 1.0
    return df


def _nsr_ctx(df, news=None, strength=None, symbol="EURUSD"):
    from app.analysis.mtf import MTFResult
    from app.engine import setups
    from app.engine.risk import RiskConfig
    from app.instruments import INSTRUMENTS
    return setups.Context(INSTRUMENTS[symbol], MTFResult(), [], float(df["close"].iloc[-1]), None,
                          (df.index[-1] + pd_hour()).to_pydatetime(), "London", 1.0, strength, None, RiskConfig(), news=news)


def pd_hour():
    import pandas as pd
    return pd.Timedelta(hours=1)


def test_news_shock_retest_entry_stop_targets():
    from app.engine import setups
    # two drifting candles, then one wicks into the 50% level (102.0) and closes back above it
    df = _nsr_frame([(104.0, 104.3, 103.2, 103.4), (103.4, 103.6, 102.6, 102.8), (102.8, 103.0, 101.8, 102.6)])
    ctx = _nsr_ctx(df)
    s = setups._news_shock_retest(ctx, "BUY", {"H1": df}, MAN)
    assert s is not None and s.order_type == "market" and s.entry == 102.6
    atr = setups._rma_atr(df, 14)[-1]
    assert abs(s.stop - (99.9 - 0.1 * atr)) < 1e-9
    r = s.entry - s.stop
    assert abs(s.targets[0] - (s.entry + r)) < 1e-9 and abs(s.targets[1] - (s.entry + 2.5 * r)) < 1e-9
    assert s.tp_weights == [0.5, 0.0, 0.5] and s.min_rr == 1.0
    assert s.close_by == ctx.now + pd_hour() * 24 and "Time stop" in s.close_reason
    assert setups._news_shock_retest(ctx, "SELL", {"H1": df}, MAN) is None


def test_news_shock_retest_cancel_expiry_and_risk_limits():
    from app.engine import setups
    touch = (102.8, 103.0, 101.8, 102.6)
    # a close below the shock low cancels it
    assert setups._news_shock_retest(_nsr_ctx(df := _nsr_frame([(104, 104, 99, 99.5), touch])), "BUY", {"H1": df}, MAN) is None
    # more than 8 candles later: expired
    wait = [(103.5, 103.8, 103.2, 103.5)] * 8
    df = _nsr_frame(wait + [touch])
    assert setups._news_shock_retest(_nsr_ctx(df), "BUY", {"H1": df}, MAN) is None
    df = _nsr_frame(wait[:7] + [touch])
    assert setups._news_shock_retest(_nsr_ctx(df), "BUY", {"H1": df}, MAN) is not None
    # stop more than max_risk x ATR away: skipped
    assert setups._news_shock_retest(_nsr_ctx(df), "BUY", {"H1": df}, {**MAN, "max_risk": 0.5}) is None


def test_news_shock_retest_fundamental_filter():
    from app.engine import setups
    df = _nsr_frame([(104.0, 104.3, 103.2, 103.4), (102.8, 103.0, 101.8, 102.6)])
    against = {"verdict": "opposes", "net": -2}
    assert setups._news_shock_retest(_nsr_ctx(df, news=against), "BUY", {"H1": df}, MAN) is None
    assert setups._news_shock_retest(_nsr_ctx(df, strength=-30), "BUY", {"H1": df}, MAN) is None
    assert setups._news_shock_retest(_nsr_ctx(df), "BUY", {"H1": df}, MAN) is not None          # no reading: allowed
    assert setups._news_shock_retest(_nsr_ctx(df), "BUY", {"H1": df}, {**MAN, "bias_filter": "must_agree"}) is None
    assert setups._news_shock_retest(_nsr_ctx(df, strength=25), "BUY", {"H1": df}, {**MAN, "bias_filter": "must_agree"})
    assert setups._news_shock_retest(_nsr_ctx(df, news=against), "BUY", {"H1": df}, {**MAN, "bias_filter": "off"})


def test_news_shock_retest_half_at_tp1_then_breakeven():
    import pandas as pd
    from datetime import datetime, timezone
    from app.engine.backtest import BTTrade, simulate_trade
    t = datetime(2026, 12, 1, tzinfo=timezone.utc)
    idx = pd.date_range(t, periods=4, freq="15min", tz="UTC")

    def run(rows):
        tr = BTTrade("EURUSD", t.isoformat(), "BUY", "News shock retest", "H1", "London", 80, "", {}, "", 100.0, 99.0,
                     [101.0, 102.5, 102.5], [1, 2.5, 2.5])
        m15 = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx[:len(rows)])
        simulate_trade(tr, "market", m15, t, t + pd.Timedelta(hours=1), None, {"tp_weights": [0.5, 0.0, 0.5]})
        return tr.gross_r
    assert run([(100, 101.1, 99.9, 101), (101, 101, 99.95, 100)]) == 0.5      # TP1, then back to entry
    assert run([(100, 101.1, 99.9, 101), (101, 102.6, 100.5, 102.5)]) == 1.75  # TP1 and TP2
    assert run([(100, 100.5, 98.9, 99)]) == -1.0


def test_news_shock_retest_builtin_off_presets():
    from app.engine import setups
    from app.instruments import INSTRUMENTS
    d = strat.duplicate_builtin("news_shock_retest", "NSR copy")
    assert d["base_params"]["shock_mult"] == 2.0 and d["base_params"]["bias_filter"] == "not_against"
    assert d["base_params"]["settings_mode"] == "per_pair" and d["base_params"]["breakeven"] is True
    assert "news_shock_retest" in strat.DEFAULT_OFF
    assert [setups.nsr_class(INSTRUMENTS[k]) for k in ("EURUSD", "XAUUSD", "XAGUSD", "BTCUSD")] == \
        ["FX", "GOLD", "INDEX", "CRYPTO"]


def test_news_shock_retest_v5_per_pair_table():
    from app.engine import setups
    from app.instruments import INSTRUMENTS
    eur, _ = setups.nsr_settings(INSTRUMENTS["EURUSD"], None)
    assert (eur["shock_mult"], eur["retr"], eur["tp1_r"], eur["tp2_r"]) == (1.75, 0.75, 2.5, 2.5)
    gbp, _ = setups.nsr_settings(INSTRUMENTS["GBPUSD"], {"table_tp_r": 3.0})
    assert (gbp["tp1_r"], gbp["tp2_r"]) == (1.0, 3.0)                 # TP1 override, table TP for the rest
    chf, why = setups.nsr_settings(INSTRUMENTS["CHFJPY"], {"use_alt": True})
    assert (chf["shock_mult"], chf["retr"]) == (1.75, 0.5) and "alternative" in why
    eur_alt, _ = setups.nsr_settings(INSTRUMENTS["EURUSD"], {"use_alt": True})
    assert eur_alt["shock_mult"] == 1.75                               # no alt for EURUSD: main preset
    assert setups.nsr_key("GER40") == "DE30" and setups.nsr_key("JPN225") == "JP225"
    assert setups.nsr_settings(INSTRUMENTS["GER40"], None)[0]["retr"] == 0.35
    other, why = setups.nsr_settings(INSTRUMENTS["BTCUSD"], {"shock_mult": 3.0})
    assert other["shock_mult"] == 3.0 and "not in the per-pair table" in why
    auto, _ = setups.nsr_settings(INSTRUMENTS["BTCUSD"], {"settings_mode": "asset_class"})
    assert auto["shock_mult"] == 2.5 and auto["hold_bars"] == 36


def test_news_shock_retest_v5_full_exit_breakeven_and_toggles():
    from app.engine import setups
    df = _nsr_frame([(104.0, 104.3, 103.2, 103.4), (103.4, 103.6, 102.6, 102.8), (102.8, 103.0, 101.8, 102.6)])
    ctx = _nsr_ctx(df)
    # table-style full exit: TP1 = TP2 closes everything there; break-even at half way (1.25R)
    s = setups._news_shock_retest(ctx, "BUY", {"H1": df}, {**MAN, "tp1_r": 2.5, "tp2_r": 2.5})
    r = s.entry - s.stop
    assert s.targets == [s.entry + 2.5 * r] * 3 and s.tp_weights == [1.0, 0.0, 0.0] and s.be_r == 1.25
    # 50/50 with TP1 before the break-even point: TP1 moves the stop, no separate trigger
    assert setups._news_shock_retest(ctx, "BUY", {"H1": df}, MAN).be_r is None
    assert setups._news_shock_retest(ctx, "BUY", {"H1": df}, {**MAN, "tp1_r": 2.5, "breakeven": False}).be_r is None
    assert setups._news_shock_retest(ctx, "BUY", {"H1": df}, {**MAN, "allow_long": False}) is None
    # backtest from: shocks before the date are ignored
    assert setups._news_shock_retest(ctx, "BUY", {"H1": df}, {**MAN, "backtest_from": "2026-12-04"}) is None
    assert setups._news_shock_retest(ctx, "BUY", {"H1": df}, {**MAN, "backtest_from": "2026-12-01"}) is not None


def test_news_shock_retest_breakeven_trigger_in_simulation():
    import pandas as pd
    from datetime import datetime, timezone
    from app.engine.backtest import BTTrade, simulate_trade
    t = datetime(2026, 12, 1, tzinfo=timezone.utc)
    idx = pd.date_range(t, periods=4, freq="15min", tz="UTC")

    def run(rows, be_r=1.25):
        tr = BTTrade("EURUSD", t.isoformat(), "BUY", "News shock retest", "H1", "London", 80, "", {}, "", 100.0, 99.0,
                     [102.5, 102.5, 102.5], [2.5, 2.5, 2.5])
        m15 = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx[:len(rows)])
        simulate_trade(tr, "market", m15, t, t + pd.Timedelta(hours=1), None,
                       {"tp_weights": [1.0, 0.0, 0.0], "be_r": be_r})
        return tr.gross_r
    up_back = [(100, 101.3, 99.9, 101), (101, 101, 98.9, 99)]
    assert run(up_back) == 0.0                     # reached 1.25R, then back through entry: break-even
    assert run(up_back, None) == -1.0              # without the trigger: full stop
    assert run([(100, 101.3, 98.9, 99)]) == -1.0   # same candle: stop is checked first
    assert run([(100, 101.3, 99.9, 101), (101, 102.6, 100.5, 102.5)]) == 2.5


def test_news_shock_defaults_match_the_v5_script():
    """Every input default of news_shock_retest_v5.pine that the app uses."""
    from app.engine import setups
    d = strat.NewsShockParams().model_dump()
    assert {k: d[k] for k in ("settings_mode", "use_alt", "table_tp_r", "breakeven", "be_at", "allow_long",
                              "allow_short", "shock_mult", "retr", "tp1_r", "tp2_r", "hold_bars", "react_w", "z_len",
                              "align_min", "atr_len", "body_min", "ignore_gaps", "gap_max", "arm_bars", "sl_buf",
                              "min_risk", "max_risk", "backtest_from")} == {
        "settings_mode": "per_pair", "use_alt": False, "table_tp_r": 2.5, "breakeven": True, "be_at": 0.5,
        "allow_long": True, "allow_short": True, "shock_mult": 2.0, "retr": 0.5, "tp1_r": 1.0, "tp2_r": 2.5,
        "hold_bars": 24, "react_w": 2.0, "z_len": 50, "align_min": 0.5, "atr_len": 14, "body_min": 0.5,
        "ignore_gaps": True, "gap_max": 1.0, "arm_bars": 8, "sl_buf": 0.1, "min_risk": 0.5, "max_risk": 3.0,
        "backtest_from": "2015-01-01"}
    assert all(setups.NSR_DEFAULTS[k] == v for k, v in d.items() if k in setups.NSR_DEFAULTS)
    assert len(setups.NSR_TABLE) == 29 and setups.NSR_TABLE_W == 2.0


def test_news_shock_v41_copies_keep_their_behaviour():
    p = strat.NewsShockParams.model_validate({"auto_preset": True, "shock_mult": 2.0})
    assert p.settings_mode == "asset_class"
    assert strat.NewsShockParams.model_validate({"auto_preset": False}).settings_mode == "manual"
    assert strat.NewsShockParams().settings_mode == "per_pair"
    assert strat.NewsShockParams().backtest_from == "2015-01-01"        # the script's "Backtest from" default
    import pytest
    with pytest.raises(Exception):
        strat.NewsShockParams(backtest_from="2026-13-40")


def test_session_sweep_only_with_the_trend():
    from app.engine import setups
    m15 = _sweep_frames(1)
    lv = [_lvl(102.0, "resistance", "H1 swing high")]
    against = _sweep_ctx(1, lv, h4_trend="bearish")
    assert setups._session_sweep_wm(against, "BUY", {"M15": m15}, {"pattern_tfs": ["M15"]}) is None
    assert setups._session_sweep_wm(against, "BUY", {"M15": m15}, {"pattern_tfs": ["M15"], "trend_tf": "off"})
    s = setups._session_sweep_wm(_sweep_ctx(1, lv), "BUY", {"M15": m15}, {"pattern_tfs": ["M15"]})
    assert s is not None and "With the H4 trend" in s.technical[-1]


# ------------------------------------------------- A.P.A (Advanced Price Action)
def _apa_case(choch=True, zone_mid_high=False, sweep=False, tf="H4", etf="M15"):
    """BUY case: H4 range 99-101 (equilibrium 100), unmitigated H4 bullish OB 99.4-99.6 in discount, M15 left
    the zone, tapped it 10 candles ago (low 99.50), then a bullish M15 CHOCH through 99.7 and an M15 FVG
    99.62-99.68 left by the move. Price now 99.80."""
    from types import SimpleNamespace as NS

    import numpy as np
    import pandas as pd
    from app.analysis.mtf import MTFResult
    from app.analysis.structure import Event, Swing, Zone
    from app.engine import setups
    from app.engine.risk import RiskConfig
    from app.instruments import INSTRUMENTS
    idx = pd.date_range("2026-12-08 00:00", "2026-12-09 13:45", freq="15min", tz="UTC")
    n = len(idx)
    close = np.full(n, 99.9)
    close[n - 10] = 99.52                       # the tap
    close[n - 9:n - 5] = [99.58, 99.62, 99.66, 99.72]
    close[n - 5:] = 99.80
    df = pd.DataFrame({"open": close, "close": close, "high": close + 0.02, "low": close - 0.02, "volume": 1.0},
                      index=idx)
    zone = Zone("bullish_ob", 100.6, 100.4, 5, "2026-12-07T08:00:00+00:00") if zone_mid_high else \
        Zone("bullish_ob", 99.6, 99.4, 5, "2026-12-07T08:00:00+00:00")
    h4 = NS(trend="bullish", order_blocks=[zone], fvgs=[],
            swings=[Swing(1, "", 99.0, "low"), Swing(8, "", 101.0, "high")])
    events = [Event("CHOCH", "bullish", n - 5, idx[n - 5].isoformat(), 99.7)] if choch else []
    if sweep:
        events.insert(0, Event("SWEEP", "bullish", n - 10, idx[n - 10].isoformat(), 99.55, "sweep of a low"))
    m15 = NS(events=events, fvgs=[Zone("bullish_fvg", 99.68, 99.62, n - 6, idx[n - 6].isoformat())], order_blocks=[])
    mtf = MTFResult()
    mtf.bias = "bullish"
    mtf.structures.update({tf: h4, etf: m15})
    mtf.indicators.update({tf: {"atr": 0.5}, etf: {"atr": 0.05}})
    ctx = setups.Context(INSTRUMENTS["EURUSD"], mtf, [], 99.8, 0.0001,
                         datetime(2026, 12, 9, 14, 0, tzinfo=timezone.utc), "London", 1.0, None, None, RiskConfig())
    return setups, ctx, {etf: df}


def test_apa_poi_tap_then_m15_choch_gives_an_actionable_buy():
    setups, ctx, frames = _apa_case()
    s = setups._apa(ctx, "BUY", frames)
    assert s is not None and s.status == "actionable" and s.order_type == "limit"
    assert s.entry == pytest.approx(99.68) and s.entry_zone == (99.62, 99.68)
    assert s.stop == pytest.approx(99.50 - 0.005)                # tap extreme minus 0.1x M15 ATR
    assert any("discount" in x for x in s.technical) and any("POI tapped" in x for x in s.technical)
    poi = setups._apa(ctx, "BUY", frames, {"stop_at": "poi"})
    assert poi.stop == pytest.approx(99.4 - 0.005)
    assert setups._apa(ctx, "SELL", frames) is None              # no bearish POI


def test_apa_waits_for_the_choch_and_respects_discount_and_sweep():
    setups, ctx, frames = _apa_case(choch=False)
    s = setups._apa(ctx, "BUY", frames)
    assert s.status == "pending_confirmation" and s.entry == 99.6
    setups, ctx, frames = _apa_case()
    assert setups._apa(ctx, "BUY", frames, {"require_sweep": True}).status == "pending_confirmation"
    setups, ctx, frames = _apa_case(sweep=True)
    assert setups._apa(ctx, "BUY", frames, {"require_sweep": True}).status == "actionable"
    setups, ctx, frames = _apa_case(zone_mid_high=True)
    ctx.price = 100.8
    assert setups._apa(ctx, "BUY", frames) is None               # POI in the premium half
    assert setups._apa(ctx, "BUY", frames, {"discount_only": False}) is not None


def test_apa_is_a_switched_off_builtin_with_params():
    assert "apa" in strat.BUILTIN and "apa" in strat.DEFAULT_OFF and "apa" not in strat.SELF_DIRECTED_KEYS
    d = strat.duplicate_builtin("apa", "APA copy")
    cs = strat.CustomStrategy.model_validate({**d, "base_params": {**d["base_params"], "poi_tf": "H1"}})
    assert cs.base == "apa" and cs.base_params["poi_tf"] == "H1"
    with pytest.raises(ValidationError):
        strat.CustomStrategy.model_validate({**d, "base_params": {"poi_tf": "M5"}})


def test_apa_ltf_uses_an_h1_poi_and_an_m5_choch():
    setups, ctx, frames = _apa_case(tf="H1", etf="M5")
    s = setups._apa_ltf(ctx, "BUY", frames)
    assert s.status == "actionable" and s.entry_timeframe == "M5" and s.entry == pytest.approx(99.68)
    assert s.stop == pytest.approx(99.50 - 0.005) and s.expiry == ctx.now + timedelta(hours=2)
    assert any("H1 order block" in x for x in s.technical) and "M5" in s.confirmation
    assert setups._apa(ctx, "BUY", frames) is None                # the H4/M15 version has no data here
    assert setups._apa(ctx, "BUY", frames, {"poi_tf": "H1", "entry_tf": "M5"}).entry == s.entry


def test_apa_ltf_is_a_switched_off_builtin_that_loads_m5():
    from app.engine.backtest import needs_m5
    assert "apa_ltf" in strat.DEFAULT_OFF and "apa_ltf" in BUILDERS
    assert strat.BASE_PARAMS["apa_ltf"]().model_dump()["entry_tf"] == "M5"
    assert needs_m5({"builtins": ["apa_ltf"]}) and not needs_m5({"builtins": ["apa"]})
    d = strat.duplicate_builtin("apa", "APA on M5")
    assert needs_m5({"custom": [{**d, "base_params": {**d["base_params"], "entry_tf": "M5"}}]})


def test_apa_mtf_uses_an_h1_poi_and_an_m15_choch():
    from app.engine.backtest import needs_m5
    setups, ctx, frames = _apa_case(tf="H1", etf="M15")
    s = setups._apa_mtf(ctx, "BUY", frames)
    assert s.status == "actionable" and s.entry_timeframe == "M15" and s.entry == pytest.approx(99.68)
    assert s.expiry == ctx.now + timedelta(hours=3) and any("H1 order block" in x for x in s.technical)
    assert setups._apa(ctx, "BUY", frames) is None                # H4 POI: no data here
    assert setups._apa_ltf(ctx, "BUY", frames) is None            # M5 entry: no data here
    assert "apa_mtf" in strat.DEFAULT_OFF and not needs_m5({"builtins": ["apa_mtf"]})
    assert strat.CustomStrategy.model_validate(strat.duplicate_builtin("apa_mtf", "copy")).base_params["poi_tf"] == "H1"


def _mtf_frames(n=8000, drift=0.000012, sign=1):
    import numpy as np
    import pandas as pd
    idx = pd.date_range("2026-01-05", periods=n, freq="15min", tz="UTC")
    x = np.arange(n)
    mid = 1.1 + sign * drift * x + 0.003 * np.sin(x / 40.0) + 0.0006 * np.sin(x / 5.0)   # trend, pullbacks, LTF swings
    m15 = pd.DataFrame({"open": np.r_[mid[0], mid[:-1]], "close": mid}, index=idx)
    m15["high"] = m15[["open", "close"]].max(axis=1) + 0.0001
    m15["low"] = m15[["open", "close"]].min(axis=1) - 0.0001
    m15["volume"] = 1.0
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    return {"M15": m15, "H1": m15.resample("1h").agg(agg), "H4": m15.resample("4h").agg(agg),
            "D1": m15.resample("1D").agg(agg), "W1": m15.resample("W-MON").agg(agg)}


def _mtf_ctx(frames, t, event_risk=None):
    from app.analysis import levels as levels_mod
    from app.analysis.mtf import analyse_frames
    from app.engine import setups
    from app.engine.risk import RiskConfig
    from app.instruments import INSTRUMENTS
    fr = {tf: df[df.index + _bar(tf) <= t] for tf, df in frames.items()}
    mtf = analyse_frames(fr)
    atr_d1 = mtf.indicators.get("D1", {}).get("atr") or 0.005
    inst = INSTRUMENTS["EURUSD"]
    lv = levels_mod.detect(inst, fr, mtf.structures, atr_d1, t.to_pydatetime())
    price = float(fr["M15"]["close"].iloc[-1])
    return setups.Context(inst, mtf, lv, price, 0.00008, t.to_pydatetime(), "London", 1.0, None, event_risk,
                          RiskConfig()), fr


def _bar(tf):
    import pandas as pd
    return {"M15": pd.Timedelta(minutes=15), "H1": pd.Timedelta(hours=1), "H4": pd.Timedelta(hours=4),
            "D1": pd.Timedelta(days=1), "W1": pd.Timedelta(weeks=1)}[tf]


def _mtf_hits(sign=1, **params):
    from app.engine import setups
    frames = _mtf_frames(sign=sign)
    hits = []
    for t in frames["H1"].index[-400::3]:
        ctx, fr = _mtf_ctx(frames, t)
        for side in ("BUY", "SELL"):
            s = setups._mtf_alignment(ctx, side, fr, params)
            if s:
                hits.append((ctx, fr, s))
    return hits


def test_mtf_alignment_only_trades_with_the_higher_timeframe():
    up = _mtf_hits(1)
    assert up and all(s.direction == "BUY" for _, _, s in up)          # dips bought, never sold
    down = _mtf_hits(-1)
    assert down and all(s.direction == "SELL" for _, _, s in down)
    for ctx, _, s in up:
        assert s.setup_type == "Timeframe alignment" and s.status == "actionable" and s.entry_timeframe == "M15"
        assert s.stop < s.entry
        assert any("H1 pullback" in line for line in s.technical)
        h1_atr = ctx.mtf.indicators["H1"]["atr"]
        assert s.entry - s.stop < 3 * h1_atr                           # tight LTF stop


def test_mtf_alignment_stands_aside_for_news_and_ranges():
    from app.engine import setups
    ctx, fr, s = _mtf_hits(1)[0]
    ctx.event_risk = [{"currency": "USD", "title": "CPI", "time_wat": "14:30"}]
    assert setups._mtf_alignment(ctx, s.direction, fr) is None
    assert setups._mtf_alignment(ctx, s.direction, fr, {"news_blackout": False}) is not None
    ctx.event_risk = None
    ctx.mtf.structures["H4"].trend = "ranging"
    assert setups._mtf_alignment(ctx, s.direction, fr) is None


def test_mtf_alignment_targets_are_higher_timeframe_levels():
    from app.analysis.levels import Level
    from app.engine import setups
    ctx, fr, s = _mtf_hits(1)[0]
    risk = s.entry - s.stop
    mk = lambda px, src: Level(px, "resistance", "major", src, "", "", "")
    ctx.levels = [mk(s.entry + 2.5 * risk, "H1 swing cluster (3 touches)"),
                  mk(s.entry + 3 * risk, "H4 swing cluster (2 touches)"),
                  mk(s.entry + 5 * risk, "Previous week high")]
    tps, src = setups.htf_targets(ctx, {}, "BUY", s.entry, s.stop, "H4")
    assert len(tps) == 3 and "H4 swing cluster" in src[0] and "Previous week high" in src[1]
    assert all("H1" not in x for x in src)                              # H1 levels are not HTF targets
    ctx.levels, ctx.mtf.structures = [], {}                            # no HTF level at all: standard targets
    assert setups.htf_targets(ctx, {}, "BUY", s.entry, s.stop, "H4") == ([], [])


def test_mtf_alignment_is_a_switched_off_builtin_with_presets():
    from app.engine import backtest, setups
    d = strat.duplicate_builtin("mtf_alignment", "Alignment copy")
    assert d["direction"] == "both" and d["base_params"]["preset"] == "intraday"
    assert "mtf_alignment" in strat.DEFAULT_OFF and "mtf_alignment" in setups.SELF_DIRECTED
    assert setups.MTF_PRESETS["swing"] == ("W1", "D1", "H4") and setups.MTF_PRESETS["scalp"] == ("H1", "M15", "M5")
    scalp = {**d, "base_params": {**d["base_params"], "preset": "scalp"}}
    assert backtest.needs_m5({"custom": [scalp]}) and not backtest.needs_m5({"custom": [d]})
    with pytest.raises(ValidationError):
        strat.CustomStrategy.model_validate({**d, "base_params": {"preset": "monthly"}})


def test_strategy_key_from_payload_or_setup_type():
    from app.engine.strategies import strategy_key, strategy_label
    assert strategy_key("anything", {"strategy": "apa"}) == "apa"
    assert strategy_key("Custom: Gold scalp") == "custom:Gold scalp"
    assert strategy_key("Trend pullback to supply") == "zone_pullback"
    assert strategy_key("News shock retest") == "news_shock_retest"
    assert strategy_key("Timeframe alignment") == "mtf_alignment"
    assert strategy_key("Something else") is None
    assert strategy_label("custom:Gold scalp") == "Custom: Gold scalp"
    assert strategy_label("sweep_mss") == "Liquidity sweep + market structure shift"


# ------------------------------------------------- MTF trend pullback & breakdown
_PBD_CACHE: dict = {}


def _pbd_hits(sign=1, **params):
    from app.engine import setups
    key = (sign, tuple(sorted(params.items())))
    if key not in _PBD_CACHE:
        frames = _mtf_frames(sign=sign)
        hits = []
        for t in frames["H1"].index[-300::3]:
            ctx, fr = _mtf_ctx(frames, t)
            for side in ("BUY", "SELL"):
                s = setups._mtf_pullback_breakdown(ctx, side, fr, {"require_d1": False, **params})
                if s:
                    hits.append((ctx, fr, s))
        _PBD_CACHE[key] = hits
    return _PBD_CACHE[key]


def test_pbd_sells_rallies_in_a_downtrend_and_buys_dips_in_an_uptrend():
    for sign, side in ((1, "BUY"), (-1, "SELL")):
        hits = _pbd_hits(sign)
        assert hits and all(s.direction == side for _, _, s in hits)
        kinds = {s.setup_type for _, _, s in hits}
        assert kinds == {"MTF trend pullback", "MTF breakdown retest"}
        for ctx, fr, s in hits:
            sg = 1 if side == "BUY" else -1
            assert (s.entry - s.stop) * sg > 0 and s.min_rr == 1.3 and s.tp_weights == [0.5, 0.0, 0.5]
            mid = sum(s.entry_zone) / 2
            if s.order_type == "limit":
                assert s.entry == pytest.approx(mid)            # R:R is measured from the middle of the entry zone
            assert s.rr[0] >= 1.3 and s.targets[1] == s.targets[2]
            assert s.close_by is not None and s.close_by.astimezone(setups_wat()).strftime("%a %H:%M") == "Fri 20:00"
            assert s.expiry <= s.close_by
            assert any("Lagos" in line for line in s.technical)


def _pbd_first(sign=-1):
    import copy
    return copy.deepcopy(_pbd_hits(sign)[0])          # tests below mutate the context


def setups_wat():
    from zoneinfo import ZoneInfo
    return ZoneInfo("Africa/Lagos")


def test_pbd_pullback_needs_a_rejection_close_not_a_touch():
    for ctx, fr, s in _pbd_hits(-1):
        if s.setup_type != "MTF trend pullback":
            continue
        m15 = fr["M15"].tail(4)
        close_px, edge = s.entry_zone                             # sells: rejection close .. zone bottom
        c = m15[(m15["close"] - close_px).abs() < 1e-12]
        assert len(c) and (c["high"] >= edge).all() and (c["close"] < edge).all()


def test_pbd_breakdown_enters_on_the_retest_of_the_broken_level():
    for ctx, fr, s in _pbd_hits(-1):
        if s.setup_type != "MTF breakdown retest":
            continue
        bottom, top = s.entry_zone
        h1 = fr["H1"].tail(13)
        broke = (h1["close"] < bottom) & (h1["close"].shift() >= bottom)
        assert broke.any()                                        # a 1H close beyond the level
        assert s.stop > top                                       # stop beyond the level and the breakout candle
        assert ctx.price <= top                                   # not reclaimed


def test_pbd_filters_stand_aside():
    from app.engine import setups
    ctx, fr, s = _pbd_first()
    p = {"require_d1": False}
    run = lambda: setups._mtf_pullback_breakdown(ctx, s.direction, fr, p)
    assert run() is not None
    now = ctx.now
    ctx.calendar = [{"currency": "JPY", "title": "CPI y/y", "time": (now + timedelta(minutes=45)).isoformat()}]
    assert run() is None                                          # within an hour before high-impact news
    ctx.calendar = [{"currency": "JPY", "title": "CPI y/y", "time": (now - timedelta(minutes=5)).isoformat()}]
    if (now - timedelta(minutes=5)).hour == now.hour:
        assert run() is None                                      # the 1H candle with the release is still open
    ctx.calendar = [{"currency": "CHF", "title": "SNB Policy Rate", "time": (now + timedelta(hours=5)).isoformat()}]
    got = run()
    assert got is not None and got.close_by == now + timedelta(hours=4) and "SNB Policy Rate" in got.close_reason
    ctx.calendar = None
    ctx.mtf.structures["D1"].trend = "ranging"
    assert setups._mtf_pullback_breakdown(ctx, s.direction, fr) is None    # require_d1: no daily trend, stand aside


def test_pbd_counter_trend_is_half_size_and_optional():
    from app.engine import setups
    ctx, fr, s = _pbd_first()
    ctx.mtf.structures["D1"].trend = "bullish"                    # H4 broke down against an up-trending daily
    got = setups._mtf_pullback_breakdown(ctx, s.direction, fr)
    assert got is not None and got.size_mult == 0.5 and any("Counter-trend" in x for x in got.technical)
    assert setups._mtf_pullback_breakdown(ctx, s.direction, fr, {"counter_trend": False}) is None


def test_pbd_time_rules():
    from app.engine import setups
    utc = timezone.utc
    assert setups.london_open_window(datetime(2026, 12, 18, 8, 10, tzinfo=utc))       # 09:10 Lagos in winter
    assert not setups.london_open_window(datetime(2026, 12, 18, 8, 40, tzinfo=utc))
    assert setups.london_open_window(datetime(2026, 7, 15, 7, 10, tzinfo=utc))         # 08:10 BST in summer
    assert setups.friday_flat_time(datetime(2026, 12, 16, 9, tzinfo=utc)) == datetime(2026, 12, 18, 19, tzinfo=utc)
    assert setups.holiday_week(datetime(2026, 12, 28, tzinfo=utc)) and not setups.holiday_week(datetime(2026, 12, 18, tzinfo=utc))
    assert setups.is_cb_decision("BOJ Policy Rate") and setups.is_cb_decision("Federal Funds Rate")
    assert setups.is_cb_decision("SNB Monetary Policy Assessment") and setups.is_cb_decision("Main Refinancing Rate")
    assert not setups.is_cb_decision("CPI m/m")


def test_pbd_friday_cutoff_and_holiday_half_size():
    from app.engine import setups
    ctx, fr, s = _pbd_first()
    ctx.now = datetime(2026, 12, 18, 16, 30, tzinfo=timezone.utc)   # Friday 17:30 Lagos
    assert setups._mtf_pullback_breakdown(ctx, s.direction, fr, {"require_d1": False}) is None
    ctx.now = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)       # Christmas week, Tuesday
    got = setups._mtf_pullback_breakdown(ctx, s.direction, fr, {"require_d1": False, "holiday": "skip"})
    assert got is None


def test_pbd_is_a_switched_off_builtin_with_validated_settings():
    from app.engine import setups
    d = strat.duplicate_builtin("mtf_pullback_breakdown", "CHFJPY pullbacks")
    assert d["direction"] == "both" and d["entry_timeframe"] == "M15" and d["base_params"]["tp1_min_rr"] == 1.3
    assert "mtf_pullback_breakdown" in strat.DEFAULT_OFF and "mtf_pullback_breakdown" in setups.SELF_DIRECTED
    assert strat.strategy_key("MTF breakdown retest") == "mtf_pullback_breakdown"
    with pytest.raises(ValidationError):
        strat.CustomStrategy.model_validate({**d, "base_params": {"tp1_min_rr": 3, "tp2_min_rr": 2}})
    with pytest.raises(ValidationError):
        strat.CustomStrategy.model_validate({**d, "base_params": {"asian_hours": "sometimes"}})


# ------------------------------------------------- BOS + CHOCH pullback
def _bcp_case(sign=1, trend=None, h1=None, m5=None, m15=None, price=None, m5_edit=None):
    """Hand-made structure at Wed 12:00 UTC, mirrored for sells. H1 BOS closed 07:00; M15 CHOCH against the trend
    closed 09:15; M5 CHOCH with the trend closed 11:40. Pullback low 1.0950, entry candle close 1.1000."""
    import pandas as pd
    from app.analysis.mtf import MTFResult
    from app.analysis.structure import Event, Structure
    from app.engine import setups
    from app.engine.risk import RiskConfig
    from app.instruments import INSTRUMENTS
    now = pd.Timestamp("2026-12-02 12:00", tz="UTC")
    px = lambda x: 1.1 + sign * (x - 1.1)
    frames = {}
    for tf, n in (("H1", 100), ("H4", 100), ("M15", 200), ("M5", 200)):
        step = setups._TF_DELTA[tf]
        idx = pd.date_range(end=now - step, periods=n, freq=step)
        df = pd.DataFrame({"open": px(1.1), "high": px(1.1) + 0.0005, "low": px(1.1) - 0.0005, "close": px(1.1),
                           "volume": 1.0}, index=idx)
        frames[tf] = df
    col = "low" if sign > 0 else "high"
    frames["M5"].loc[now - pd.Timedelta(hours=1, minutes=30), col] = px(1.095)       # the pullback's extreme
    frames["M5"].loc[now - pd.Timedelta(hours=8), col] = px(1.08)                     # before the BOS: must not count
    if m5_edit:
        frames["M5"].loc[pd.Timestamp(m5_edit[0], tz="UTC"), col] = px(m5_edit[1])
    name = {1: ("bullish", "bearish"), -1: ("bearish", "bullish")}[sign]

    def events(tf, spec):
        out = []
        for kind, side, opened in spec:
            t = pd.Timestamp(f"2026-12-02 {opened}", tz="UTC")
            out.append(Event(kind, name[side], frames[tf].index.get_loc(t), t.isoformat(), px(1.099)))
        return out
    W, A = 0, 1                                             # with / against the trend
    spec = {"H1": h1 or [("BOS", W, "06:00")], "H4": [],
            "M15": m15 if m15 is not None else [("CHOCH", A, "09:00")],
            "M5": m5 if m5 is not None else [("CHOCH", W, "11:35")]}
    mtf = MTFResult()
    for tf in frames:
        t = {"H1": name[0], "H4": name[0], **(trend or {})}.get(tf, "ranging")
        mtf.structures[tf] = Structure(t, 1.0, events=events(tf, spec[tf]))
        mtf.indicators[tf] = {"atr": 0.001}
    ctx = setups.Context(INSTRUMENTS["EURUSD"], mtf, [], px(price or 1.1005), 0.00008, now.to_pydatetime(), "London",
                         1.0, None, None, RiskConfig())
    return ctx, frames


def _bcp(case, direction="BUY", **params):
    from app.engine import setups
    return setups._bos_choch_pullback(case[0], direction, case[1], params)


@pytest.mark.parametrize("sign, side, other", [(1, "BUY", "SELL"), (-1, "SELL", "BUY")])
def test_bos_choch_enters_on_the_second_choch(sign, side, other):
    case = _bcp_case(sign)
    s = _bcp(case, side)
    assert s and s.status == "actionable" and s.entry_timeframe == "M5"
    assert s.entry == pytest.approx(1.1) and s.order_type == "limit"          # price ran on: wait at the close
    assert (s.entry - s.stop) * sign == pytest.approx(0.005 + 0.00016)        # pullback extreme + 2x spread
    assert "H1" in s.technical[1] and "M15" in s.technical[2] and "M5" in s.technical[3]
    assert _bcp(case, other) is None


def test_bos_choch_needs_every_step_in_order():
    A, W = 1, 0
    assert _bcp(_bcp_case(h1=[("CHOCH", W, "06:00")])) is None                # an H1 CHOCH is not a BOS
    assert _bcp(_bcp_case(h1=[("BOS", W, "06:00"), ("CHOCH", A, "10:00")])) is None      # structure broke since
    assert _bcp(_bcp_case(h1=[("BOS", W, "09:00")])) is None                  # pullback CHOCH came before the BOS closed
    assert _bcp(_bcp_case(m15=[])) is None                                    # no pullback CHOCH
    assert _bcp(_bcp_case(m5=[])) is None                                     # no entry CHOCH yet
    assert _bcp(_bcp_case(m5=[("CHOCH", W, "10:30")])) is None                # entry too old
    assert _bcp(_bcp_case(m5=[("CHOCH", W, "11:20"), ("CHOCH", A, "11:50")])) is None    # entry reversed
    assert _bcp(_bcp_case(price=1.094)) is None                               # price already beyond the stop
    assert _bcp(_bcp_case(m5_edit=("2026-12-02 11:45", 1.094))) is None       # stopped out after the entry candle
    # A newer BOS printed after the pullback: the earlier one still anchors the sequence.
    assert _bcp(_bcp_case(h1=[("BOS", W, "06:00"), ("BOS", W, "11:00")])) is not None


def test_bos_choch_timeframe_combinations():
    A, W = 1, 0
    case = _bcp_case()
    assert _bcp(case, trend_tfs=["H1", "H4"]) is not None
    assert _bcp(_bcp_case(trend={"H4": "ranging"}), trend_tfs=["H1", "H4"]) is None     # all ticked must agree
    assert _bcp(_bcp_case(trend={"H4": "ranging"})) is not None                         # H4 not ticked: ignored
    assert _bcp(case, bos_tfs=["H4"]) is None and _bcp(case, bos_tfs=["H1", "H4"]) is not None
    assert _bcp(case, pullback_tfs=["M5"]) is None and _bcp(case, entry_tfs=["M15"]) is None
    assert _bcp(case, pullback_tfs=["M15"], entry_tfs=["M5"]) is not None
    m15_only = _bcp_case(m5=[], m15=[("CHOCH", A, "09:00"), ("CHOCH", W, "11:30")])
    assert _bcp(m15_only, pullback_tfs=["M15"], entry_tfs=["M15"]).entry_timeframe == "M15"
    assert _bcp(case, bos_within_bars=3) is None


def test_bos_choch_settings_and_m5_history():
    from app.engine import backtest, setups
    key = "bos_choch_pullback"
    assert key in strat.DEFAULT_OFF and key in setups.SELF_DIRECTED and key in strat.SELF_DIRECTED_KEYS
    d = strat.duplicate_builtin(key, "Gold BOS")
    assert d["direction"] == "both" and d["base_params"]["trend_tfs"] == ["H1"]
    m15 = {"pullback_tfs": ["M15"], "entry_tfs": ["M15"]}
    assert backtest.needs_m5({"builtins": [key]}) and backtest.needs_m5({"custom": [d]})
    assert not backtest.needs_m5({"builtins": [key], "builtin_params": {key: m15}})
    assert not backtest.needs_m5({"custom": [{**d, "base_params": {**d["base_params"], **m15}}]})
    for bad in ({"trend_tfs": []}, {"trend_tfs": ["M15"]}, {"entry_tfs": ["H1"]}):
        with pytest.raises(ValidationError):
            strat.CustomStrategy.model_validate({**d, "base_params": bad})


# ------------------------------------------------- BOS + CHOCH reverse
def _bcp_set(key, **params):
    return strat.StrategySet(builtins=[key], builtin_params={key: {"stop_at": "structure", **params}})


@pytest.mark.parametrize("sign", [1, -1])
def test_bos_choch_reverse_mirrors_the_original(sign):
    from app.engine import setups
    ctx, frames = _bcp_case(sign)
    orig = setups.generate(ctx, frames, _bcp_set("bos_choch_pullback"))
    rev = setups.generate(ctx, frames, _bcp_set("bos_choch_reverse"))
    assert len(orig) == len(rev) == 1
    o, r = orig[0], rev[0]
    assert {o.direction, r.direction} == {"BUY", "SELL"} and r.strategy == "bos_choch_reverse"
    assert (r.entry, r.stop, set(r.targets)) == (o.entry, o.targets[0], {o.stop})
    assert (o.order_type, r.order_type) == ("limit", "stop")
    assert r.rr[0] == pytest.approx(1 / o.rr[0], abs=0.01) and r.rejected_reason == o.rejected_reason
    assert r.score == o.score and r.min_rr == 0                      # same gates and score as the original
    # A copy limited to one side means the side actually traded.
    d = {**strat.duplicate_builtin("bos_choch_reverse", "Rev copy", {"params": {"stop_at": "structure"}}), "direction": r.direction.lower()}
    copy = setups.generate(ctx, frames, strat.StrategySet(builtins=[], custom=[strat.CustomStrategy.model_validate(d)]))
    assert [(c.direction, c.entry, c.stop) for c in copy] == [(r.direction, r.entry, r.stop)]


def test_bos_choch_reverse_wins_where_the_original_loses():
    import pandas as pd
    from app.engine import setups
    ctx, frames = _bcp_case(1)
    pair = [setups.generate(ctx, frames, _bcp_set(k))[0]
            for k in ("bos_choch_pullback", "bos_choch_reverse")]

    def play(path):
        idx = pd.date_range(ctx.now, periods=len(path), freq="15min")
        df = pd.DataFrame({"open": path, "high": [p + 0.0001 for p in path], "low": [p - 0.0001 for p in path],
                           "close": path}, index=idx)
        out = []
        for s in pair:
            t = bt.BTTrade("EURUSD", "", s.direction, "", "M5", "", 80, "", {}, "", s.entry, s.stop, s.targets, s.rr)
            bt.simulate_trade(t, s.order_type, df, ctx.now, s.expiry)
            out.append(t)
        return out
    o, r = play([1.1005, 1.1, 1.097, 1.0940])                        # fills, then hits the original's stop
    assert o.gross_r == -1 and r.gross_r == pytest.approx(r.rr[0], abs=0.01)
    o, r = play([1.1005, 1.1, 1.105, pair[0].targets[0] + 0.0005])   # fills, then reaches the original's TP1
    assert o.gross_r > 0 and r.gross_r == -1
    o, r = play([1.1005, pair[0].targets[0] + 0.0005])               # never comes back: neither trade opens
    assert not o.triggered and not r.triggered


# ------------------------------------------------- BOS + CHOCH stop and R:R settings
def _lv(price, top=None, bottom=None):
    from app.analysis.levels import Level
    return Level(price, "support", "intraday", "H1 swing cluster (2 touches)", "", "", "", top, bottom)


def _bcp_run(sign, key, levels, **params):
    """Entry 1.1000, H1 ATR 0.0010, wide stop beyond 1.0950, price 1.1005 (all mirrored when sign is -1)."""
    from app.engine import setups
    ctx, frames = _bcp_case(sign)
    px = lambda x: None if x is None else 1.1 + sign * (x - 1.1)
    ctx.levels = [_lv(px(p), *((px(t), px(b)) if sign > 0 else (px(b), px(t)))) for p, t, b in levels]
    out = setups.generate(ctx, frames, _bcp_set(key, **params))
    return out[0] if out else None


@pytest.mark.parametrize("sign", [1, -1])
def test_stop_goes_beyond_the_nearest_key_level(sign):
    key = "bos_choch_pullback"
    levels = [(1.0998, None, None), (1.0985, 1.0987, 1.0983), (1.0970, None, None)]
    dist = lambda s: (s.entry - s.stop) * sign
    s = _bcp_run(sign, key, levels, stop_at="key_level")
    assert dist(s) == pytest.approx(0.0017 + 0.00016)          # 1.0998 is noise; the zone counts from its far edge
    assert "key level 1.09" in s.invalidation or "key level 1.10" in s.invalidation
    assert dist(_bcp_run(sign, key, levels, stop_at="key_level", min_stop_atr=2)) == pytest.approx(0.003 + 0.00016)
    assert dist(_bcp_run(sign, key, [(1.09, None, None)], stop_at="key_level")) == pytest.approx(0.005 + 0.00016)
    assert dist(_bcp_run(sign, key, levels, stop_at="pips", stop_pips=12)) == pytest.approx(0.0012)
    assert _bcp_run(sign, key, levels, max_stop_atr=3) is None       # the wide stop is 5.2x ATR
    assert _bcp_run(sign, key, levels, stop_at="key_level", max_stop_atr=3) is not None


@pytest.mark.parametrize("sign", [1, -1])
def test_reverse_stop_and_rr_settings(sign):
    key, dist = "bos_choch_reverse", lambda s: (s.stop - s.entry) * sign
    levels = [(1.1004, None, None), (1.1020, None, None), (1.1060, None, None)]     # price 1.1005 broke the first
    wide = _bcp_run(sign, key, levels)
    s = _bcp_run(sign, key, levels, stop_at="key_level", min_stop_atr=0)
    assert dist(s) == pytest.approx(0.0020 + 0.00016) and dist(s) < dist(wide)
    assert s.targets == wide.targets and s.rr[0] > wide.rr[0] and s.score == wide.score
    s = _bcp_run(sign, key, levels, stop_at="key_level", rr=1.5)
    assert s.rr == [1.5] * 3 and (s.entry - s.targets[0]) * sign == pytest.approx(1.5 * dist(s))
    assert "farther" in _bcp_run(sign, key, levels, max_stop_atr=1).rejected_reason
    assert "already beyond" in _bcp_run(sign, key, levels, stop_at="pips", stop_pips=3).rejected_reason


def test_rr_setting_replaces_the_automatic_targets():
    levels = [(1.0985, None, None)]
    for rr in (1.0, 3.0):                                             # 1:1 is below the account minimum of 1:2
        s = _bcp_run(1, "bos_choch_pullback", levels, stop_at="key_level", rr=rr)
        assert s.rr == [rr] * 3 and len(set(s.targets)) == 1 and s.rejected_reason is None
    d = strat.duplicate_builtin("bos_choch_reverse", "Rev RR")
    assert d["base_params"]["rr"] is None and d["base_params"]["stop_at"] == "key_level"
    d["targets"] = {"type": "fixed_rr", "rr": 2}                      # a copy's own R:R applies to the reverse trade
    from app.engine import setups
    ctx, frames = _bcp_case(1)
    out = setups.generate(ctx, frames, strat.StrategySet(builtins=[], custom=[strat.CustomStrategy.model_validate(d)]))
    assert out[0].direction == "SELL" and out[0].rr == [2.0] * 3
    for bad in ({"rr": 0}, {"stop_at": "tap"}, {"stop_pips": 0}):
        with pytest.raises(ValidationError):
            strat.CustomStrategy.model_validate({**d, "base_params": bad})
