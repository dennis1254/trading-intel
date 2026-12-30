"""Trades opened by hand: reading, analysing, comparing, and what reaches auto-trading."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from app import execution as ex
from app.db.models import (AutoTrade, BacktestRun, CustomStrategyRow, ExecutedTrade, LearnedRule, ManualTrade)
from app.engine import adaptive as ad
from app.engine import manual as mn
from app.engine import manual_strategy as ms
from app.engine.exits import ExitSettings
from app.engine.strategies import StrategySet, load_active
from app.engine.trade_rules import TradeRules
from app.instruments import INSTRUMENTS
from test_adaptive import closed_signal
from test_execution import NOW, FakeMD, add_signal, sf, trader  # noqa: F401  (sf is a fixture)

T0 = datetime(2026, 1, 5, 9, tzinfo=timezone.utc)
EUR = INSTRUMENTS["EURUSD"]


def pos(ticket, opened, *, side="BUY", entry=1.1, sl=1.095, **kw):
    return {"ticket": ticket, "symbol": "EURUSD", "broker_symbol": "EURUSDm", "side": side, "volume": 0.1, "entry": entry,
            "opened": opened.isoformat(), "order_sl": sl, "order_tp": None, "risk_per_price": 10_000.0, **kw}


class Bridge:
    configured = True

    def __init__(self, open_=(), closed=(), error=None):
        self.open, self.closed, self.error, self.days = list(open_), list(closed), error, []

    async def manual(self, days, symbols):
        self.days.append(days)
        if self.error:
            raise ex.BridgeError(self.error)
        return {"login": 7, "demo": True, "currency": "USD", "balance": 1000.0, "open": self.open, "closed": self.closed}


def live(ticket, opened, sl=None, price=1.1, profit=0.0, **kw):
    return pos(ticket, opened, sl=kw.pop("order_sl", None), **kw) | {"sl": sl, "tp": None, "price": price, "profit": profit}


def done(ticket, opened, exit_price, profit, how="hand", hours=3, **kw):
    return pos(ticket, opened, **kw) | {"exit_price": exit_price, "profit": profit, "exit": how,
                                        "closed": (opened + timedelta(hours=hours)).isoformat()}


# ------------------------------------------------------------------ reading
def test_sync_follows_a_trade_from_open_to_close(sf):
    b = Bridge([live(1, NOW - timedelta(minutes=5))])
    asyncio.run(mn.sync(sf, b, NOW))
    assert b.days == [3, 365]                       # the first time, the whole last year
    b.open = [live(1, NOW - timedelta(minutes=5), sl=1.0950, price=1.105, profit=50)]
    asyncio.run(mn.sync(sf, b, NOW + timedelta(minutes=1)))
    assert b.days == [3, 365, 3]
    with sf() as db:
        t = db.query(ManualTrade).one()
        assert (t.stop, t.stop_source, t.balance, mn.result_r(t)) == (1.095, "later", 1000.0, 1.0)
    b.open = [live(1, NOW - timedelta(minutes=5), sl=1.101)]            # moved into profit: the risk taken stays the first stop
    asyncio.run(mn.sync(sf, b, NOW + timedelta(minutes=2)))
    b.open, b.closed = [], [done(1, NOW - timedelta(minutes=5), 1.101, 9.3, "stop", sl=None)]
    asyncio.run(mn.sync(sf, b, NOW + timedelta(hours=4)))
    with sf() as db:
        t = db.query(ManualTrade).one()
        assert (t.stop, t.exit_kind, t.closed_at is not None, mn.result_r(t)) == (1.095, "stop", True, 0.186)


def test_an_old_or_missing_bridge_is_explained(sf):
    assert "older version" in asyncio.run(mn.sync(sf, Bridge(error="bridge HTTP 404: Not Found"), NOW))["error"]
    assert "not set up" in asyncio.run(mn.sync(sf, SimpleNamespace(configured=False), NOW))["error"]


def test_journal_entries_count_once_and_auto_trades_never(sf):
    kw = dict(symbol="EURUSD", direction="BUY", entry=1.1, stop=1.09, lots=0.1, exit_price=1.11)
    with sf() as db:
        auto, typed, twin = (ExecutedTrade(opened_at=T0 + timedelta(days=i), closed_at=T0 + timedelta(days=i, hours=2), **kw) for i in range(3))
        db.add_all([auto, typed, twin])
        db.flush()
        db.add(AutoTrade(client_id="s1", executed_id=auto.id, symbol="EURUSD", direction="BUY", kind="market", account="demo",
                         status="closed", entry=1.1, stop=1.09))
        db.commit()
        typed_id = typed.id
    asyncio.run(mn.sync(sf, Bridge(closed=[done(5, T0 + timedelta(days=2, minutes=3), 1.11, 90)]), NOW))
    with sf() as db:
        assert sorted((t.login, t.ticket) for t in db.query(ManualTrade)) == [(0, typed_id), (7, 5)]


# ------------------------------------------------------------------ analysing, on made-up candles
def candles(end: datetime, drift=0.00002, seed=3) -> dict:
    """W1, D1, H1 and M15 cut from one M15 random walk that ends at 1.1."""
    n = 4 * 24 * 460
    rng = np.random.default_rng(seed)
    idx = pd.date_range(end=pd.Timestamp(end).floor("15min"), periods=n, freq="15min", tz="UTC")
    c = np.exp(np.cumsum(rng.normal(drift, 0.0006, n)))
    c = c / c[-1] * 1.1
    o = np.r_[c[0], c[:-1]]
    w = np.abs(rng.normal(0, 0.0003, n))
    m15 = pd.DataFrame({"open": o, "high": np.maximum(o, c) + w, "low": np.minimum(o, c) - w, "close": c, "volume": 100.0}, index=idx)
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    return {"M15": m15, **{tf: m15.resample(f).agg(agg).dropna() for tf, f in (("H1", "1h"), ("D1", "1D"), ("W1", "7D"))}}


def test_entry_analysis_never_looks_ahead():
    opened = datetime(2026, 3, 11, 13, 7, tzinfo=timezone.utc)
    data = candles(opened + timedelta(days=5))
    cut = {k: v[v.index < pd.Timestamp(opened)] for k, v in data.items()}
    changed = {k: v.copy() for k, v in data.items()}
    for tf, minutes in (("M15", 15), ("H1", 60), ("D1", 1440), ("W1", 10080)):
        late = changed[tf].index + pd.Timedelta(minutes=minutes) > pd.Timestamp(opened)
        changed[tf].loc[late] *= 1.5            # the future, and the candles still forming
    a, b = (mn.entry_info(EUR, d, "BUY", opened, StrategySet(), TradeRules()) for d in (cut, changed))
    assert a == b and a["trend"] in ("with", "against", "unclear") and a["condition"] in ad.CONDITIONS
    assert a["usual"] and set(a["facts"]) <= set(ms.FACTS)


def test_outcome_reads_the_path_and_replays_the_entry():
    opened = datetime(2026, 3, 11, 13, 7, tzinfo=timezone.utc)
    data = candles(opened)
    idx = pd.date_range("2026-03-11 13:00", periods=600, freq="15min", tz="UTC")
    px = np.full(600, 1.1)
    px[4:8], px[8:40], px[40:] = 1.102, 1.108, 1.0
    m15 = pd.DataFrame({"open": px, "high": px + 0.0001, "low": px - 0.0001, "close": px, "volume": 1.0}, index=idx)
    m15.iloc[0] = [1.1, 1.2, 1.0, 1.1, 1.0]         # the candle of the entry itself is not used
    data["M15"] = m15
    t = ManualTrade(symbol="EURUSD", direction="BUY", entry=1.1, stop=1.098, opened_at=opened, closed_at=opened + timedelta(hours=1, minutes=30),
                    exit_price=1.102, profit=20)
    rules, exits = TradeRules(), ExitSettings(exit_on_choch=False, breakeven_at_r=0)
    got = mn.outcome(EUR, data, t, exits, rules, opened + timedelta(days=6))
    assert got["mfe"] == pytest.approx(1.05) and got["mae"] == pytest.approx(-0.05)
    assert got["free"]["best"] == pytest.approx(4.05) and got["free"]["stopped"]
    assert got["auto"]["r"] == pytest.approx(3 - got["cost_r"], abs=0.01) and not got["pending"]


def test_analysis_estimates_the_risk_of_a_trade_without_a_stop(sf):
    opened = datetime(2026, 3, 11, 13, 7, tzinfo=timezone.utc)
    data = candles(opened + timedelta(days=6))

    class MD:
        async def history(self, inst, tf, start, end):
            df = data[tf]
            return SimpleNamespace(df=df[(df.index >= start) & (df.index < end)], simulated=False)
    asyncio.run(mn.sync(sf, Bridge(closed=[done(1, opened, 1.1, -1.0, sl=None)]), opened + timedelta(days=6)))
    assert asyncio.run(mn.analyse_new(sf, MD(), ExitSettings(), opened + timedelta(days=6))) == 1
    with sf() as db:
        t = db.query(ManualTrade).one()
        assert t.stop_source == "assumed" and t.entry - t.stop == pytest.approx(1.5 * t.entry_info["atr_h1"])
        assert t.outcome["auto"] and not t.outcome["pending"]
    row = mn.rows(sf)[0]
    assert "no_stop" in row["habits"] and any("estimate" in w for w in row["warnings"])
    assert asyncio.run(mn.analyse_new(sf, MD(), ExitSettings(), opened + timedelta(days=7))) == 0


# ------------------------------------------------------------------ many trades
def many(sf, rs, *, start=T0, step=1.0, symbol="EURUSD", info=None, ticket=100, hours=3, **kw):
    """Closed manual trades with these results in R."""
    with sf() as db:
        for i, r in enumerate(rs):
            at = start + timedelta(days=i * step)
            extra = info(i) if callable(info) else info or {}
            db.add(ManualTrade(login=7, ticket=ticket + i, account="demo", symbol=symbol, direction="BUY", volume=0.1, opened_at=at,
                               entry=1.1, stop=1.095, stop_source="order", risk_per_price=10_000.0, closed_at=at + timedelta(hours=hours),
                               exit_price=1.1 + 0.005 * r, exit_kind="hand", profit=50 * r,
                               entry_info={"condition": "trending", "trend": "with", "setups": [{"name": "A.P.A"}], "atr_h1": 0.0025,
                                           "facts": [], "usual": []} | extra,
                               **{"outcome": {"mfe": max(r, 0), "mae": min(r, 0), "cost_r": 0.02, "pending": False,
                                              "auto": {"r": 0.0, "reason": ""}, "free": {"best": 0, "stopped": True, "last": 0}}} | kw))
        db.commit()


def wave(n, mean, amp=0.3):
    return [mean + amp * (-1) ** i for i in range(n)]


def test_a_losing_habit_is_found(sf):
    many(sf, [x for i in range(30) for x in (0.6 + 0.1 * (-1) ** i, -0.8 + 0.1 * (-1) ** i)], step=0.5,
         info=lambda i: {"trend": "with" if i % 2 == 0 else "against"})
    got = mn.report(mn.closed_rows(mn.rows(sf)))
    assert got["suggestions"][0]["key"] == "habit:against_trend" and got["total"] == 60
    assert any("Against the higher-timeframe trend" in x for t in got["trades"] for x in t["against"])
    assert {t["cause"] for t in got["trades"]} == {"by_hand"}


def test_habits_that_depend_on_earlier_trades(sf):
    many(sf, [-1.0], start=T0)
    many(sf, [1.0], start=T0 + timedelta(hours=2), ticket=200)          # opened while the first was still open
    many(sf, [1.0], start=T0 + timedelta(hours=5, minutes=30), ticket=300)
    many(sf, [-1.0], start=T0 + timedelta(hours=3, minutes=30), ticket=400, symbol="GBPUSD")     # half an hour after its loss
    got = {t["opened"].hour * 60 + t["opened"].minute: t["habits"] for t in mn.rows(sf)}
    assert got == {540: set(), 660: {"stacked"}, 750: {"after_loss"}, 870: set()}


def auto(sf, rs, start=T0):
    with sf() as db:
        for i, r in enumerate(rs):
            at = start + timedelta(days=i)
            db.add(AutoTrade(client_id=f"a{i}", symbol="EURUSD", direction="BUY", kind="market", account="demo", status="closed",
                             entry=1.1, stop=1.095, risk_money=20, profit=20 * r, created_at=at, opened_at=at, closed_at=at))
        db.commit()


@pytest.mark.parametrize("mine,theirs,verdict", [(0.5, -0.4, "manual"), (-0.4, 0.5, "auto"), (0.1, 0.12, "even")])
def test_comparison_is_in_r_and_needs_more_than_luck(sf, mine, theirs, verdict):
    many(sf, wave(40, mine))
    auto(sf, wave(30, theirs), start=T0 + timedelta(days=5))
    got = mn.compare(mn.closed_rows(mn.rows(sf)), mn.auto_rows(sf))
    assert got["verdict"] == verdict and got["from"] == T0 + timedelta(days=5)
    assert got["manual"]["trades"] == 35 and got["auto"]["avg_r"] == pytest.approx(theirs)
    assert mn.compare(mn.closed_rows(mn.rows(sf))[:8], mn.auto_rows(sf))["verdict"] == "few"


def ranging_loses(sf, signals):
    """Your ranging trades lose. The platform's average `signals` there."""
    many(sf, [x for i in range(30) for x in (0.6 + 0.1 * (-1) ** i, -0.8 + 0.1 * (-1) ** i)], step=0.5,
         info=lambda i: {"condition": "trending" if i % 2 == 0 else "ranging"})
    for i in range(30):
        closed_signal(sf, i, 0.5 + 0.1 * (-1) ** i, "trending")
        closed_signal(sf, i, signals + 0.1 * (-1) ** i, "ranging")


