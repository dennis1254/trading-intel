"""Tests for backtesting, news intelligence and sentiment parsing (fixtures only)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from app.data.news import FEEDS, Feed, assess_rules, news_alignment, parse_feed
from app.data.providers import SimulatedProvider
from sqlalchemy import select

from app.engine import backtest as bt
from app.instruments import get

BOE = next(f for f in FEEDS if f.name == "Bank of England")
MEDIA = Feed("Test media", "https://example.invalid/rss")


# ------------------------------------------------------------------ backtest
def test_closed_before_has_no_lookahead():
    idx = pd.date_range("2026-12-01", periods=10, freq="1h", tz="UTC")
    df = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": np.arange(10.0), "volume": 1}, index=idx)
    t = pd.Timestamp("2026-12-01 05:00", tz="UTC")
    out = bt._closed_before(df, "H1", t, 100)
    assert out.index[-1] == pd.Timestamp("2026-12-01 04:00", tz="UTC")  # bar 04:00-05:00 closed at t
    assert out["close"].iloc[-1] == 4.0


def test_cost_in_r_eurusd():
    cfg = bt.BTConfig(symbols=["EURUSD"], start=datetime(2026, 1, 1, tzinfo=timezone.utc),
                      end=datetime(2026, 2, 1, tzinfo=timezone.utc))
    c = bt._cost_r(get("EURUSD"), 1.1000, 1.0980, cfg)
    # (1.2 + 2*0.2) pips / 20 pips = 0.08R, plus $7 / $200 risk per lot = 0.035R
    assert c == pytest.approx(0.115, abs=1e-3)


def test_cost_in_r_crypto_bps():
    cfg = bt.BTConfig(symbols=["BTCUSD"], start=datetime(2026, 1, 1, tzinfo=timezone.utc),
                      end=datetime(2026, 2, 1, tzinfo=timezone.utc))
    c = bt._cost_r(get("BTCUSD"), 50_000, 49_500, cfg)
    assert c == pytest.approx(50_000 * 12 / 10_000 / 500)


def _trade(score, net, t):
    tr = bt.BTTrade("EURUSD", t, "BUY", "x", "M15", "London", score, "", {}, "trending", 1.1, 1.09,
                    [1.12, 1.13, 1.14], [2, 3, 4])
    tr.triggered, tr.net_r = True, net
    return tr


def test_walk_forward_picks_threshold_from_past_only():
    base = datetime(2026, 1, 1)
    trades = []
    for i in range(200):
        score = 60 + (i % 4) * 10                     # 60, 70, 80, 90
        net = 1.0 if score >= 80 else -1.0
        trades.append(_trade(score, net, (base + timedelta(hours=i)).isoformat()))
    wf = bt.walk_forward(trades, folds=4, grid=(60, 70, 80, 90))
    assert all(f["in_sample"]["chosen_threshold"] >= 80 for f in wf["folds"])
    assert wf["combined_out_of_sample"]["win_rate"] == 1.0


def test_metrics_profit_factor_and_drawdown():
    ts = [_trade(80, r, f"2026-01-01T0{i}:00") for i, r in enumerate([2, -1, -1, 3])]
    m = bt.metrics(ts)
    assert m["profit_factor"] == pytest.approx(2.5)
    assert m["max_drawdown_r"] == pytest.approx(2.0)
    assert m["expectancy_r"] == pytest.approx(0.75)


def test_backtest_runs_end_to_end_on_simulated_history():
    sim = SimulatedProvider()

    async def loader(inst, tf, s, e):
        cs = await sim.history(inst, tf, s, e)
        return cs.df, "simulated", True

    start = datetime(2026, 11, 2, tzinfo=timezone.utc)
    cfg = bt.BTConfig(symbols=["BTCUSD"], start=start, end=start + timedelta(days=3), step_hours=2)
    rep = asyncio.run(bt.run(None, None, cfg, history_loader=loader))
    assert rep["simulated"] is True
    assert rep["data"]["BTCUSD"]["simulated"] is True
    assert "walk_forward" in rep and "by_score_band" in rep
    for t in rep["trades"]:
        assert t["time"] >= start.isoformat()


def _acct_trade(sym, time, closed, entry, stop, net_r, published=True):
    t = bt.BTTrade(sym, time, "BUY", "x", "M15", "London", 80, "A", {}, "trending", entry, stop,
                   [entry + 1, entry + 2, entry + 3], [1, 2, 3], triggered=True, net_r=net_r, published=published)
    t.filled, t.closed = time, closed
    return t


def test_account_fixed_lots_turns_r_into_money():
    # EURUSD: 1 lot = 100,000 units, 20-pip stop = $200 per lot. 0.5 lots -> $100 per R.
    trades = [_acct_trade("EURUSD", "2026-11-02T08:00", "2026-11-02T12:00", 1.1000, 1.0980, 2.0),
              _acct_trade("EURUSD", "2026-11-03T08:00", "2026-11-03T12:00", 1.1000, 1.0980, -1.0),
              _acct_trade("EURUSD", "2026-11-04T08:00", "2026-11-04T12:00", 1.1000, 1.0980, 5.0, published=False)]
    acc = bt.simulate_account(trades, 10_000, 0.5, 1.0)
    assert [t.pnl for t in trades[:2]] == [200.0, -100.0]
    assert trades[2].pnl is None                       # unpublished trades are not traded on the account
    assert acc["final_balance"] == 10_100 and acc["net_profit"] == 100 and acc["return_pct"] == 1.0
    assert acc["max_drawdown"] == 100 and trades[1].balance == 10_100


def test_account_risk_percent_compounds_on_closed_balance():
    # XAUUSD: 1 lot = 100 oz, $10 stop = $1,000 per lot. 1% of $10,000 = $100 -> 0.1 lot.
    trades = [_acct_trade("XAUUSD", "2026-11-02T08:00", "2026-11-02T12:00", 2000, 1990, 3.0),
              _acct_trade("XAUUSD", "2026-11-02T10:00", "2026-11-02T14:00", 2000, 1990, 1.0),  # opens before #1 closes
              _acct_trade("XAUUSD", "2026-11-03T08:00", "2026-11-03T12:00", 2000, 1990, 1.0)]
    acc = bt.simulate_account(trades, 10_000, None, 1.0)
    assert [t.lots for t in trades] == [0.1, 0.1, 0.1]  # 3rd: balance 10,400 -> 0.104 lots, rounded down
    assert acc["final_balance"] == 10_500
    assert acc["risk_per_trade_pct"] == 1.0 and acc["lot_size"] is None


def test_account_stops_when_fixed_lots_blow_the_account():
    trades = [_acct_trade("XAUUSD", f"2026-11-0{i}T08:00", f"2026-11-0{i}T12:00", 2000, 1990, -1.0) for i in range(2, 6)]
    acc = bt.simulate_account(trades, 1_500, 1.0, 1.0)   # $1,000 lost per trade
    assert acc["blown"] is True and acc["trades"] == 2 and acc["final_balance"] == -500


def test_backtest_report_has_account_with_chosen_capital_and_lots():
    sim = SimulatedProvider()

    async def loader(inst, tf, s, e):
        cs = await sim.history(inst, tf, s, e)
        return cs.df, "simulated", True

    start = datetime(2026, 11, 2, tzinfo=timezone.utc)
    cfg = bt.BTConfig(symbols=["BTCUSD"], start=start, end=start + timedelta(days=3), step_hours=2,
                      capital=25_000, lot_size=0.2)
    rep = asyncio.run(bt.run(None, None, cfg, history_loader=loader))
    assert rep["config"]["capital"] == 25_000 and rep["config"]["lot_size"] == 0.2
    assert rep["account"]["starting_capital"] == 25_000 and rep["account"]["sizing"] == "0.2 lots per trade"
    for t in rep["trades"]:
        assert (t["lots"] == 0.2) == (t["published"] and t["triggered"])


# ------------------------------------------------------------------ news
RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Bank rate increased to 4% - Monetary Policy Summary</title><link>https://x/1</link>
<guid>1</guid><pubDate>Thu, 05 Nov 2026 12:00:00 GMT</pubDate><description>&lt;p&gt;The MPC voted...&lt;/p&gt;</description></item>
<item><title>No date item</title><link>https://x/2</link></item>
</channel></rss>"""


