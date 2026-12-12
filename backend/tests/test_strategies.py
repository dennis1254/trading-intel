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