def test_your_losses_change_auto_trading_only_when_its_own_results_agree_and_you_approve(sf):
    ranging_loses(sf, -0.6)
    news = mn.refresh(sf, NOW)
    assert ("*|condition|ranging", "skip") in [(n["key"], n["action"]) for n in news]
    assert ad.check(sf, "apa", "ranging", "London") is None                  # nothing before you say so
    ad.refresh(sf, NOW)
    with sf() as db:
        r = db.query(LearnedRule).filter_by(key="*|condition|ranging").one()
        assert r.proposed == "skip" and r.stats["manual"]["trades"] == 30    # the other learner leaves it alone
    ad.decide(sf, r.id, "approve", "skip")
    assert ad.check(sf, "sweep_mss", "ranging", None) == ("skip", "Skip every strategy in ranging markets")
    assert ad.check(sf, "sweep_mss", "trending", None) is None


def test_your_losses_alone_change_nothing(sf):
    ranging_loses(sf, 0.4)
    assert not [n for n in mn.refresh(sf, NOW) if n["key"].startswith("*")]


@pytest.mark.parametrize("trait,value,hit", [("symbol", "EURUSD", True), ("symbol", "GBPUSD", False),
                                             ("stretched", "yes", True), ("weekday", ad.weekday(NOW), True)])