def test_parse_feed_rss_and_skips_undated():
    items = parse_feed(RSS)
    assert len(items) == 1
    assert items[0]["date"] == datetime(2026, 11, 5, 12, tzinfo=timezone.utc)
    assert items[0]["summary"] == "The MPC voted..."


def test_parse_feed_rejects_entity_expansion():
    evil = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><rss><channel><item><title>&a;</title></item></channel></rss>'
    with pytest.raises(Exception):
        parse_feed(evil)


def test_rules_central_bank_hike_is_currency_bullish():
    a = assess_rules("Bank rate increased to 4% - November Monetary Policy Summary", "", BOE)
    assert a.currency_bias == {"GBP": "bullish"}
    assert a.instrument_bias["GBPUSD"] == "bullish"
    assert a.instrument_bias["EURGBP"] == "bearish"
    assert a.impact == "high" and a.confirmed


def test_rules_admin_release_has_no_bias():
    a = assess_rules("New rules ensure safeguards for insurers' use of funded reinsurance", "", BOE)
    assert a.currency_bias == {} and a.instruments == []


def test_rules_rumour_is_unconfirmed_and_commodity_link_not_toned():
    a = assess_rules("Oil slides as OPEC could consider output hike, sources say", "", MEDIA)
    assert a.confirmed is False
    assert "CAD" not in a.currency_bias  # oil links CAD for relevance only


