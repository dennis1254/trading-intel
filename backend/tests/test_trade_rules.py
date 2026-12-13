"""Trade rules: take-profit before H4/D1/W1 blocks, and closing currency trades before the day ends."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from app.analysis import structure
from app.analysis.mtf import MTFResult
from app.db.models import AutoTrade, Signal
from app.engine import setups, trade_rules as tr_mod
from app.engine.monitor import step
from app.engine.risk import RiskConfig
from app.engine.trade_rules import TradeRules, block_cap, day_end
from app.instruments import INSTRUMENTS

UTC = timezone.utc


# ------------------------------------------------------------------ end of day
@pytest.mark.parametrize("t, end", [
    (datetime(2026, 12, 14, 10, 0, tzinfo=UTC), datetime(2026, 12, 14, 22, 0, tzinfo=UTC)),   # winter: EST
    (datetime(2026, 7, 14, 10, 0, tzinfo=UTC), datetime(2026, 7, 14, 21, 0, tzinfo=UTC)),     # summer: EDT
    (datetime(2026, 12, 14, 22, 30, tzinfo=UTC), datetime(2026, 12, 15, 22, 0, tzinfo=UTC)),  # after the roll
])
def test_day_end_is_17_new_york(t, end):
    assert day_end(t) == end


def test_close_by_only_for_chosen_categories():
    r = TradeRules()
    t = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
    assert r.close_by(INSTRUMENTS["EURUSD"], t) == datetime(2026, 12, 14, 21, 45, tzinfo=UTC)
    assert r.close_by(INSTRUMENTS["BTCUSD"], t) is None and r.close_by(INSTRUMENTS["XAUUSD"], t) is None
    assert TradeRules(eod_categories=["metal"]).close_by(INSTRUMENTS["XAUUSD"], t) is not None
    assert TradeRules(eod_close=False).close_by(INSTRUMENTS["EURUSD"], t) is None
    assert r.too_late_to_open(INSTRUMENTS["EURUSD"], datetime(2026, 12, 14, 21, 1, tzinfo=UTC))
    assert not r.too_late_to_open(INSTRUMENTS["EURUSD"], datetime(2026, 12, 14, 20, 59, tzinfo=UTC))


def _sig(**kw):
    d = dict(symbol="EURUSD", direction="BUY", order_type="limit", entry=1.1000, stop=1.0980, tp1=1.1040,
             tp2=1.1060, tp3=1.1080, status="triggered", created_at=datetime(2026, 12, 14, 20, 0, tzinfo=UTC),
             triggered_at=datetime(2026, 12, 14, 20, 0, tzinfo=UTC), expires_at=datetime(2026, 12, 14, 21, 45, tzinfo=UTC),
             max_tp_hit=0, mfe=0.0, mae=0.0, payload={"close_by": "2026-12-14T21:45:00+00:00"})
    d.update(kw)
    return Signal(**d)


def _candles(start, n, price=1.1010):
    idx = pd.date_range(start, periods=n, freq="15min", tz="UTC")
    return pd.DataFrame({"open": price, "high": price + 0.0002, "low": price - 0.0002, "close": price}, index=idx)


def test_monitor_closes_open_trade_at_day_end():
    s = _sig()
    ev = step(s, _candles("2026-12-14 20:00", 12), datetime(2026, 12, 14, 23, 0, tzinfo=UTC))
    assert s.status == "closed" and s.closed_at == datetime(2026, 12, 14, 21, 45, tzinfo=UTC)
    assert s.outcome_r == pytest.approx(0.5) and "end of the trading day" in s.outcome_reason
    assert ev[-1][0] == "expired"


def test_monitor_cancels_unfilled_order_at_day_end():
    s = _sig(status="pending", triggered_at=None, entry=1.0990, stop=1.0970, expires_at=datetime(2026, 12, 15, 1, tzinfo=UTC))
    step(s, _candles("2026-12-14 20:00", 12), datetime(2026, 12, 14, 23, 0, tzinfo=UTC))
    assert s.status == "expired" and "end of the trading day" in s.outcome_reason


def test_monitor_without_close_by_is_unchanged():
    s = _sig(payload={})
    step(s, _candles("2026-12-14 20:00", 12), datetime(2026, 12, 14, 23, 0, tzinfo=UTC))
    assert s.status == "triggered"


# ------------------------------------------------------------------ blocks
def _ob(kind, top, bottom, mitigated=False):
    return structure.Zone(kind, top, bottom, 10, "2026-12-10T00:00:00+00:00", mitigated)


def _structs(**obs):
    return {tf: structure.Structure("bullish", 0.5, order_blocks=zs) for tf, zs in obs.items()}


def test_block_cap_picks_nearest_opposing_block_before_tp1():
    st = _structs(H4=[_ob("bearish_ob", 1.1035, 1.1030)], D1=[_ob("bearish_ob", 1.1025, 1.1020)],
                  W1=[_ob("bearish_ob", 1.1100, 1.1090)])
    tp, src = block_cap(st, "BUY", 1.1000, 1.0980, 1.1040, TradeRules())
    assert tp == pytest.approx(1.1020 - 0.05 * 0.0020) and src.startswith("Just before the D1 supply order block")
    # Mitigated, behind the entry, beyond TP1, wrong side, or a switched-off timeframe: ignored.
    st = _structs(H4=[_ob("bearish_ob", 1.1025, 1.1020, mitigated=True), _ob("bullish_ob", 1.1025, 1.1020),
                      _ob("bearish_ob", 1.1100, 1.1090), _ob("bearish_ob", 1.0995, 1.0990)],
                  D1=[_ob("bearish_ob", 1.1025, 1.1020)])
    assert block_cap(st, "BUY", 1.1000, 1.0980, 1.1040, TradeRules(block_timeframes=["H4", "W1"])) is None
    # Sells use bullish blocks below, capped at their top.
    st = _structs(H4=[_ob("bullish_ob", 1.0975, 1.0970)])
    tp, _ = block_cap(st, "SELL", 1.1000, 1.1020, 1.0940, TradeRules())
    assert tp == pytest.approx(1.0975 + 0.05 * 0.0020)


def _ctx(structs, rules, now=datetime(2026, 12, 14, 10, 0, tzinfo=UTC)):
    mtf = MTFResult()
    mtf.structures = structs
    return setups.Context(inst=INSTRUMENTS["EURUSD"], mtf=mtf, levels=[], price=1.1000, spread=0.0001, now=now,
                          session_label="London", session_score=1.0, strength_diff=None, event_risk=None,
                          cfg=RiskConfig(), rules=rules)


def _one_setup(monkeypatch, targets):
    s = setups.Setup("EURUSD", "BUY", "test", "market", "actionable", 1.1000, (1.1000, 1.1000), 1.0980,
                     list(targets), ["a", "b", "c"], "M15", 1.1000, expiry=datetime(2026, 12, 15, 10, tzinfo=UTC))
    monkeypatch.setattr(setups, "_candidates", lambda ctx, frames, strategies: [s])
    monkeypatch.setattr(setups, "score", lambda ctx, s, blocked: {"x": 80.0})
    return s


def test_generate_moves_tp1_before_block_and_accepts_lower_rr(monkeypatch):
    _one_setup(monkeypatch, [1.1040, 1.1060, 1.1080])
    st = _structs(D1=[_ob("bearish_ob", 1.1025, 1.1020)])
    out = setups.generate(_ctx(st, TradeRules()), {})[0]
    assert out.rejected_reason is None and out.targets[0] == pytest.approx(1.1019) and out.targets[1:] == [1.1060, 1.1080]
    assert out.rr[0] == pytest.approx(0.95) and out.tp_capped and out.min_rr == 0.5
    # Rules off: the account's 1:2 applies and TP1 stays beyond the block.
    _one_setup(monkeypatch, [1.1040, 1.1060, 1.1080])
    assert setups.generate(_ctx(st, None), {})[0].targets[0] == 1.1040
    # A single take-profit moves as a whole; a block too near for the floor is rejected.
    _one_setup(monkeypatch, [1.1040] * 3)
    out = setups.generate(_ctx(st, TradeRules()), {})[0]
    assert len(set(out.targets)) == 1 and out.targets[0] == pytest.approx(1.1019)
    _one_setup(monkeypatch, [1.1040] * 3)
    near = _structs(H4=[_ob("bearish_ob", 1.1010, 1.1005)])
    assert "below minimum 0.5" in setups.generate(_ctx(near, TradeRules()), {})[0].rejected_reason
    _one_setup(monkeypatch, [1.1040] * 3)
    assert setups.generate(_ctx(near, TradeRules(block_min_rr=0)), {})[0].rejected_reason is None


def test_generate_sets_close_by_and_blocks_late_entries(monkeypatch):
    _one_setup(monkeypatch, [1.1040, 1.1060, 1.1080])
    out = setups.generate(_ctx({}, TradeRules()), {})[0]
    assert out.close_by == datetime(2026, 12, 14, 21, 45, tzinfo=UTC) and out.expiry == out.close_by
    assert out.to_dict()["close_by"] == "2026-12-14T21:45:00+00:00"
    _one_setup(monkeypatch, [1.1040, 1.1060, 1.1080])
    late = setups.generate(_ctx({}, TradeRules(), now=datetime(2026, 12, 14, 21, 30, tzinfo=UTC)), {})[0]
    assert "end of the trading day" in late.rejected_reason


# ------------------------------------------------------------------ auto-trading and API
def test_auto_trade_closed_at_day_end_and_uses_capped_tp1(tmp_path):
    from tests.test_execution import NOW, add_signal, make, trader
    from app.db.models import make_session_factory
    sf = make_session_factory(f"sqlite:///{tmp_path}/x.db")
    tr = trader()
    e = make(sf, tr, take_profit="tp2", exit_on_choch=False, breakeven_at_r=0)
    sid = add_signal(sf, payload={"tp_capped": "Just before the D1 supply order block"})
    asyncio.run(e.execute(sid, NOW))
    assert tr.fake.calls[0][1]["tp"] == 1.104                       # TP1, not TP2 beyond the block
    assert asyncio.run(e.manage(NOW + timedelta(hours=11))) == []    # 21:05 UTC: still open
    ev = asyncio.run(e.manage(NOW.replace(hour=21, minute=46)))
    assert ev[0]["event"] == "closed" and tr.fake.calls[-1][0] == "close"
    with sf() as db:
        assert "end of the trading day" in db.query(AutoTrade).one().close_reason
    # Switched off: left open.
    tr_mod.save(sf, TradeRules(eod_close=False))
    tr2 = trader()
    e2 = make(sf, tr2, take_profit="tp2", exit_on_choch=False, breakeven_at_r=0)
    asyncio.run(e2.execute(add_signal(sf, dedupe_key="k2"), NOW))
    assert asyncio.run(e2.manage(NOW.replace(hour=21, minute=50))) == []


def test_trade_rules_api(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    monkeypatch.setenv("API_TOKEN", "tok")
    from app.api import main
    h = {"X-API-Token": "tok"}
    with TestClient(main.app) as c:
        assert c.get("/api/trade-rules").json() == TradeRules().model_dump()
        assert c.put("/api/trade-rules", json={"block_tp": False}).status_code == 401
        r = c.put("/api/trade-rules", headers=h, json={**TradeRules().model_dump(), "block_min_rr": 0.8, "eod_minutes_before": 30})
        assert r.status_code == 200 and c.get("/api/trade-rules").json()["block_min_rr"] == 0.8
        assert c.put("/api/trade-rules", headers=h, json={"eod_minutes_before": -1}).status_code == 422
        assert c.put("/api/trade-rules", headers=h, json={"surprise": 1}).status_code == 422


def test_backtest_applies_rules():
    from app.data.providers import SimulatedProvider
    from app.engine import backtest as bt
    sim = SimulatedProvider()

    async def loader(inst, tf, s, e):
        cs = await sim.history(inst, tf, s, e)
        return cs.df, "simulated", True

    start = datetime(2026, 10, 1, tzinfo=UTC)
    cfg = bt.BTConfig(symbols=["EURUSD"], start=start, end=start + timedelta(days=30), step_hours=2,
                      record_min_score=0, rules=TradeRules().model_dump())
    rep = asyncio.run(bt.run(None, None, cfg, history_loader=loader))
    assert rep["config"]["trade_rules"]["eod_close"] is True and rep["trades"]
    for t in rep["trades"]:
        sig = datetime.fromisoformat(t["time"])
        cutoff = day_end(sig) - timedelta(minutes=15)
        assert day_end(sig) - sig > timedelta(minutes=60)               # no late entries
        if t["closed"]:
            assert datetime.fromisoformat(t["closed"]) <= cutoff      # nothing held past the day's end
