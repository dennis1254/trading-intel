"""Auto-execution: safeguards, order flow, breakeven, change-of-direction exit, kill switch."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from app import execution as ex
from app.analysis import structure
from app.data.base import CandleSet, Quote
from app.db.models import AutoTrade, AutoTradePart, ExecLog, ExecutedTrade, Signal, make_session_factory

NOW = datetime(2026, 12, 14, 10, 5, tzinfo=timezone.utc)


class FakeTrader:
    configured = True

    def __init__(self, demo=True, bridge_on=True, balance=5000.0):
        self.demo, self.bridge_on, self.balance = demo, bridge_on, balance
        self.positions, self.orders, self.closed_info, self.calls = [], [], {}, []
        self.n = 100
        self.can_split = True

    async def account(self):
        return {"demo": self.demo, "balance": self.balance, "equity": self.balance, "server": "Exness-MT5Trial9",
                "trading_enabled_on_bridge": self.bridge_on}

    async def order(self, body):
        self.calls.append(("order", body))
        self.n += 1
        if body.get("tp1") and self.can_split:       # the bridge places two positions or orders
            whole = await self.order({k: v for k, v in body.items() if k not in ("tp1", "tp1_pct")})
            self.calls.pop()
            await self.order({**body, "tp1": None, "tp": body["tp1"], "client_id": body["client_id"] + ":tp1"})
            self.calls.pop()
            return whole | {"split": {"order": self.n, "volume": 0.12}, "split_note": None}
        if body["kind"] == "market":
            self.positions.append({"ticket": self.n, "symbol": body["symbol"], "side": body["side"], "volume": 0.25,
                                   "price_open": 1.1001, "sl": body["sl"], "tp": body["tp"], "price_current": 1.1001,
                                   "profit": 0.0, "swap": 0.0, "comment": f"ti:{body['client_id']}",
                                   "opened": NOW.isoformat()})
            return {"status": "placed", "order": self.n, "position": self.n, "volume": 0.25, "price": 1.1001,
                    "risk_money": 50.0}
        self.orders.append({"ticket": self.n, "symbol": body["symbol"], "comment": f"ti:{body['client_id']}"})
        return {"status": "placed", "order": self.n, "volume": 0.25, "price": body["price"], "risk_money": 50.0}

    async def modify(self, ticket, sl):
        self.calls.append(("modify", ticket, sl))
        for p in self.positions:
            if p["ticket"] == ticket:
                p["sl"] = sl
        return {"ticket": ticket, "sl": sl}

    async def set_tp(self, ticket, tp):
        self.calls.append(("set_tp", ticket, tp))
        return {"ticket": ticket, "tp": tp}

    async def close(self, ticket):
        self.calls.append(("close", ticket))
        self.positions = [p for p in self.positions if p["ticket"] != ticket]
        self.closed_info[ticket] = {"closed": True, "exit_price": 1.1010, "profit": 22.5, "closed_at": NOW.isoformat()}
        return {"closed": True}

    async def cancel(self, ticket):
        self.calls.append(("cancel", ticket))
        self.orders = [o for o in self.orders if o["ticket"] != ticket]
        return {"cancelled": True}

    async def closed(self, ticket):
        return self.closed_info.get(ticket, {"closed": False})


def trader(**kw):
    t = FakeTrader(**kw)
    # The executor calls trader.positions(); the fake keeps its book in a list of that name.
    class Wrapper:
        configured = True

        def __getattr__(self, n):
            return getattr(t, n)

        async def positions(self):
            return {"positions": t.positions, "orders": t.orders}
    w = Wrapper()
    w.fake = t
    return w


class FakeMD:
    def __init__(self, bid=1.1000, ask=1.1001):
        self.bid, self.ask = bid, ask

    async def quote(self, inst):
        return Quote(inst.symbol, self.bid, self.ask, NOW, "mt5")

    async def candles(self, inst, tf, count):
        idx = pd.date_range(NOW - timedelta(hours=5), periods=20, freq="15min", tz="UTC")
        return CandleSet(inst.symbol, tf, pd.DataFrame({"open": 1.1, "high": 1.1, "low": 1.1, "close": 1.1,
                                                        "volume": 1.0}, index=idx), "mt5")


@pytest.fixture
def sf(tmp_path):
    return make_session_factory(f"sqlite:///{tmp_path}/x.db")


def add_signal(sf, **kw) -> int:
    d = dict(dedupe_key="k", created_at=NOW - timedelta(minutes=4), symbol="EURUSD", category="major",
             direction="BUY", setup_type="t", order_type="market", entry=1.1000, entry_zone_low=1.0995,
             entry_zone_high=1.1005, stop=1.0980, tp1=1.1040, tp2=1.1060, tp3=1.1080, rr=[2, 3, 4], score=80,
             score_breakdown={}, classification="High", entry_timeframe="M15", session="London",
             expires_at=NOW + timedelta(hours=4), payload={}, simulated=False)
    d.update(kw)
    # Published signals carry their setup's status; a confirmed one is "actionable".
    d["payload"] = {"status": "actionable", **d["payload"]}
    # The scanner publishes market signals as triggered (they fill at once) and limit signals as pending.
    d.setdefault("status", "triggered" if d["order_type"] == "market" else "pending")
    with sf() as db:
        s = Signal(**d)
        db.add(s)
        db.commit()
        return s.id


def make(sf, tr=None, md=None, **settings):
    e = ex.Executor(sf, tr or trader(), md or FakeMD())
    e.update_settings({"enabled": True, **settings})
    return e


def run(c):
    return asyncio.run(c)


def logs(sf):
    with sf() as db:
        return [(l.action, l.message) for l in db.query(ExecLog).order_by(ExecLog.id).all()]


def test_off_by_default(sf):
    e = ex.Executor(sf, trader(), FakeMD())
    assert e.settings().enabled is False
    sid = add_signal(sf)
    assert run(e.on_published([{"signal_id": sid}], NOW)) == []
    assert run(e.execute(sid, NOW))["reason"] == "auto-execution is switched off"


@pytest.mark.parametrize("sig, reason", [
    ({"simulated": True}, "simulated"),
    ({"score": 70}, "below the execution minimum"),
    ({"created_at": NOW - timedelta(minutes=45)}, "min old"),
    ({"status": "invalidated"}, "not triggered"),
    ({"status": "pending"}, "not triggered"),        # a market signal is published as triggered
    ({"payload": {"status": "pending_confirmation"}}, "waiting for its entry confirmation"),
])
def test_signal_safeguards(sf, sig, reason):
    tr = trader()
    e = make(sf, tr)
    r = run(e.execute(add_signal(sf, **sig), NOW))
    assert r["status"] == "skipped" and reason in r["reason"] and tr.fake.calls == []


def test_live_account_needs_arming(sf):
    tr = trader(demo=False)
    e = make(sf, tr)
    r = run(e.execute(add_signal(sf), NOW))
    assert "not armed" in r["reason"] and tr.fake.calls == []
    with pytest.raises(ValueError):
        e.arm_live(True, "yes please")
    e.arm_live(True, ex.LIVE_CONFIRMATION)
    assert run(e.execute(add_signal(sf, dedupe_key="k2"), NOW))["status"] == "open"
    with sf() as db:
        assert db.query(AutoTrade).one().account == "live"


def test_bridge_switch_and_drift(sf):
    assert "switched off on the bridge" in run(make(sf, trader(bridge_on=False)).execute(add_signal(sf), NOW))["reason"]
    tr = trader()
    far = make(sf, tr, FakeMD(bid=1.1009, ask=1.1010))     # 0.5R past the entry
    assert "past the planned entry" in run(far.execute(add_signal(sf, dedupe_key="d"), NOW))["reason"]
    assert tr.fake.calls == []


def test_market_order_placed_once_with_journal_and_audit(sf):
    tr = trader()
    e = make(sf, tr, take_profit="tp2", risk_pct=1.0)
    sid = add_signal(sf)
    r = run(e.execute(sid, NOW))
    assert r["status"] == "open"
    kind, body = tr.fake.calls[0]
    assert body == {"symbol": "EURUSD", "side": "BUY", "kind": "market", "sl": 1.098, "tp": 1.106,
                    "risk_money": 50.0, "client_id": f"s{sid}"}
    assert run(e.execute(sid, NOW))["reason"] == "already executed" and len(tr.fake.calls) == 1
    with sf() as db:
        t = db.query(AutoTrade).one()
        j = db.get(ExecutedTrade, t.executed_id)
        assert t.entry == 1.1001 and j.lots == 0.25 and "Auto-executed" in j.notes
    assert ("order_placed", "market BUY 0.25 lots at 1.1001, SL 1.098, TP 1.106") in logs(sf)


def test_risk_caps(sf):
    tr = trader()
    e = make(sf, tr, max_trades_per_day=2, max_open_trades=1)
    assert run(e.execute(add_signal(sf), NOW))["status"] == "open"
    assert "open trade limit" in run(e.execute(add_signal(sf, symbol="GBPUSD", dedupe_key="g"), NOW))["reason"]
    e.update_settings({"max_open_trades": 3})
    assert "already have a working EURUSD" in run(e.execute(add_signal(sf, dedupe_key="e2"), NOW))["reason"]
    assert run(e.execute(add_signal(sf, symbol="GBPUSD", dedupe_key="g2"), NOW))["status"] == "open"
    assert "daily trade limit" in run(e.execute(add_signal(sf, symbol="USDJPY", dedupe_key="j"), NOW))["reason"]


def test_daily_loss_limit(sf):
    tr = trader()
    e = make(sf, tr, max_open_trades=5, max_trades_per_day=5)
    run(e.execute(add_signal(sf), NOW))
    tr.fake.positions[0]["profit"] = -101.0          # 2% of 5000 = 100
    r = run(e.execute(add_signal(sf, symbol="GBPUSD", dedupe_key="g"), NOW))
    assert "daily loss limit" in r["reason"]


def test_limit_fill_then_breakeven_then_close(sf):
    tr = trader()
    e = make(sf, tr, exit_on_choch=False, breakeven_at_r=1.0)
    sid = add_signal(sf, order_type="limit", entry=1.0995, stop=1.0975)
    assert run(e.execute(sid, NOW))["status"] == "pending"
    assert run(e.manage(NOW)) == []                                   # still working
    # The limit fills.
    tr.fake.orders.clear()
    tr.fake.positions.append({"ticket": 555, "symbol": "EURUSD", "side": "BUY", "volume": 0.25, "price_open": 1.0995,
                              "sl": 1.0975, "tp": 1.106, "price_current": 1.1000, "profit": 12.0, "swap": 0,
                              "comment": f"ti:s{sid}", "opened": NOW.isoformat()})
    assert run(e.manage(NOW))[0]["event"] == "filled"
    # +1R (20 pips) -> stop to entry + spread (1 pip)
    tr.fake.positions[0]["price_current"] = 1.1016
    ev = run(e.manage(NOW + timedelta(minutes=5)))
    assert ev[0]["event"] == "breakeven"
    assert tr.fake.calls[-1] == ("modify", 555, pytest.approx(1.0996))
    assert run(e.manage(NOW + timedelta(minutes=6))) == []           # only once
    # Closed in MT5 (stop hit at breakeven)
    tr.fake.positions.clear()
    tr.fake.closed_info[555] = {"closed": True, "exit_price": 1.0996, "profit": 2.1, "closed_at": NOW.isoformat()}
    ev = run(e.manage(NOW + timedelta(minutes=30)))
    assert ev[0]["event"] == "closed"
    with sf() as db:
        t = db.query(AutoTrade).one()
        assert t.status == "closed" and t.profit == 2.1 and t.close_reason == "stop-loss (breakeven)"
        assert db.get(ExecutedTrade, t.executed_id).pnl == 2.1


def test_unfilled_limit_cancelled_at_expiry(sf):
    tr = trader()
    e = make(sf, tr)
    sid = add_signal(sf, order_type="limit", entry=1.0995, stop=1.0975, expires_at=NOW + timedelta(hours=1))
    run(e.execute(sid, NOW))
    ev = run(e.manage(NOW + timedelta(hours=2)))
    assert ev[0]["event"] == "expired" and tr.fake.calls[-1][0] == "cancel"


def test_exit_on_change_of_direction(sf, monkeypatch):
    tr = trader()
    e = make(sf, tr, breakeven_at_r=0, exit_on_choch=True, exit_tf="M15")
    run(e.execute(add_signal(sf), NOW))
    before = structure.Event("CHOCH", "bearish", 5, (NOW - timedelta(minutes=30)).isoformat(), 1.0990)
    after = structure.Event("CHOCH", "bearish", 18, (NOW + timedelta(minutes=15)).isoformat(), 1.0995)
    events = [before]
    monkeypatch.setattr(structure, "analyse", lambda df, k=3: structure.Structure("bullish", 0.5, events=events))
    assert run(e.manage(NOW + timedelta(minutes=20))) == []            # a CHOCH from before the entry is ignored
    events.append(after)
    assert run(e.manage(NOW + timedelta(minutes=21))) == []            # same candle: not re-checked
    ev = run(e.manage(NOW + timedelta(minutes=31)))
    assert ev[0]["event"] == "closed" and tr.fake.calls[-1][0] == "close"
    with sf() as db:
        assert "M15 CHOCH bearish" in db.query(AutoTrade).one().close_reason


def test_kill_switch(sf):
    tr = trader()
    e = make(sf, tr, max_open_trades=5, max_trades_per_day=5)
    run(e.execute(add_signal(sf), NOW))
    run(e.execute(add_signal(sf, symbol="GBPUSD", dedupe_key="g", order_type="limit", entry=1.0995, stop=1.0975), NOW))
    res = run(e.kill(NOW))
    assert res["killed"] and len(res["closed"]) == 2 and not res["errors"]
    assert tr.fake.positions == [] and tr.fake.orders == []
    with sf() as db:
        assert sorted((t.status, t.close_reason) for t in db.query(AutoTrade).all()) == [("cancelled", "kill switch"), ("closed", "kill switch")]
    assert "kill switch" in run(e.execute(add_signal(sf, symbol="USDJPY", dedupe_key="j"), NOW))["reason"]
    e.resume()
    assert run(e.execute(add_signal(sf, symbol="AUDUSD", dedupe_key="a"), NOW))["status"] == "open"


def test_settings_validation_and_audit(sf):
    e = ex.Executor(sf, trader(), FakeMD())
    with pytest.raises(Exception):
        e.update_settings({"risk_pct": 25})
    with pytest.raises(Exception):
        e.update_settings({"surprise": 1})
    e.update_settings({"enabled": True, "take_profit": "tp1"})
    assert any(a == "settings" and "take_profit tp2 -> tp1" in m for a, m in logs(sf))


def test_only_selected_pairs_are_auto_traded(sf):
    e = make(sf, all_symbols=False, symbols=["gbpusd", "XAUUSD", "NOTAPAIR", "GBPUSD"])
    assert e.settings().symbols == ["GBPUSD", "XAUUSD"]          # upper-cased, de-duplicated, unknown dropped
    r = run(e.execute(add_signal(sf), NOW))                      # EURUSD is not on the list
    assert r["status"] == "skipped" and "not on the list of pairs eligible" in r["reason"]
    assert run(e.execute(add_signal(sf, symbol="GBPUSD", dedupe_key="g"), NOW))["status"] == "open"


def test_all_pairs_keeps_the_saved_selection(sf):
    e = make(sf, all_symbols=False, symbols=["GBPUSD"])
    e.update_settings({"all_symbols": True})
    assert e.settings().symbols == ["GBPUSD"]
    assert run(e.execute(add_signal(sf), NOW))["status"] == "open"


def test_commodities_are_not_auto_traded_until_included(sf):
    e = make(sf)                                                  # "trade every pair"
    r = run(e.execute(add_signal(sf, symbol="USOIL"), NOW))
    assert r["status"] == "skipped" and "Include commodities" in r["reason"]
    assert e.settings().symbol_allowed("XAUUSD") and e.settings().symbol_allowed("EURUSD")
    e.update_settings({"commodities": True})
    assert e.settings().symbol_allowed("USOIL")
    e.update_settings({"all_symbols": False, "symbols": ["XNGUSD"]})   # the ticked list decides
    assert e.settings().symbol_allowed("XNGUSD") and not e.settings().symbol_allowed("USOIL")


# NOW is Monday 14 Dec 2026, 10:05 UTC = 11:05 WAT: London is open, New York is not.
def test_session_filter_only_trades_in_ticked_sessions(sf):
    e = make(sf, session_filter=True, sessions=["New York"])
    r = run(e.execute(add_signal(sf), NOW))
    assert r["status"] == "skipped" and "outside your trading hours" in r["reason"]
    e.update_settings({"sessions": ["London", "New York"]})
    assert run(e.execute(add_signal(sf, dedupe_key="b"), NOW))["status"] == "open"


def test_custom_trade_window_in_wat(sf):
    e = make(sf, session_filter=True, sessions=[], trade_windows=[{"start": "12:00", "end": "16:00"}])
    assert "outside your trading hours" in run(e.execute(add_signal(sf), NOW))["reason"]
    e.update_settings({"trade_windows": [{"start": "11:00", "end": "12:00", "days": [0]}]})
    assert run(e.execute(add_signal(sf, dedupe_key="b"), NOW))["status"] == "open"


def test_session_filter_with_nothing_chosen_trades_nothing(sf):
    e = make(sf, session_filter=True)
    assert "no session or window is chosen" in run(e.execute(add_signal(sf), NOW))["reason"]


def test_weekly_blackout_blocks_even_without_session_filter(sf):
    e = make(sf, blackouts=[{"start": "11:00", "end": "11:30", "days": [0], "label": "Monday open"}])
    r = run(e.execute(add_signal(sf), NOW))
    assert r["status"] == "skipped" and "inside blackout Monday open (11:00-11:30, Mon)" in r["reason"]
    e.update_settings({"blackouts": [{"start": "11:00", "end": "11:30", "days": [1, 2]}]})   # not Monday
    assert run(e.execute(add_signal(sf, dedupe_key="b"), NOW))["status"] == "open"


def test_blackout_wins_over_trading_window(sf):
    e = make(sf, session_filter=True, sessions=["London"], blackouts=[{"start": "10:00", "end": "12:00"}])
    assert "inside blackout" in run(e.execute(add_signal(sf), NOW))["reason"]


def test_overnight_window_runs_into_the_next_day():
    w = ex.TimeWindow(start="22:00", end="02:00", days=[4])           # Friday night
    tz = ex.ZoneInfo("Africa/Lagos")
    assert w.contains(datetime(2026, 12, 18, 23, 0, tzinfo=tz))       # Fri 23:00
    assert w.contains(datetime(2026, 12, 19, 1, 30, tzinfo=tz))       # Sat 01:30
    assert not w.contains(datetime(2026, 12, 19, 2, 0, tzinfo=tz))
    assert not w.contains(datetime(2026, 12, 17, 23, 0, tzinfo=tz))   # Thursday
    assert ex.TimeWindow(start="00:00", end="00:00", days=[0]).contains(datetime(2026, 12, 14, 18, 0, tzinfo=tz))


def test_one_off_blackout_period(sf):
    e = make(sf, blackout_periods=[{"start": "2026-12-14T09:00", "end": "2026-12-14T12:00", "label": "CPI"}])
    assert "inside blackout period CPI (2026-12-14 09:00 to 2026-12-14 12:00)" in run(e.execute(add_signal(sf), NOW))["reason"]
    e.update_settings({"blackout_periods": [{"start": "2026-12-15T09:00", "end": "2026-12-15T12:00"}]})
    assert run(e.execute(add_signal(sf, dedupe_key="b"), NOW))["status"] == "open"


@pytest.mark.parametrize("bad", [
    {"sessions": ["Tokyo"]},
    {"blackouts": [{"start": "25:00", "end": "26:00"}]},
    {"blackouts": [{"start": "10:00", "end": "11:00", "days": [7]}]},
    {"blackout_periods": [{"start": "2026-12-15T12:00", "end": "2026-12-15T09:00"}]},
])
def test_trading_hours_validation(sf, bad):
    e = make(sf)
    with pytest.raises(Exception):
        e.update_settings(bad)

def test_history_filters_and_stats_by_strategy_and_pair(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/h.db")
    from app.api import main
    with TestClient(main.app) as c:
        sf = main.rt.sf
        rows = [  # strategy, symbol, status, profit, risk, days ago
            ("Breakout and retest", "EURUSD", "closed", 100.0, 50.0, 1),
            ("Breakout and retest", "EURUSD", "closed", -50.0, 50.0, 2),
            ("Breakout and retest", "XAUUSD", "closed", 25.0, 50.0, 3),
            ("Sweep + MSS", "EURUSD", "closed", -50.0, 50.0, 40),
            ("Sweep + MSS", "GBPUSD", "rejected", None, None, 1),
            ("Sweep + MSS", "EURUSD", "open", None, 50.0, 0),       # still open: not history
        ]
        for i, (st, sym, status, profit, risk, ago) in enumerate(rows):
            sid = add_signal(sf, dedupe_key=f"k{i}", symbol=sym, setup_type=st)
            with sf() as db:
                when = datetime.now(timezone.utc) - timedelta(days=ago)
                db.add(AutoTrade(signal_id=sid, client_id=f"c{i}", created_at=when, symbol=sym, direction="BUY",
                                 kind="market", account="demo", status=status, entry=1.1, stop=1.09,
                                 risk_money=risk, profit=profit, exit_price=1.11 if status == "closed" else None,
                                 closed_at=when if status in ("closed", "rejected") else None))
                db.commit()
        h = c.get("/api/exec/history").json()
        assert h["total"] == 4 and h["stats"]["closed"] == 4 and h["stats"]["net_profit"] == 25.0
        assert h["options"]["strategies"] == ["Breakout and retest", "Sweep + MSS"]
        assert h["options"]["symbols"] == ["EURUSD", "GBPUSD", "XAUUSD"]
        by = {g["key"]: g for g in h["by_strategy"]}
        assert by["Breakout and retest"]["win_rate"] == round(2 / 3, 3) and by["Breakout and retest"]["total_r"] == 1.5
        assert by["Breakout and retest"]["profit_factor"] == 2.5 and by["Sweep + MSS"]["net_profit"] == -50.0
        assert {g["key"]: g["closed"] for g in h["by_symbol"]} == {"EURUSD": 3, "XAUUSD": 1}

        f = c.get("/api/exec/history", params={"strategy": "Breakout and retest", "symbol": "eurusd"}).json()
        assert f["total"] == 2 and {t["strategy"] for t in f["trades"]} == {"Breakout and retest"}
        assert f["stats"]["net_profit"] == 50.0 and [t["r"] for t in f["trades"]] == [2.0, -1.0]

        assert c.get("/api/exec/history", params={"days": 30}).json()["stats"]["closed"] == 3
        u = c.get("/api/exec/history", params={"strategy": "Sweep + MSS", "include_unfilled": True}).json()
        assert u["stats"]["orders"] == 2 and u["stats"]["not_filled"] == 1 and u["stats"]["closed"] == 1


def test_market_entry_needs_the_minimum_rr_from_the_current_price(sf):
    # Entry 1.1000, stop 1.0980, TP1 1.1040. Ask 1.1004 is only 0.2R past the entry (drift allowed),
    # but TP1 from there is 36 / 24 pips = 1:1.5, below the setup's 1:2.
    tr = trader()
    e = make(sf, tr, FakeMD(bid=1.1003, ask=1.1004))
    r = run(e.execute(add_signal(sf, payload={"min_rr_required": 2.0}), NOW))
    assert "R:R at the current price is 1:1.50" in r["reason"] and tr.fake.calls == []
    # At the planned price the R:R holds and the order goes out.
    ok = make(sf, tr, FakeMD())
    # (Ask 1.1001: 39 / 21 pips = 1:1.86, so this one needs a TP1 a little further away.)
    r = run(ok.execute(add_signal(sf, dedupe_key="k2", tp1=1.1045, payload={"min_rr_required": 2.0}), NOW))
    assert r["status"] == "open", r


def test_confirmed_limit_signal_is_placed(sf):
    tr = trader()
    e = make(sf, tr)
    r = run(e.execute(add_signal(sf, order_type="limit", entry=1.0995, stop=1.0975), NOW))
    assert r["status"] == "pending" and tr.fake.calls[0][1]["kind"] == "limit"


def test_performance_stats_filter_by_strategy_and_pair(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/p.db")
    from app.api import main
    with TestClient(main.app) as c:
        sf = main.rt.sf
        with sf() as db:       # the app may still hold an earlier test's database
            for m in (AutoTrade, ExecutedTrade, Signal):
                db.query(m).delete()
            db.commit()
        now = datetime.now(timezone.utc)
        rows = [("Breakout and retest", "EURUSD", 2.0, 1), ("Breakout and retest", "EURUSD", -1.0, 2),
                ("Breakout and retest", "XAUUSD", 1.0, 3), ("Sweep + MSS", "EURUSD", -1.0, 40), ("Sweep + MSS", "GBPUSD", None, 1)]
        ids = []
        for i, (st, sym, r, ago) in enumerate(rows):
            when = now - timedelta(days=ago)
            ids.append(add_signal(sf, dedupe_key=f"p{i}", symbol=sym, setup_type=st, created_at=when, outcome_r=r,
                                  closed_at=when if r is not None else None, status="tp1" if r and r > 0 else "stopped"))
        s = c.get("/api/journal/stats").json()
        assert s["total_signals"] == 5 and s["closed"] == 4 and s["total_r"] == 1.0
        assert s["options"]["strategies"] == ["Breakout and retest", "Sweep + MSS"]
        b = s["by_setup"]["Breakout and retest"]
        assert (b["n"], b["wins"], b["r"], b["profit_factor"]) == (3, 2, 2.0, 3.0)
        assert s["by_strategy_symbol"]["Breakout and retest · EURUSD"]["n"] == 2
        f = c.get("/api/journal/stats", params={"strategy": "Breakout and retest", "symbol": "eurusd"}).json()
        assert f["closed"] == 2 and f["total_r"] == 1.0 and list(f["by_instrument"]) == ["EURUSD"]
        assert c.get("/api/journal/stats", params={"days": 30}).json()["closed"] == 3

        with sf() as db:
            db.add_all([ExecutedTrade(signal_id=ids[0], symbol="EURUSD", direction="BUY", opened_at=now, entry=1.1, stop=1.09,
                                      lots=1, exit_price=1.12, pnl=200),
                        ExecutedTrade(signal_id=ids[3], symbol="EURUSD", direction="BUY", opened_at=now, entry=1.1, stop=1.09,
                                      lots=1, exit_price=1.09, pnl=-100),
                        ExecutedTrade(symbol="XAUUSD", direction="SELL", opened_at=now, entry=2000, stop=2010, lots=1)])
            db.commit()
        e = c.get("/api/journal/executed").json()
        assert len(e["trades"]) == 3 and e["closed"] == 2 and e["total_pnl"] == 100
        assert e["by_strategy"]["Breakout and retest"]["pnl"] == 200 and e["by_strategy"]["Sweep + MSS"]["r"] == -1.0
        assert "No signal linked" in e["options"]["strategies"]
        e2 = c.get("/api/journal/executed", params={"strategy": "Sweep + MSS"}).json()
        assert len(e2["trades"]) == 1 and e2["total_r"] == -1.0


def test_risk_pct_allows_up_to_20(sf):
    e = ex.Executor(sf, trader(), FakeMD())
    e.update_settings({"risk_pct": 20})
    with pytest.raises(Exception):
        e.update_settings({"risk_pct": 20.5})


def test_history_and_performance_filter_by_pair_category(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/c.db")
    from app.api import main
    with TestClient(main.app) as c:
        sf = main.rt.sf
        with sf() as db:
            for m in (AutoTrade, ExecutedTrade, Signal):
                db.query(m).delete()
            db.commit()
        now = datetime.now(timezone.utc)
        for i, (sym, cat, r) in enumerate([("EURUSD", "major", 2.0), ("EURGBP", "minor", -1.0), ("XAUUSD", "metal", 1.0),
                                           ("BTCUSD", "crypto", -1.0), ("GBPUSD", "major", 1.0)]):
            sid = add_signal(sf, dedupe_key=f"c{i}", symbol=sym, category=cat, setup_type="Zone pullback",
                             created_at=now, outcome_r=r, closed_at=now)
            with sf() as db:
                db.add(AutoTrade(signal_id=sid, client_id=f"cc{i}", created_at=now, symbol=sym, direction="BUY", kind="market",
                                 account="demo", status="closed", entry=1.1, stop=1.09, risk_money=50.0, profit=50.0 * r,
                                 exit_price=1.1 + 0.01 * r, closed_at=now))
                db.add(ExecutedTrade(signal_id=sid, symbol=sym, direction="BUY", opened_at=now, entry=1.1, stop=1.09, lots=1,
                                     exit_price=1.1 + 0.01 * r, pnl=100 * r))
                db.commit()
        h = c.get("/api/exec/history").json()
        assert h["options"]["categories"] == ["major", "minor", "metal", "crypto"]
        assert h["options"]["symbol_category"]["XAUUSD"] == "metal"
        assert {g["key"]: g["closed"] for g in h["by_category"]} == {"major": 2, "minor": 1, "metal": 1, "crypto": 1}
        hm = c.get("/api/exec/history", params={"category": "major"}).json()
        assert hm["total"] == 2 and hm["stats"]["net_profit"] == 150.0
        s = c.get("/api/journal/stats", params={"category": "major"}).json()
        assert s["closed"] == 2 and s["total_r"] == 3.0 and set(s["by_instrument"]) == {"EURUSD", "GBPUSD"}
        assert c.get("/api/journal/stats").json()["by_category"]["crypto"]["r"] == -1.0
        e = c.get("/api/journal/executed", params={"category": "minor"}).json()
        assert len(e["trades"]) == 1 and e["total_pnl"] == -100 and e["by_category"]["minor"]["n"] == 1

def test_daily_loss_pct_allows_up_to_100(sf):
    e = ex.Executor(sf, trader(), FakeMD())
    e.update_settings({"daily_loss_pct": 40})
    with pytest.raises(Exception):
        e.update_settings({"daily_loss_pct": 101})


# ------------------------------------------------------------------ strategies used for auto-trading
def test_only_chosen_strategies_are_auto_traded(sf):
    e = make(sf, all_strategies=False, strategies=["sweep_mss", "nope", "custom:Gold scalp", "sweep_mss"])
    assert e.settings().strategies == ["sweep_mss", "custom:Gold scalp"]   # unknown dropped, de-duplicated
    r = run(e.execute(add_signal(sf, setup_type="Breakout and retest", payload={"strategy": "breakout_retest"}), NOW))
    assert r["status"] == "skipped" and "Breakout and retest is not in the strategies chosen" in r["reason"]
    sid = add_signal(sf, symbol="GBPUSD", dedupe_key="g", setup_type="Custom: Gold scalp")   # older signal: no key
    assert run(e.execute(sid, NOW))["status"] == "open"


def test_pair_strategies_replace_the_global_choice(sf):
    e = make(sf, all_strategies=False, strategies=["sweep_mss"], max_open_trades=5,
             pair_strategies={"xauusd": ["apa"], "NOTAPAIR": ["apa"], "GBPUSD": []})
    assert e.settings().pair_strategies == {"GBPUSD": [], "XAUUSD": ["apa"]}
    apa = {"setup_type": "A.P.A (Advanced Price Action)", "payload": {"strategy": "apa"}}
    sweep = {"setup_type": "Liquidity sweep + market structure shift", "payload": {"strategy": "sweep_mss"}}
    # EURUSD has no pair choice, so the global list applies
    assert "not in the strategies chosen" in run(e.execute(add_signal(sf, dedupe_key="a", **apa), NOW))["reason"]
    assert run(e.execute(add_signal(sf, dedupe_key="b", **sweep), NOW))["status"] == "open"
    # XAUUSD: only A.P.A, whatever the global list says
    r = run(e.execute(add_signal(sf, symbol="XAUUSD", dedupe_key="c", **sweep), NOW))
    assert "not in your strategy choice for XAUUSD" in r["reason"]
    assert run(e.execute(add_signal(sf, symbol="XAUUSD", dedupe_key="d", **apa), NOW))["status"] == "open"
    # GBPUSD: an empty choice trades nothing
    r = run(e.execute(add_signal(sf, symbol="GBPUSD", dedupe_key="e", **sweep), NOW))
    assert "no strategy is chosen for auto-trading in your strategy choice for GBPUSD" in r["reason"]


def test_pair_choice_applies_even_when_every_strategy_is_allowed(sf):
    e = make(sf, pair_strategies={"EURUSD": ["zone_pullback"]})
    r = run(e.execute(add_signal(sf, setup_type="Breakout and retest"), NOW))
    assert r["status"] == "skipped" and "Breakout and retest is not in your strategy choice for EURUSD" in r["reason"]
    assert run(e.execute(add_signal(sf, dedupe_key="z", setup_type="Trend pullback to demand"), NOW))["status"] == "open"


def test_all_strategies_keeps_the_saved_choice_and_follows_a_rename(sf):
    e = make(sf, all_strategies=False, strategies=["custom:Old"], pair_strategies={"XAUUSD": ["custom:Old", "apa"]})
    e.update_settings({"all_strategies": True})
    assert e.settings().strategies == ["custom:Old"]
    e.rename_strategy("custom:Old", "custom:New")
    cfg = e.settings()
    assert cfg.strategies == ["custom:New"] and cfg.pair_strategies == {"XAUUSD": ["custom:New", "apa"]}


def test_minimum_score_per_strategy(sf):
    e = make(sf, min_score=80, max_open_trades=5, max_trades_per_day=10,
             strategy_min_scores={"apa": 90, "sweep_mss": 76, "nonsense": 10})
    assert e.settings().strategy_min_scores == {"apa": 90, "sweep_mss": 76}
    apa, sweep = {"payload": {"strategy": "apa"}}, {"payload": {"strategy": "sweep_mss"}}
    # stricter than the general minimum
    r = run(e.execute(add_signal(sf, dedupe_key="a", score=89, **apa), NOW))
    assert r["status"] == "skipped" and "below the execution minimum 90 for A.P.A" in r["reason"]
    assert run(e.execute(add_signal(sf, dedupe_key="b", score=90, **apa), NOW))["status"] == "open"
    # looser than the general minimum
    assert run(e.execute(add_signal(sf, symbol="GBPUSD", dedupe_key="c", score=76, **sweep), NOW))["status"] == "open"
    # a strategy without its own score, and one that cannot be told, use the general minimum
    for i, kw in enumerate(({"payload": {"strategy": "zone_pullback"}}, {"setup_type": "unknown"})):
        r = run(e.execute(add_signal(sf, symbol="AUDUSD", dedupe_key=f"d{i}", score=79, **kw), NOW))
        assert r["reason"].endswith("below the execution minimum 80")
    e.update_settings({"strategy_min_scores": {}})          # clearing it goes back to the general minimum
    assert run(e.execute(add_signal(sf, symbol="USDJPY", dedupe_key="e", score=80, **apa), NOW))["status"] == "open"


def test_strategy_minimum_score_is_validated_and_follows_a_rename(sf):
    e = make(sf, strategy_min_scores={"custom:Old": 85, "apa": 90})
    with pytest.raises(ValueError):
        e.update_settings({"strategy_min_scores": {"apa": 101}})
    e.rename_strategy("custom:Old", "custom:New")
    assert e.settings().strategy_min_scores == {"custom:New": 85, "apa": 90}


def test_half_size_signals_and_the_loss_streak_rule(sf):
    tr = trader()
    e = make(sf, tr, risk_pct=1.0, max_open_trades=5, max_trades_per_day=10, daily_loss_pct=50)
    rule = {"size_mult": 0.5, "loss_streak": {"after": 2, "action": "half_size"}}
    run(e.execute(add_signal(sf, payload=rule), NOW))
    assert tr.fake.calls[-1][1]["risk_money"] == 25.0                  # half of 1% of 5000
    with sf() as db:                                                   # two losses in a row earlier today
        for i, pr in enumerate((-50.0, -50.0)):
            db.add(AutoTrade(signal_id=900 + i, client_id=f"x{i}", created_at=NOW - timedelta(hours=3),
                             symbol="USDJPY", direction="BUY", kind="market", account="demo", entry=1, stop=0.9,
                             current_stop=0.9, tp=1.2, risk_money=50, status="closed", profit=pr,
                             closed_at=NOW - timedelta(hours=2 - i)))
        db.commit()
    run(e.execute(add_signal(sf, symbol="GBPUSD", dedupe_key="g", payload={"loss_streak": rule["loss_streak"]}), NOW))
    assert tr.fake.calls[-1][1]["risk_money"] == 25.0                  # full size halved after the streak
    stop = {"loss_streak": {"after": 2, "action": "stop"}}
    r = run(e.execute(add_signal(sf, symbol="AUDUSD", dedupe_key="a", payload=stop), NOW))
    assert r["status"] == "skipped" and "2 losses in a row" in r["reason"]
    run(e.execute(add_signal(sf, symbol="NZDUSD", dedupe_key="n"), NOW))
    assert tr.fake.calls[-1][1]["risk_money"] == 50.0                  # other strategies keep their size


def test_follow_the_strategys_own_exits(sf):
    """A strategy with "auto-trading follows this strategy's exits": its TP, break-even trigger and time stop
    replace the auto-trading settings for that trade."""
    tr = trader()
    e = make(sf, tr, exit_on_choch=False, take_profit="tp1", breakeven_at_r=0)
    cb = NOW + timedelta(hours=2)
    sid = add_signal(sf, tp1=1.1050, tp2=1.1050, tp3=1.1050,
                     payload={"follow_exits": True, "tp_weights": [1.0, 0.0, 0.0], "be_r": 0.5,
                              "close_by": cb.isoformat(), "close_reason": "Time stop: 24 H1 candles after entry."})
    assert run(e.execute(sid, NOW))["status"] == "open"
    assert tr.fake.calls[0][1]["tp"] == 1.105
    tr.fake.positions[0]["price_current"] = 1.1012          # +0.55R from the 1.1001 fill (risk 21 pips)
    assert run(e.manage(NOW + timedelta(minutes=5)))[0]["event"] == "breakeven"   # setting is off, strategy's 0.5R wins
    ev = run(e.manage(cb + timedelta(minutes=1)))
    assert ev[0]["event"] == "closed" and tr.fake.calls[-1][0] == "close"
    with sf() as db:
        assert db.query(AutoTrade).one().close_reason == "Time stop: 24 H1 candles after entry."


def test_without_follow_the_auto_trading_settings_apply(sf):
    tr = trader()
    e = make(sf, tr, exit_on_choch=False, take_profit="tp1", breakeven_at_r=0)
    sid = add_signal(sf, payload={"tp_weights": [1.0, 0.0, 0.0], "be_r": 0.5,
                                  "close_by": (NOW + timedelta(hours=1)).isoformat()})
    run(e.execute(sid, NOW))
    assert tr.fake.calls[0][1]["tp"] == 1.104
    tr.fake.positions[0]["price_current"] = 1.1030
    assert run(e.manage(NOW + timedelta(hours=2))) == []


def test_stop_entry_signal_is_sent_as_a_stop_order_and_followed(sf):
    tr = trader()
    e = make(sf, tr)
    sid = add_signal(sf, order_type="stop", direction="SELL", entry=1.0990, stop=1.1030, tp1=1.0970, tp2=1.0970,
                     tp3=1.0970, rr=[0.5] * 3, payload={"min_rr_required": 0.0})
    assert run(e.execute(sid, NOW))["status"] == "pending"
    body = tr.fake.calls[-1][1]
    assert (body["kind"], body["side"], body["price"], body["sl"], body["tp"]) == ("stop", "SELL", 1.0990, 1.1030, 1.0970)
    run(e.manage(NOW + timedelta(hours=5)))                 # past expiry, never filled
    assert ("cancel", tr.fake.n) in tr.fake.calls
    assert any("stop order cancelled" in m for _, m in logs(sf))


# ------------------------------------------------------------------ part of the profit at TP1
SPLIT = {"partial_tp1": True, "partial_tp1_pct": 50, "take_profit": "tp2", "exit_on_choch": False}


def open_split(sf, tr, sig=None, **settings):
    e = make(sf, tr, **{**SPLIT, **settings})
    r = run(e.execute(add_signal(sf, **(sig or {})), NOW))
    return e, r


def gone(tr, ticket, exit_price, profit):
    """MT5 closed this position (target or stop)."""
    tr.fake.positions[:] = [p for p in tr.fake.positions if p["ticket"] != ticket]
    tr.fake.closed_info[ticket] = {"closed": True, "exit_price": exit_price, "profit": profit, "closed_at": NOW.isoformat()}


def test_split_is_off_by_default_and_needs_a_further_target(sf):
    assert ex.ExecSettings().partial_tp1 is False and ex.ExecSettings().tp1_max_r == 2
    e = make(sf, **SPLIT)
    with pytest.raises(ValueError, match="TP2 or TP3"):
        e.update_settings({"take_profit": "tp1"})
    with pytest.raises(ValueError):
        e.update_settings({"partial_tp1_pct": 100})


@pytest.mark.parametrize("sig, settings, part, final", [
    ({}, {}, 1.1040, 1.1060),                                              # TP1 is exactly 2R
    ({"tp1": 1.1030}, {}, 1.1030, 1.1060),                                 # nearer than 2R: the signal's own TP1
    ({"tp1": 1.1050}, {"take_profit": "tp3"}, 1.1040, 1.1080),             # 2.5R: limited to 2R
    ({"tp1": 1.1050}, {"tp1_max_r": 1.5}, 1.1030, 1.1060),
    ({"tp1": 1.1050}, {"tp1_max_r": 0}, 1.1050, 1.1060),                   # no limit
    ({"tp1": 1.1050, "tp2": 1.1050, "tp3": 1.1050}, {}, 1.1040, 1.1050),   # one 2.5R target (News Shock)
    ({"tp1": 1.1040, "tp2": 1.1040, "tp3": 1.1040}, {}, None, 1.1040),     # one 2R target: nothing to split
    ({"tp1": 1.1030, "payload": {"tp_capped": "H4 block"}}, {}, None, 1.1030),
    ({"payload": {"follow_exits": True, "tp_weights": [0.5, 0, 0.5]}}, {}, None, 1.1080),
    ({"direction": "SELL", "stop": 1.1020, "tp1": 1.0950, "tp2": 1.0940, "tp3": 1.0930}, {}, 1.0960, 1.0940),
])
def test_where_the_two_parts_close(sf, sig, settings, part, final):
    tr = trader()
    _, r = open_split(sf, tr, sig, **settings)
    body = tr.fake.calls[0][1]
    assert r["status"] == "open" and body["tp"] == pytest.approx(final)
    assert body.get("tp1") == (pytest.approx(part) if part else None)
    assert body.get("tp1_pct") == (50 if part else None)


def test_tp1_part_closes_then_the_rest_is_managed_and_the_profit_is_added_up(sf):
    tr = trader()
    e, _ = open_split(sf, tr)
    main, part = [p["ticket"] for p in tr.fake.positions]
    for p in tr.fake.positions:
        p["price_current"] = 1.1025
    assert run(e.manage(NOW))[0]["event"] == "breakeven"                  # both halves
    assert [c[1] for c in tr.fake.calls if c[0] == "modify"] == [main, part]
    gone(tr, part, 1.1040, 46.8)
    assert run(e.manage(NOW))[0]["event"] == "tp1_part"
    assert run(e.manage(NOW)) == []                                       # told once
    with sf() as db:
        assert db.query(AutoTrade).one().status == "open"
    gone(tr, main, 1.1002, 1.3)
    run(e.manage(NOW))
    with sf() as db:
        t = db.query(AutoTrade).one()
        assert t.status == "closed" and t.profit == 48.1
        assert t.close_reason == "48% closed at TP1; the rest: stop-loss (breakeven)"
        assert t.exit_price == pytest.approx((1.1040 * 0.12 + 1.1002 * 0.13) / 0.25, abs=1e-6)
        assert db.get(ExecutedTrade, t.executed_id).pnl == 48.1


def test_both_parts_stopped_together_is_one_loss(sf):
    tr = trader()
    e, _ = open_split(sf, tr)
    main, part = [p["ticket"] for p in tr.fake.positions]
    gone(tr, main, 1.0980, -26.0)
    gone(tr, part, 1.0980, -24.0)
    assert [x["event"] for x in run(e.manage(NOW))] == ["closed"]
    with sf() as db:
        t = db.query(AutoTrade).one()
        assert t.profit == -50.0 and t.close_reason == "stop-loss" and t.exit_price == pytest.approx(1.0980)


def test_early_exits_and_the_kill_switch_close_both_parts(sf):
    tr = trader()
    e, _ = open_split(sf, tr, {"payload": {"tp_capped": None}})
    run(e.manage(NOW + timedelta(hours=13)))                              # past 17:00 New York
    assert tr.fake.positions == []
    with sf() as db:
        t = db.query(AutoTrade).one()
        assert t.status == "closed" and t.profit == 45.0 and "end of the trading day" in t.close_reason
    e2 = make(sf, tr, **SPLIT)
    run(e2.execute(add_signal(sf, dedupe_key="k2", symbol="GBPUSD"), NOW))
    assert len(run(e2.kill(NOW))["closed"]) == 2 and tr.fake.positions == []


def test_split_limit_order_fills_and_expires_as_one_trade(sf):
    tr = trader()
    e, r = open_split(sf, tr, {"order_type": "limit", "entry": 1.0995, "stop": 1.0975})
    assert r["status"] == "pending" and len(tr.fake.orders) == 2
    main, part = [o["ticket"] for o in tr.fake.orders]
    # One half fills a moment before the other: the trade is open and the waiting half is not taken for closed.
    fill = lambda n, c: {"ticket": n, "symbol": "EURUSD", "side": "BUY", "volume": 0.12, "price_open": 1.0995, "sl": 1.0975,  # noqa: E731
                         "tp": 1.1, "price_current": 1.0996, "profit": 0, "swap": 0, "comment": c, "opened": NOW.isoformat()}
    tr.fake.orders.pop()
    tr.fake.positions.append(fill(part, "ti:s1:tp1"))
    assert run(e.manage(NOW))[0]["event"] == "filled"
    assert run(e.manage(NOW)) == []
    tr.fake.orders.clear()
    tr.fake.positions.append(fill(main, "ti:s1"))
    assert run(e.manage(NOW)) == []
    with sf() as db:
        t = db.query(AutoTrade).one()
        assert t.status == "open" and t.position_ticket == main and t.volume == 0.25
    e.update_settings({"max_open_trades": 5})
    run(e.execute(add_signal(sf, dedupe_key="g", symbol="GBPUSD", order_type="limit", entry=1.0995, stop=1.0975), NOW))
    assert any(x["event"] == "expired" for x in run(e.manage(NOW + timedelta(hours=5)))) and tr.fake.orders == []


def test_a_position_that_stays_whole_says_why(sf):
    tr = trader()
    tr.fake.can_split = False                                             # e.g. a bridge from before this feature
    open_split(sf, tr)
    assert "not split at TP1: the MT5 bridge is an older version" in logs(sf)[-1][1]
    with sf() as db:
        assert db.query(AutoTradePart).count() == 0


def test_profit_taken_at_tp1_counts_towards_the_daily_limit(sf):
    tr = trader()
    e, _ = open_split(sf, tr, max_open_trades=5, max_trades_per_day=5)
    gone(tr, tr.fake.positions[1]["ticket"], 1.1040, 60.0)
    run(e.manage(NOW))
    tr.fake.positions[0]["profit"] = -110.0                               # -110 + 60 is inside the limit of 100
    assert run(e.execute(add_signal(sf, symbol="GBPUSD", dedupe_key="g"), NOW))["status"] == "open"


def test_switch_a_running_trade_to_the_signals_own_tp1_and_back(sf):
    tr = trader()
    e, r = open_split(sf, tr, {"tp1": 1.1050})
    part = tr.fake.positions[1]["ticket"]
    assert run(e.set_tp1(r["trade_id"], "signal")) == 1.1050 and tr.fake.calls[-1] == ("set_tp", part, 1.1050)
    assert run(e.set_tp1(r["trade_id"], "limit")) == pytest.approx(1.1040)
    run(e.set_tp1(r["trade_id"], "signal"))
    gone(tr, part, 1.1050, 58.0)
    run(e.manage(NOW))
    assert "TP1 reached" in logs(sf)[-1][1]
    with pytest.raises(ValueError, match="already closed"):
        run(e.set_tp1(r["trade_id"], "limit"))
    with pytest.raises(LookupError):
        run(e.set_tp1(99, "limit"))


def test_nothing_to_switch_when_the_signals_tp1_is_inside_the_limit(sf):
    tr = trader()
    e, r = open_split(sf, tr, {"tp1": 1.1030})
    with pytest.raises(ValueError, match="not limited"):
        run(e.set_tp1(r["trade_id"], "signal"))


def test_max_risk_amount_limits_the_money_at_risk(sf):
    tr = trader(balance=200.0)
    e = make(sf, tr, risk_pct=20, max_risk_amount=30)
    run(e.execute(add_signal(sf), NOW))
    body = tr.fake.calls[0][1]
    assert body["risk_money"] == 30.0 and body["max_risk_money"] == 30.0
    cfg = e.settings()
    assert cfg.risk_money(100) == 20.0                      # 20% is below the maximum, so the percentage applies
    assert cfg.risk_money(200, 0.5) == 15.0                 # half size halves the limited amount
    e.update_settings({"max_risk_amount": 0})
    assert e.settings().risk_money(200) == 40.0             # 0 = no limit
    with pytest.raises(ValueError):
        e.update_settings({"max_risk_amount": -1})
