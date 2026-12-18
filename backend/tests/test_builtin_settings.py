"""Editing a built-in strategy's settings in place, and auto-trading following a strategy's own exits."""
from datetime import datetime, timezone

import pytest

from app.engine import setups
from app.engine import strategies as strat
from app.execution import strategy_exits
from app.instruments import INSTRUMENTS


def _client(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("API_TOKEN", "tok")
    from app.api import main
    return TestClient(main.app), main


def test_edit_and_reset_builtin_settings(monkeypatch, tmp_path):
    client, main = _client(monkeypatch, tmp_path)
    h = {"X-API-Token": "tok"}
    with client as c:
        row = next(b for b in c.get("/api/strategies").json()["builtin"] if b["key"] == "news_shock_retest")
        assert not row["edited"] and row["params"] == row["default_params"] and not row["follow_exits"]
        body = {"params": {**row["params"], "table_tp_r": 3.0, "pair_table": {"eurusd": {"shock": 2.0, "retr": 0.6}}},
                "follow_exits": True}
        assert c.put("/api/strategies/builtin/news_shock_retest/settings", json=body).status_code == 401
        assert c.put("/api/strategies/builtin/nope/settings", headers=h, json=body).status_code == 404
        bad = c.put("/api/strategies/builtin/news_shock_retest/settings", headers=h,
                    json={"params": {"table_tp_r": 99}})
        assert bad.status_code == 422 and "table_tp_r" in bad.json()["detail"]
        r = c.put("/api/strategies/builtin/news_shock_retest/settings", headers=h, json=body).json()
        assert r["edited"] and r["follow_exits"] and r["params"]["pair_table"]["EURUSD"]["shock"] == 2.0
        row = next(b for b in c.get("/api/strategies").json()["builtin"] if b["key"] == "news_shock_retest")
        assert row["edited"] and row["params"]["table_tp_r"] == 3.0
        active = strat.load_active(main.rt.sf)
        assert active.builtin_params["news_shock_retest"]["table_tp_r"] == 3.0
        assert active.follow_exits == ["news_shock_retest"]
        assert strat.StrategySet.from_config(active.to_config()).builtin_params == active.builtin_params
        # a copy starts from your edited settings
        copy = c.post("/api/strategies/duplicate/news_shock_retest", headers=h).json()["definition"]
        assert copy["base_params"]["table_tp_r"] == 3.0 and copy["follow_exits"]
        assert c.delete("/api/strategies/builtin/news_shock_retest/settings", headers=h).json()["edited"] is False
        active = strat.load_active(main.rt.sf)
        assert active.builtin_params == {} and active.follow_exits == []


def test_builtins_run_with_your_settings(monkeypatch):
    seen = {}

    def fake(ctx, direction, frames, params=None):
        seen[direction] = params
        return None
    monkeypatch.setitem(setups.BUILDERS, "h4_trend_choch", fake)

    class Ctx:
        class mtf:
            bias = "neutral"
    active = strat.StrategySet(["h4_trend_choch"], [], {}, {"h4_trend_choch": {"clearance_atr": 2.5}})
    setups._candidates(Ctx, {}, active)
    assert seen == {"BUY": {"clearance_atr": 2.5}, "SELL": {"clearance_atr": 2.5}}


def test_news_shock_pair_table_edits():
    p, why = setups.nsr_settings(INSTRUMENTS["EURUSD"], {"pair_table": {"EURUSD": {"shock": 2.0, "retr": 0.3, "tp1": 1.5}}})
    assert (p["shock_mult"], p["retr"], p["tp1_r"], p["tp2_r"]) == (2.0, 0.3, 1.5, 2.5) and "edited" in why
    p, _ = setups.nsr_settings(INSTRUMENTS["GBPUSD"], {"pair_table": {"EURUSD": {"shock": 2.0, "retr": 0.3}}})
    assert (p["shock_mult"], p["retr"], p["tp1_r"]) == (1.5, 0.8, 1.0)          # other pairs keep the script's row
    with pytest.raises(Exception):
        strat.NewsShockParams.model_validate({"pair_table": {"EURUSD": {"shock": 2.0, "retr": 0.3, "alt_shock": 1.0}}})


def test_strategy_exits_for_auto_trading():
    # News Shock per-pair default: whole position at 2.5R, stop to break-even at +1.25R, time stop
    cb = datetime(2026, 12, 19, 10, tzinfo=timezone.utc)
    plan = strategy_exits({"tp_weights": [1.0, 0.0, 0.0], "be_r": 1.25, "close_by": cb.isoformat()},
                          1.10, 1.09, [1.125, 1.125, 1.125])
    assert plan["tp"] == "tp1" and plan["be_r"] == 1.25 and plan["close_by"] == cb
    # 50% at TP1, rest at TP2: TP on the order at TP2, break-even when TP1 is reached
    plan = strategy_exits({"tp_weights": [0.5, 0.0, 0.5]}, 1.10, 1.09, [1.11, 1.125, 1.125])
    assert plan["tp"] == "tp3" and plan["be_r"] == pytest.approx(1.0) and plan["close_by"] is None
    # thirds (most built-ins): TP3, break-even at TP1
    plan = strategy_exits({}, 1.10, 1.09, [1.12, 1.13, 1.14])
    assert plan["tp"] == "tp3" and plan["be_r"] == pytest.approx(2.0)