def test_approved_changes_for_every_strategy_reach_an_order(sf, trait, value, hit):
    with sf() as db:
        db.add(LearnedRule(key=f"*|{trait}|{value}", strategy="*", trait=trait, value=value, active="skip"))
        db.commit()
    e = ex.Executor(sf, trader(), FakeMD())
    e.update_settings({"enabled": True})
    sid = add_signal(sf, payload={"status": "actionable", "strategy": "apa", "rsi_state": "overbought", "rsi_h1": 75})
    res = asyncio.run(e.execute(sid, NOW))
    assert (res["status"] == "skipped") == hit and (not hit or "learned adjustment" in res["reason"])


# ------------------------------------------------------------------ remarks on open trades
def test_remarks_on_an_open_trade_are_sent_once(sf):
    opened = NOW - timedelta(minutes=10)
    asyncio.run(mn.sync(sf, Bridge([live(1, opened, sl=1.095, price=1.106, profit=60)]), NOW))
    with sf() as db:
        t = db.query(ManualTrade).one()
        t.entry_info = {"condition": "trending", "trend": "against", "bias": "bearish", "rsi_state": "overbought", "rsi_h1": 78,
                        "atr_h1": 0.002, "setups": []}
        db.commit()
    sent = []

    class Tg:
        telegram_enabled = True

        async def send_telegram(self, text):
            sent.append(text)
    fake = trader()
    e = ex.Executor(sf, fake, FakeMD())
    for i in range(3):
        asyncio.run(mn.review_open(sf, e, None, Tg(), "http://x", NOW + timedelta(minutes=i)))
    assert len(sent) == 1 and "against the higher-timeframe trend" in sent[0] and "break-even" in sent[0]
    assert "5.0% of your balance" in sent[0]
    said = mn.open_out(sf)[0]["advice"]
    assert len(said) == 4 and fake.fake.calls == []                         # comments only, the trade is not touched


