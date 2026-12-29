"""Data left behind by deleted built-in strategies must keep loading, and must never start a trade."""
from datetime import datetime, timezone

import pytest

from app.engine import setups
from app.engine import strategies as strat
from app.execution import ExecSettings


def test_retired_strategies_are_gone_but_keep_their_names():
    for key, name in strat.RETIRED.items():
        assert key not in strat.BUILTIN and key not in setups.BUILDERS and key not in strat.BASE_PARAMS
        assert strat.strategy_key(name, {"strategy": key}) == key
        assert strat.strategy_label(key) == name


@pytest.mark.parametrize("key", list(strat.RETIRED))
def test_auto_trading_limited_to_a_retired_strategy_trades_nothing(key):
    cfg = ExecSettings(all_strategies=False, strategies=[key], pair_strategies={"XAUUSD": [key]})
    assert cfg.strategies == [] and cfg.pair_strategies == {"XAUUSD": []}     # not "any strategy"
    for symbol in ("EURUSD", "XAUUSD"):
        assert "no strategy is chosen" in cfg.strategy_block(symbol, "zone_pullback")


def test_stored_settings_copies_and_trades_still_load(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("API_TOKEN", "tok")
    from app.api import main
    from app.db.models import AutoTrade, BuiltinSettings, CustomStrategyRow, Signal, StrategyToggle
    now = datetime.now(timezone.utc)
    h = {"X-API-Token": "tok"}
    with TestClient(main.app) as c:
        with main.rt.sf() as db:
            db.add(StrategyToggle(key="bos_choch_reverse", enabled=True))
            db.add(BuiltinSettings(key="bos_choch_reverse", params={"rr": 2.0, "stop_at": "pips"}))
            db.add(CustomStrategyRow(name="My reverse", enabled=True, definition={
                "name": "My reverse", "base": "bos_choch_reverse", "base_params": {"rr": 2.0}}))
            sig = Signal(symbol="XAUUSD", category="metal", direction="SELL", setup_type="BOS + CHOCH reverse",
                         session="London", score=80, status="stopped", outcome_r=-1.0, created_at=now, dedupe_key="old",
                         order_type="stop", entry=2000.0, entry_zone_low=2000.0, entry_zone_high=2000.0, stop=2010.0,
                         tp1=1990.0, tp2=1990.0, tp3=1990.0, rr=[1.0] * 3, score_breakdown={},
                         classification="A setup", entry_timeframe="M15", expires_at=now,
                         payload={"symbol": "XAUUSD", "strategy": "bos_choch_reverse", "order_type": "stop"})
            db.add(sig)
            db.flush()
            db.add(AutoTrade(signal_id=sig.id, symbol="XAUUSD", direction="SELL", kind="stop",
                             client_id="old", account="demo", entry=2000.0, stop=2010.0, profit=-100.0, closed_at=now,
                             status="closed"))
            db.commit()
        active = strat.load_active(main.rt.sf)
        assert not set(strat.RETIRED) & set(active.builtins)
        assert active.custom == [] and "bos_choch_reverse" not in active.builtin_params
        page = c.get("/api/strategies").json()
        assert not set(strat.RETIRED) & {b["key"] for b in page["builtin"]}
        copy = next(x for x in page["custom"] if x["name"] == "My reverse")
        assert copy["valid"] is False
        assert c.get("/api/signals").status_code == 200
        history = c.get("/api/exec/history", headers=h)
        assert history.status_code == 200 and "BOS + CHOCH reverse" in history.text
        assert c.delete(f"/api/strategies/custom/{copy['id']}", headers=h).status_code == 200


def test_settings_saved_with_claudes_preset_still_load_as_your_own(tmp_path):
    from app.db.models import ExecState, make_session_factory
    from app.execution import Executor, load_settings
    sf = make_session_factory(f"sqlite:///{tmp_path}/s.db")
    saved = {**ExecSettings(risk_pct=3, symbols=["EURUSD"], all_symbols=False).model_dump(),
             "claude_preset": True, "claude_risk_pct": 1.0, "strategy_min_scores": {"index_dip": 40, "apa": 60}}
    with sf() as db:
        db.add(ExecState(id=1, settings=saved))
        db.commit()
    e = Executor(sf, None)
    assert load_settings(sf) == e.settings()
    assert (e.settings().risk_pct, e.settings().symbols) == (3, ["EURUSD"])
    e.update_settings({"risk_pct": 2})
    with sf() as db:
        assert not any(k.startswith("claude_") for k in db.get(ExecState, 1).settings)
