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