# ------------------------------------------------------------------ a strategy from your trades
GOOD = ["trend_H4_with", "choch_M15", "rsi_pullback"]


def edge(sf, r=0.5, free=None, usual=("trend_H4_with",), **kw):
    many(sf, wave(40, r), info={"facts": GOOD, "usual": [list(usual)] * 3},
         outcome={"mfe": 1, "mae": 0, "cost_r": 0.02, "pending": False, "auto": {"r": 0.0, "reason": ""},
                  "free": free or {"best": 2.1, "stopped": True, "last": 0}}, **kw)


def test_an_edge_becomes_a_strategy_for_the_pairs_traded_and_stays_off(sf):
    edge(sf)
    many(sf, wave(5, 0.4), symbol="GBPUSD", ticket=900, info={"facts": GOOD, "usual": [["trend_H4_with"]]},
         outcome={"mfe": 1, "mae": 0, "cost_r": 0.02, "pending": False, "auto": None, "free": {"best": 2.1, "stopped": True, "last": 0}})
    many(sf, wave(12, -0.3), symbol="USDJPY", ticket=700, info={"facts": GOOD, "usual": [["trend_H4_with"]]})
    news = mn.refresh(sf, NOW)
    assert [n["action"] for n in news] == ["strategy"]
    with sf() as db:
        row = db.query(CustomStrategyRow).one()
    d = row.definition
    assert not row.enabled and d["symbols"] == ["EURUSD", "GBPUSD"] and d["direction"] == "buy"     # not the pair that loses
    assert {c["type"] for c in d["conditions"]} == {"event", "indicator", "session"}                # H4 trend is usual there anyway
    assert d["targets"]["rr"] == 2.0 and d["stop"] == {"type": "atr", "multiple": 2.0}
    assert not load_active(sf).custom and mn.refresh(sf, NOW) == []