def test_news_alignment_priced_in():
    idx = pd.date_range("2026-12-10", periods=48, freq="1h", tz="UTC")
    close = pd.Series(np.linspace(1.25, 1.27, 48), index=idx)  # +200 pips after the news
    item = SimpleNamespace(title="BoE hikes", source="Bank of England", url=None,
                           published_at=idx[0].to_pydatetime(),
                           analysis={"instrument_bias": {"GBPUSD": "bullish"}, "impact": "high", "confirmed": True})
    res = news_alignment([item], "GBPUSD", "BUY", idx[-1].to_pydatetime(), close, atr_h1=0.001)
    assert res["items"][0]["priced_in"] is True
    assert res["verdict"] == "neutral"   # priced-in news no longer counts
    fresh = news_alignment([item], "GBPUSD", "SELL", idx[-1].to_pydatetime(), None, None)
    assert fresh["verdict"] == "opposes"


def test_executed_trade_r_multiple():
    from datetime import datetime, timezone
    from app.api.main import _exec_r
    from app.db.models import ExecutedTrade
    t = ExecutedTrade(symbol="EURUSD", direction="SELL", opened_at=datetime.now(timezone.utc),
                      entry=1.1000, stop=1.1050, lots=0.1, exit_price=1.0900)
    assert _exec_r(t) == 2.0
    t.exit_price = None
    assert _exec_r(t) is None


def test_crypto_publish_threshold_is_80():
    from app.config import Settings
    from app.engine.scanner import Scanner
    from app.instruments import get
    sc = Scanner(Settings(), md=None, calendar=None, session_factory=None)
    assert sc.min_score(get("BTCUSD")) == 80
    assert sc.min_score(get("EURUSD")) == 75


def test_mt5_bridge_provider_maps_responses_and_errors():
    import asyncio
    import httpx
    import pytest
    from app.data.base import DataUnavailable
    from app.data.providers import MT5BridgeProvider
    from app.instruments import get

    def handler(req: httpx.Request):
        assert req.headers["X-Bridge-Token"] == "tok"
        if req.url.path == "/quote/EURUSD":
            return httpx.Response(200, json={"bid": 1.1, "ask": 1.10012, "time": "2026-12-11T10:00:00+00:00",
                                             "tradeable": True, "broker_symbol": "EURUSDm"})
        if req.url.path == "/candles/EURUSD":
            return httpx.Response(200, json={"candles": [
                {"time": f"2026-12-11T0{i}:00:00+00:00", "open": 1, "high": 1.2, "low": 0.9, "close": 1.1, "volume": 5}
                for i in range(3)]})
        return httpx.Response(404, json={"detail": "USDTRY is not offered by this MT5 account"})

    p = MT5BridgeProvider("http://bridge", "tok")
    p.client = httpx.AsyncClient(transport=httpx.MockTransport(handler), headers={"X-Bridge-Token": "tok"})

    async def go():
        q = await p.quote(get("EURUSD"))
        assert q.provider == "mt5" and round((q.ask - q.bid) / 0.0001, 1) == 1.2
        cs = await p.candles(get("EURUSD"), "H1", 2)
        assert len(cs.df) == 2 and str(cs.df.index.tz) == "UTC"
        with pytest.raises(DataUnavailable, match="not offered"):
            await p.quote(get("USDTRY"))
    asyncio.run(go())


