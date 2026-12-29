"""Claude's strategies (engine/claude_picks.py) and the "Use Claude's strategy and settings" preset."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from app import execution as ex
from app.data.base import CandleSet, Quote
from app.db.models import AutoTrade, Signal, make_session_factory
from app.engine import claude_picks as cp
from app.engine import strategies as strat
from app.engine.monitor import step
from app.engine.setups import Setup
from app.instruments import get
from tests.test_execution import add_signal, make, run, trader

NOW = datetime(2026, 12, 15, 0, 5, tzinfo=timezone.utc)         # Tuesday, just after Monday's candle closed


def daily(closes, end="2026-12-14", **last):
    """Weekday candles ending on `end`: high and low 0.4% round the close."""
    c = np.array(closes, float)
    d = pd.DataFrame({"open": c, "high": c * 1.004, "low": c * 0.996, "close": c},
                     index=pd.bdate_range(end=end, periods=len(c), tz="UTC"))
    for k, v in last.items():
        d.loc[d.index[-1], k] = v
    return d


UP = list(np.linspace(100, 200, 260))
DIP = UP + [199, 198, 197]


def build(sym, d1, now=NOW, key=None):
    ctx = SimpleNamespace(inst=get(sym), now=now, price=float(d1["close"].iloc[-1]))
    return cp.BUILDERS[key or (cp.GOLD_BREAKOUT if sym == "XAUUSD" else cp.INDEX_DIP)](ctx, "BUY", {"D1": d1})


# ------------------------------------------------------------------ the rules
def test_sunday_candle_joins_monday_and_waits_for_it():
    idx = pd.to_datetime(["2026-12-11", "2026-12-13", "2026-12-14", "2026-12-15"], utc=True)
    d = pd.DataFrame({"open": [1, 2, 3, 4.], "high": [5, 9, 6, 7.], "low": [1, 0.5, 2, 3.], "close": [2, 3, 4, 5.]}, index=idx)
    out = cp.trading_days(d)
    assert [t.day for t in out.index] == [11, 14, 15]
    assert out.iloc[1].tolist() == [2, 9, 0.5, 4]
    assert [t.day for t in cp.trading_days(d.iloc[:2]).index] == [11]


def test_index_dip_signal():
    s = build("NAS100", daily(DIP))
    assert (s.direction, s.order_type, s.status, s.exit_rule, s.fixed_exits) == ("BUY", "market", "actionable", cp.EXIT_RULE, True)
    assert s.targets[0] - s.entry == pytest.approx(3 * (s.entry - s.stop))
    assert s.close_by == datetime(2026, 12, 28, 20, tzinfo=timezone.utc)          # ten weekdays after Monday the 14th
    assert build("NAS100", daily(UP + [199, 198])) is None                        # two lower closes
    assert build("NAS100", daily([300 - x for x in UP] + [99, 98, 97])) is None   # below the EMA
    assert build("EURUSD", daily(DIP), key=cp.INDEX_DIP) is None


def test_gold_breakout_signal():
    flat = UP + [200] * 60
    s = build("XAUUSD", daily(flat + [203]))
    assert s.targets[0] - s.entry == pytest.approx(5 * (s.entry - s.stop)) and s.exit_rule is None and s.fixed_exits
    assert build("XAUUSD", daily(flat + [200.5])) is None                         # inside the 55-day range
    assert build("NAS100", daily(flat + [203]), key=cp.GOLD_BREAKOUT) is None


@pytest.mark.parametrize("now, ok", [(NOW, True), (NOW.replace(hour=5, minute=59), True), (NOW.replace(hour=6), False),
                                     (NOW + timedelta(days=1), False), (NOW - timedelta(hours=1), False)])
def test_only_entered_at_the_start_of_the_next_trading_day(now, ok):
    assert (build("NAS100", daily(DIP), now) is not None) is ok


def test_friday_signal_is_taken_on_monday():
    d = daily(DIP, end="2026-12-11")
    assert build("NAS100", d, datetime(2026, 12, 12, 1, tzinfo=timezone.utc)) is None
    assert build("NAS100", d, datetime(2026, 12, 14, 1, tzinfo=timezone.utc)) is not None


def test_one_open_idea_per_instrument():
    a, b = build("NAS100", daily(DIP)), build("NAS100", daily(UP + [198, 192, 186]))
    assert a.entry != b.entry and a.dedupe_key == b.dedupe_key


# ------------------------------------------------------------------ exits
def test_exit_rule_times():
    d = daily([100, 99, 98, 101, 101.1])
    assert cp.rule_exits(d) == [d.index[3] + pd.Timedelta(days=1)]


def test_backtest_exits_look_only_after_the_entry():
    d = daily(DIP + [196, 200], end="2026-12-16")
    s = build("NAS100", daily(DIP))
    out = cp.backtest_exits(s, {"D1": d}, pd.Timestamp(NOW))
    assert out["flips"] == [(pd.Timestamp("2026-12-17", tz="UTC"),) * 2] and out["fixed_exits"]
    assert cp.backtest_exits(Setup.__new__(Setup), {"D1": d}, pd.Timestamp(NOW)) == {}


def test_monitor_keeps_the_signal_open_past_five_days_and_closes_on_the_rule():
    idx = pd.date_range(NOW, periods=24 * 9, freq="h")
    c = pd.DataFrame({"open": 100., "high": 100.5, "low": 99.5, "close": 100.}, index=idx)

    def signal(**payload):
        return Signal(symbol="NAS100", direction="BUY", order_type="market", entry=100, stop=95, tp1=115, tp2=115, tp3=115,
                      status="triggered", triggered_at=NOW, created_at=NOW, expires_at=NOW + timedelta(hours=1),
                      max_tp_hit=0, mfe=0, mae=0, payload={"tp_weights": [1, 0, 0], **payload})
    end = NOW + timedelta(days=9)
    plain, own, rule = signal(), signal(fixed_exits=True), signal(fixed_exits=True, flips=[(idx[150], idx[150])], flip_reason="the dip is over")
    assert "5 days" in str(step(plain, c, end))
    assert step(own, c, end) == [] and own.status == "triggered"
    assert "the dip is over" in str(step(rule, c, end)) and rule.outcome_r == pytest.approx(0)


# ------------------------------------------------------------------ the preset
MINE = {"risk_pct": 20, "max_risk_amount": 30, "min_score": 70, "max_open_trades": 7, "all_symbols": False,
        "symbols": ["EURUSD"], "strategy_min_scores": {"apa": 60}}


@pytest.fixture
def sf(tmp_path):
    return make_session_factory(f"sqlite:///{tmp_path}/x.db")


def test_preset_replaces_your_choices_and_gives_them_back(sf):
    e = make(sf, **MINE)
    before = e.saved_settings()
    e.update_settings({"claude_preset": True, "claude_risk_pct": 2})
    on = e.settings()
    assert (on.risk_pct, on.max_risk_amount, on.min_score, on.max_open_trades, on.daily_loss_pct) == (2, 30, 0, 3, 8)
    assert set(on.symbols) == set(cp.ALL_SYMBOLS) and not on.exit_on_choch
    assert ex.load_settings(sf) == on
    assert on.strategy_block("XAUUSD", cp.GOLD_BREAKOUT) is None and on.strategy_block("XAUUSD", cp.INDEX_DIP)
    assert on.strategy_block("NAS100", cp.INDEX_DIP) is None and on.strategy_block("NAS100", "apa")
    e.update_settings({"max_open_trades": 5})                   # editing your own settings meanwhile does not mix them
    assert e.saved_settings().symbols == ["EURUSD"] and e.settings().max_open_trades == 3
    e.update_settings({"claude_preset": False, "claude_risk_pct": 1, "max_open_trades": 7})
    assert e.settings() == before


def test_preset_does_not_switch_trading_on_or_arm_it(sf):
    e = ex.Executor(sf, trader())
    e.update_settings({"claude_preset": True})
    assert e.settings().enabled is False
    with sf() as db:
        assert not db.get(ex.ExecState, 1).live_armed


def test_strategies_are_on_while_the_preset_is(sf):
    assert not set(cp.KEYS) & set(strat.load_active(sf).builtins)
    e = make(sf, claude_preset=True)
    assert set(cp.KEYS) <= set(strat.load_active(sf).builtins)
    e.update_settings({"claude_preset": False})
    assert not set(cp.KEYS) & set(strat.load_active(sf).builtins)


def test_scanner_prefers_the_presets_strategy():
    from app.engine.scanner import Scanner
    mine, claudes = (SimpleNamespace(rejected_reason=None, score=s, strategy=k) for s, k in ((90, "apa"), (40, cp.INDEX_DIP)))
    sc = SimpleNamespace(publish_min=lambda inst, s: 0, _claude=False)
    assert Scanner._pick(sc, None, [mine, claudes]) is mine
    sc._claude = True
    assert Scanner._pick(sc, None, [mine, claudes]) is claudes


# ------------------------------------------------------------------ live management
class MD:
    def __init__(self, d1):
        self.d1, self.asked = d1, []

    async def quote(self, inst):
        return Quote(inst.symbol, 197.0, 197.1, NOW, "mt5")

    async def candles(self, inst, tf, count):
        self.asked.append(tf)
        return CandleSet(inst.symbol, tf, self.d1, "mt5")


def _open(sf, md, **settings):
    s = build("NAS100", daily(DIP))
    tr = trader()
    e = make(sf, tr, md, claude_preset=True, **settings)
    payload = {"status": "actionable", "strategy": s.strategy or cp.INDEX_DIP, "follow_exits": True, "fixed_exits": True,
               "exit_rule": s.exit_rule, "tp_weights": s.tp_weights, "close_by": s.close_by.isoformat(), "close_reason": s.close_reason}
    sid = add_signal(sf, symbol="NAS100", setup_type="Index dip", entry=s.entry, entry_zone_low=s.entry, entry_zone_high=s.entry,
                     stop=s.stop, tp1=s.targets[0], tp2=s.targets[0], tp3=s.targets[0], score=20, payload=payload,
                     created_at=NOW - timedelta(minutes=2), expires_at=NOW + timedelta(hours=1))
    r = run(e.execute(sid, NOW))
    assert r["status"] == "open", r
    with sf() as db:
        db.query(AutoTrade).one().opened_at = NOW
        db.commit()
    return e, tr


def _status(sf):
    with sf() as db:
        t = db.query(AutoTrade).one()
        return t.closed_at is not None


def test_executor_closes_on_the_exit_rule_only(sf):
    md = MD(daily(DIP))
    e, tr = _open(sf, md)
    order = tr.fake.calls[0][1]
    assert order["symbol"].startswith("NAS100") and order.get("tp1") is None
    for days in (1, 2, 7):                                      # past the end of the day, and past five days
        run(e.manage(NOW + timedelta(days=days)))
    assert not _status(sf) and set(md.asked) == {"D1"}          # never looks for a change of direction
    md.d1 = daily(DIP + [196, 200], end="2026-12-16")
    run(e.manage(datetime(2026, 12, 16, 23, 0, tzinfo=timezone.utc)))
    assert not _status(sf)                                      # that day has not closed yet
    run(e.manage(datetime(2026, 12, 17, 0, 1, tzinfo=timezone.utc)))
    assert _status(sf) and tr.fake.calls[-1][0] == "close"


def test_executor_time_stop(sf):
    e, tr = _open(sf, MD(daily(DIP)))
    run(e.manage(datetime(2026, 12, 28, 19, 59, tzinfo=timezone.utc)))
    assert not _status(sf)
    run(e.manage(datetime(2026, 12, 28, 20, 0, tzinfo=timezone.utc)))
    assert _status(sf)


def test_older_trades_keep_your_exits_when_the_preset_goes_on(sf, monkeypatch):
    from tests.test_execution import NOW as THEN
    e = make(sf, exit_on_choch=True)
    assert run(e.execute(add_signal(sf), THEN))["status"] == "open"
    with sf() as db:
        db.query(AutoTrade).one().opened_at = THEN
        db.commit()
    e.update_settings({"claude_preset": True})

    async def flipped(s, tf):
        return "CHOCH"
    monkeypatch.setattr(e, "_direction_change", flipped)
    run(e.manage(THEN + timedelta(minutes=20)))
    assert _status(sf)


# ------------------------------------------------------------------ API
def test_api_and_backtest_request(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from app.config import get_settings
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/a.db")
    monkeypatch.setenv("API_TOKEN", "tok")
    get_settings.cache_clear()
    from app.api import main
    seen = []

    async def fake(run_id, cfg, started):
        seen.append(cfg)
    monkeypatch.setattr(main, "_run_backtest", fake)
    h = {"X-API-Token": "tok"}
    body = {"start": "2026-11-01T00:00:00Z", "end": "2026-12-01T00:00:00Z"}
    with TestClient(main.app) as c:
        put = lambda **kw: c.put("/api/exec/settings", headers=h, json=kw)
        post = lambda **auto: c.post("/api/backtests", json={**body, "auto": auto}, headers=h)
        assert put(**MINE).status_code == 200
        d = c.get("/api/exec").json()
        assert d["settings"]["risk_pct"] == 20 and d["claude"]["settings"]["risk_pct"] == 1
        assert d["claude"]["eligible_pairs"] == list(cp.ALL_SYMBOLS) and len(d["claude"]["results"]) == 2
        # Ticked on the backtest page only: the run uses it, the saved settings do not change.
        assert post(claude_preset=True, risk_pct=2).status_code == 200
        cfg = seen[-1]
        assert set(cfg.symbols) == set(cp.ALL_SYMBOLS) and set(cfg.strategies["builtins"]) == set(cp.KEYS)
        ran = ex.ExecSettings.model_validate(cfg.auto["settings"])
        assert (ran.risk_pct, ran.min_score, ran.max_risk_amount) == (2, 0, 30)
        assert c.get("/api/exec").json()["settings"]["claude_preset"] is False
        assert post().status_code == 200 and seen[-1].symbols == ["EURUSD"]
        # Switched on for trading: your own settings are still what the form shows.
        assert put(claude_preset=True).status_code == 200
        d = c.get("/api/exec").json()
        assert d["settings"]["symbols"] == ["EURUSD"] and set(d["eligible_pairs"]) == set(cp.ALL_SYMBOLS)
        assert post().status_code == 200 and set(seen[-1].symbols) == set(cp.ALL_SYMBOLS)
        assert post(claude_preset=False).status_code == 200 and seen[-1].symbols == ["EURUSD"]
        assert put(claude_risk_pct=20).status_code == 422