@pytest.mark.parametrize("kw,status", [({"r": -0.1}, "no_edge"), ({"r": 0.05}, "no_edge"),
                                       ({"free": {"best": 0.3, "stopped": True, "last": 0}}, "exits_only"),
                                       ({"usual": tuple(GOOD)}, "no_pattern"), ({"step": 0.05}, "few")])
def test_no_strategy_without_an_edge_that_rules_can_hold(sf, kw, status):
    edge(sf, **kw)
    mn.refresh(sf, NOW)
    assert ms.status(sf)["now"]["status"] == status
    with sf() as db:
        assert db.query(CustomStrategyRow).count() == 0


def test_approving_needs_a_backtest_of_the_strategy_as_it_is(sf):
    edge(sf)
    mn.refresh(sf, NOW)
    e = ex.Executor(sf, trader(), FakeMD())
    e.update_settings({"all_strategies": False, "strategies": ["apa"], "pair_strategies": {"EURUSD": ["apa"], "XAUUSD": ["apa"]}})
    with pytest.raises(ValueError):
        ms.approve(sf, e)
    with sf() as db:
        run = BacktestRun(status="ok", summary={"published": {"triggered": 50, "win_rate": 0.4, "expectancy_r": 0.1}}, config={})
        db.add(run)
        db.commit()
        rid = run.id
    had = ms.load(sf)
    ms.save(sf, had | {"run": {"id": rid, "definition": had["definition"] | {"expiry_hours": 9}}})
    with pytest.raises(ValueError):                                          # that run tested something else
        ms.approve(sf, e)
    ms.save(sf, had | {"run": {"id": rid, "definition": had["definition"]}})
    assert ms.status(sf)["backtest"]["avg_r"] == 0.1
    assert "switched on" in ms.approve(sf, e)
    cfg, key = e.settings(), "custom:My manual edge"
    assert cfg.strategies == ["apa", key] and cfg.pair_strategies == {"EURUSD": ["apa", key], "XAUUSD": ["apa"]}
    assert [c.name for c in load_active(sf).custom] == ["My manual edge"]
    many(sf, wave(30, 0.5), ticket=2000, start=T0 + timedelta(days=50), info={"facts": GOOD, "usual": []})
    assert mn.refresh(sf, NOW) == [] and ms.status(sf)["enabled"]            # an approved one is left alone


def test_a_deleted_strategy_needs_more_evidence_to_come_back(sf):
    edge(sf)
    mn.refresh(sf, NOW)
    with sf() as db:
        db.query(CustomStrategyRow).delete()
        db.commit()
    assert mn.refresh(sf, NOW) == [] and ms.status(sf)["id"] is None
    edge(sf, ticket=3000, start=T0 + timedelta(days=50))
    assert [n["action"] for n in mn.refresh(sf, NOW)] == ["strategy"]