def test_news_feed_fallback_url_and_disabled_feeds(monkeypatch):
    import httpx
    from app.data import news as newsmod

    old = "<rss><channel><item><title>Old</title><pubDate>Mon, 01 Jan 2024 00:00:00 GMT</pubDate></item></channel></rss>"

    def handler(req: httpx.Request):
        if req.url.path == "/primary.xml":
            return httpx.Response(404)
        return httpx.Response(200, text=old)

    real = httpx.AsyncClient
    monkeypatch.setattr(newsmod.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    feeds = [Feed("Central bank", "https://x/primary.xml", True, ("USD",), fallbacks=("https://x/backup.xml",)),
             Feed("Broken", "https://x/primary.xml", section="Forex")]
    svc = newsmod.NewsService(session_factory=None, feeds=feeds)
    asyncio.run(svc.refresh())
    assert "Central bank" not in svc.errors                   # fallback URL worked
    assert svc.errors["Broken Forex"] == "HTTP 404 from https://x/primary.xml"

    names = {f.label for f in newsmod.NewsService(None, disabled=["myfxbook", "Investing.com Crypto"]).feeds}
    assert "Investing.com Forex" in names and "Investing.com Crypto" not in names and "Myfxbook" not in names


def test_parse_feed_accepts_plain_datetime_pubdate():
    xml = "<rss><channel><item><title>EUR/USD rises</title><link>https://example.com/a</link>" \
          "<pubDate>2026-12-12 17:00:00</pubDate></item></channel></rss>"
    [it] = parse_feed(xml)
    assert it["date"] == datetime(2026, 12, 12, 17, tzinfo=timezone.utc)

def test_telegram_errors_reach_the_browser_with_cors(monkeypatch, tmp_path):
    import httpx
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("API_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:SECRET")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    from app.config import get_settings
    get_settings.cache_clear() if hasattr(get_settings, "cache_clear") else None
    from app.api import main

    real = httpx.AsyncClient

    def fake_client(*a, **k):
        k["transport"] = httpx.MockTransport(lambda req: httpx.Response(
            400, json={"ok": False, "description": "Bad Request: chat not found"}))
        return real(*a, **k)
    monkeypatch.setattr("app.notify.telegram.httpx.AsyncClient", fake_client)
    with TestClient(main.app) as c:
        r = c.post("/api/notify/test", headers={"X-API-Token": "tok", "Origin": "http://localhost:3000"})
        assert r.status_code == 502
        assert "chat not found" in r.json()["detail"] and "SECRET" not in r.text
        assert r.headers.get("access-control-allow-origin") == "http://localhost:3000"

        @main.app.get("/__boom")
        def boom():
            raise ValueError("kaboom")
        r = c.get("/__boom", headers={"Origin": "http://localhost:3000"})
        assert r.status_code == 500 and "kaboom" in r.json()["detail"]
        assert r.headers.get("access-control-allow-origin") == "http://localhost:3000"


def test_backtest_offloaded_to_process_keeps_event_loop_free():
    """The simulation runs in a separate process: the event loop keeps ticking meanwhile,
    and the result matches the in-process run."""
    import time
    sim = SimulatedProvider()

    async def loader(inst, tf, s, e):
        cs = await sim.history(inst, tf, s, e)
        return cs.df, "simulated", True

    start = datetime(2026, 11, 2, tzinfo=timezone.utc)
    cfg = bt.BTConfig(symbols=["BTCUSD"], start=start, end=start + timedelta(days=5), step_hours=1)

    async def go():
        ticks, gaps = 0, []
        task = asyncio.create_task(bt.run(None, None, cfg, history_loader=loader, offload=True))
        last = time.perf_counter()
        while not task.done():
            await asyncio.sleep(0.01)
            now = time.perf_counter()
            gaps.append(now - last)
            last, ticks = now, ticks + 1
        return await task, ticks, max(gaps)

    try:
        rep, ticks, worst = asyncio.run(go())
    finally:
        bt.shutdown_pool()
    inline = asyncio.run(bt.run(None, None, cfg, history_loader=loader))
    assert ticks > 5 and worst < 0.5
    assert [t["time"] for t in rep["trades"]] == [t["time"] for t in inline["trades"]]


def test_backtest_left_running_by_a_restart_is_marked_interrupted(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("API_TOKEN", "tok")
    from app.config import get_settings
    get_settings.cache_clear() if hasattr(get_settings, "cache_clear") else None
    from app.api import main
    from app.db.models import BacktestRun
    with TestClient(main.app):
        with main.rt.sf() as db:
            db.add(BacktestRun(config={"symbols": ["BTCUSD"]}, status="running"))
            db.commit()
    with TestClient(main.app) as c:            # backend restarted
        [run] = c.get("/api/backtests").json()
        assert run["status"] == "failed" and run["error"].startswith("Interrupted")


def test_backtest_reports_progress_from_the_worker_process(tmp_path):
    from app.db.models import CacheEntry, make_session_factory
    url = f"sqlite:///{tmp_path}/p.db"
    sf = make_session_factory(url)
    sim = SimulatedProvider()

    async def loader(inst, tf, s, e):
        cs = await sim.history(inst, tf, s, e)
        return cs.df, "simulated", True

    start = datetime(2026, 11, 2, tzinfo=timezone.utc)
    cfg = bt.BTConfig(symbols=["EURUSD", "BTCUSD"], start=start, end=start + timedelta(days=5), step_hours=1)

    async def go():
        seen = []
        task = asyncio.create_task(bt.run(None, None, cfg, history_loader=loader, offload=True,
                                          progress=bt.Progress(url, 7)))
        while not task.done():
            await asyncio.sleep(0.05)
            with sf() as db:
                row = db.get(CacheEntry, "backtest.progress.7")
                if row and (not seen or seen[-1] != (row.value["pct"], row.value["stage"])):
                    seen.append((row.value["pct"], row.value["stage"]))
        await task
        return seen

    try:
        seen = asyncio.run(go())
    finally:
        bt.shutdown_pool()
    pcts = [p for p, _ in seen]
    assert pcts == sorted(pcts) and pcts[-1] == 98.0 and seen[-1][1] == "Building report"
    assert any(s.startswith("Simulating EURUSD") and 0 < p < 49 for p, s in seen)
    assert any(s.startswith("Simulating BTCUSD") and p >= 49 for p, s in seen)
    assert len({p for p, s in seen if s.startswith("Simulating")}) >= 4    # the worker updates as it goes


def test_backtest_trades_are_visible_while_it_runs(tmp_path):
    from app.api.main import live_stats
    from app.db.models import CacheEntry, make_session_factory
    url = f"sqlite:///{tmp_path}/lt.db"
    sf = make_session_factory(url)
    sim = SimulatedProvider()

    async def loader(inst, tf, s, e):
        cs = await sim.history(inst, tf, s, e)
        return cs.df, "simulated", True

    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    cfg = bt.BTConfig(symbols=["EURUSD", "GBPUSD"], start=start, end=start + timedelta(days=30), step_hours=2,
                      record_min_score=0)

    async def go():
        counts = []
        task = asyncio.create_task(bt.run(None, None, cfg, history_loader=loader, offload=True,
                                          progress=bt.Progress(url, 9)))
        while not task.done():
            await asyncio.sleep(0.05)
            with sf() as db:
                row = db.get(CacheEntry, "backtest.trades.9")
                n = len(row.value["trades"]) if row else 0
                if not counts or counts[-1] != n:
                    counts.append(n)
        return await task, counts

    try:
        rep, counts = asyncio.run(go())
    finally:
        bt.shutdown_pool()
    with sf() as db:
        live = db.get(CacheEntry, "backtest.trades.9").value["trades"]
    assert len(counts) > 2, "trades should appear one by one while the run is going"
    assert sorted((t["symbol"], t["time"]) for t in live) == sorted((t["symbol"], t["time"]) for t in rep["trades"])
    st = live_stats(live)
    assert st["candidates"] == len(live) and st["triggered"] == st["wins"] + st["losses"] + \
        sum(1 for t in live if t["triggered"] and not t["net_r"])


def test_live_endpoint(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/le.db")
    monkeypatch.setenv("API_TOKEN", "tok")
    from app.api import main
    from app.db.models import BacktestRun, CacheEntry
    with TestClient(main.app) as c:
        with main.rt.sf() as db:
            run = BacktestRun(config={"symbols": ["EURUSD"]}, status="running")
            db.add(run)
            db.commit()
            db.add(CacheEntry(key=f"backtest.trades.{run.id}", value={"trades": [
                {"symbol": "EURUSD", "time": "2026-10-02T10:00:00+00:00", "triggered": True, "net_r": 2.1, "published": True},
                {"symbol": "EURUSD", "time": "2026-10-01T10:00:00+00:00", "triggered": True, "net_r": -1.05, "published": False},
                {"symbol": "EURUSD", "time": "2026-10-03T10:00:00+00:00", "triggered": False, "net_r": 0.0, "published": True},
            ]}))
            db.commit()
            rid = run.id
        r = c.get(f"/api/backtests/{rid}/live").json()
        assert r["status"] == "running" and [t["time"][:10] for t in r["trades"]] == ["2026-10-01", "2026-10-02", "2026-10-03"]
        assert r["stats"] == {"candidates": 3, "published": 2, "triggered": 2, "wins": 1, "losses": 1, "win_rate": 50.0,
                              "net_r": 1.05, "avg_r": 0.53, "profit_factor": 2.0, "max_drawdown_r": -1.05}
        assert c.get("/api/backtests/999/live").status_code == 404


def test_each_backtest_trade_gets_a_chart_snapshot(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    url = f"sqlite:///{tmp_path}/ch.db"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("API_TOKEN", "tok")
    sim = SimulatedProvider()

    async def loader(inst, tf, s, e):
        cs = await sim.history(inst, tf, s, e)
        return cs.df, "simulated", True

    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    cfg = bt.BTConfig(symbols=["EURUSD"], start=start, end=start + timedelta(days=30), step_hours=2, record_min_score=0)
    from app.api import main
    with TestClient(main.app) as c:
        # The app's own database (settings may be cached from an earlier test).
        rep = asyncio.run(bt.run(None, None, cfg, history_loader=loader,
                                 progress=bt.Progress(main.rt.settings.database_url, 5)))
        assert rep["trades"]
        for t in rep["trades"][:5]:
            r = c.get("/api/backtests/5/chart", params={"symbol": t["symbol"], "time": t["time"]})
            assert r.status_code == 200, (t, r.text)
            ch = c.get("/api/backtests/5/chart", params={"symbol": t["symbol"], "time": t["time"]}).json()
            times = [k[0] for k in ch["candles"]]
            assert times == sorted(times) and len(times) > 80
            sig = datetime.fromisoformat(t["time"])
            assert sum(1 for x in times if datetime.fromisoformat(x) < sig) <= bt.CHART_BEFORE
            assert ch["signal_time"] == t["time"] and ch["closed"] == t["closed"] and ch["filled"] == t["filled"]
            # No hindsight: every level and BOS/CHOCH drawn was known before the signal.
            assert all(datetime.fromisoformat(e["time"]) < sig for e in ch["events"])
            assert all(e["kind"] in ("BOS", "CHOCH") for e in ch["events"]) and ch["levels"]
            if t["closed"] and not ch["note"]:
                assert datetime.fromisoformat(times[-1]) >= datetime.fromisoformat(t["closed"])
        assert c.get("/api/backtests/5/chart", params={"symbol": "EURUSD", "time": "nope"}).status_code == 404


def _wait(cond, timeout=30.0):
    import time
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def _fresh_app(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/cancel.db")
    monkeypatch.setenv("API_TOKEN", "tok")
    from app.config import get_settings
    get_settings.cache_clear()
    from app.api import main
    return main


def test_cancel_stops_the_worker_and_the_run_can_be_deleted(monkeypatch, tmp_path):
    """Cancelling frees the single worker process at once, keeps the trades found so far, and leaves
    nothing behind after a delete (SQLite then reuses the id for the next run)."""
    import time
    from fastapi.testclient import TestClient
    main = _fresh_app(monkeypatch, tmp_path)
    from app.data import history
    from app.db.models import CacheEntry
    sim = SimulatedProvider()

    async def load(md, sf, inst, tf, s, e):
        return (await sim.history(inst, tf, s.astimezone(timezone.utc), e.astimezone(timezone.utc))).df, "simulated", True

    monkeypatch.setattr(history, "load", load)
    h = {"X-API-Token": "tok"}
    # Hours of simulation: it can only end by being cancelled.
    body = {"symbols": ["EURUSD"], "start": "2026-01-01T00:00:00Z", "end": "2026-12-01T00:00:00Z"}
    with TestClient(main.app) as c:
        body["builtins"] = [c.get("/api/strategies").json()["builtin"][0]["key"]]
        rid = c.post("/api/backtests", json=body, headers=h).json()["id"]
        url = f"/api/backtests/{rid}"

        def simulating():
            p = c.get(url).json()["progress"]
            return p and p["stage"].startswith("Simulating") and p["pct"] > 11
        assert _wait(simulating)
        assert c.post(f"{url}/cancel").status_code == 401
        assert c.delete(url).status_code == 401
        assert c.delete(url, headers=h).status_code == 409          # running: cancel it first
        assert c.post(f"{url}/cancel", headers=h).json()["status"] == "cancelled"
        run = c.get(url).json()
        assert run["status"] == "cancelled" and run["finished_at"] and run["progress"] is None
        assert c.get(f"{url}/live").json()["status"] == "cancelled"
        assert c.post(f"{url}/cancel", headers=h).status_code == 409
        # The worker is free again within a few seconds.
        t0 = time.monotonic()
        bt._executor().submit(int, 1).result(timeout=20)
        assert time.monotonic() - t0 < 10
        assert c.get(url).json()["status"] == "cancelled"           # not overwritten as failed or ok

        with main.rt.sf() as db:
            db.merge(CacheEntry(key=f"backtest.trades.{rid}", value={"trades": []}))
            db.merge(CacheEntry(key=f"backtest.chart.{rid}.EURUSD.t", value={}))
            db.merge(CacheEntry(key=f"backtest.chart.{rid}0.EURUSD.t", value={}))      # another run's chart
            db.commit()
        assert c.delete(url, headers=h).json() == {"deleted": rid}
        assert c.get(url).status_code == 404 and c.delete(url, headers=h).status_code == 404
        assert c.post(f"{url}/cancel", headers=h).status_code == 404
        with main.rt.sf() as db:
            left = [k for k in db.scalars(select(CacheEntry.key)) if k.startswith("backtest.")]
        assert left == [f"backtest.chart.{rid}0.EURUSD.t"]


def test_a_simulation_does_not_continue_under_a_reused_run_id(tmp_path):
    from app.db.models import BacktestRun, CacheEntry, make_session_factory
    url = f"sqlite:///{tmp_path}/reuse.db"
    sf = make_session_factory(url)
    with sf() as db:
        old = BacktestRun(config={})
        db.add(old)
        db.commit()
        rid, started = old.id, old.created_at
        p = bt.Progress(url, rid, started=started)
        assert not p.cancelled() and not p.span(0, 1, "x").cancelled()
        db.delete(old)
        db.commit()
        assert p.cancelled()
        db.add(BacktestRun(id=rid, config={}, created_at=started + timedelta(seconds=1)))
        db.commit()
    assert p.cancelled() and p.span(0, 1, "x").cancelled()
    p(0.5, force=True)
    with sf() as db:
        assert db.get(CacheEntry, f"backtest.progress.{rid}") is None
