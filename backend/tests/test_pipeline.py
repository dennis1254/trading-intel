"""Pipeline tests using the clearly labelled SimulatedProvider (dev-only)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from app.config import Settings
from app.data.calendar import Calendar
from app.data.service import MarketData
from app.db.models import Notification, ScanRun, Signal, make_session_factory
from app.engine.scanner import NO_SETUP_MESSAGE, Scanner
from app.notify.telegram import Notifier, format_signal


def sim_settings(tmp_path):
    return Settings(database_url=f"sqlite:///{tmp_path}/t.db", allow_simulated_data=True,
                    fx_providers=["simulated"], crypto_providers=["simulated"], calendar_provider=None,
                    oanda_api_key=None, twelvedata_api_key=None, telegram_bot_token=None, anthropic_api_key=None)


def test_scan_is_idempotent_and_labels_simulation(tmp_path):
    s = sim_settings(tmp_path)
    sf = make_session_factory(s.database_url)
    md = MarketData(s)
    notifier = Notifier(None, None, "http://x")
    sc = Scanner(s, md, Calendar(), sf, notifier)
    # Simulated candles are anchored to the real clock, so evaluate "now" relative to it.
    sc_now = datetime.now(timezone.utc)
    async def go_real():
        first = await sc.run(sc_now, symbols=["EURUSD", "GBPUSD", "USDJPY", "EURJPY", "BTCUSD"])
        second = await sc.run(sc_now, symbols=["EURUSD"])
        await md.aclose()
        return first, second

    first, second = asyncio.run(go_real())
    assert second.get("skipped") is True               # same hour slot: no duplicate run
    assert first["simulated"] is True
    with sf() as db:
        runs = db.query(ScanRun).all()
        assert len(runs) == 1 and runs[0].simulated
        for sig in db.query(Signal).all():
            assert sig.simulated
        assert db.query(Notification).count() == 0    # simulated signals are never notified
    if not first["published"]:
        assert first["message"] == NO_SETUP_MESSAGE


def test_notification_dedupe(tmp_path):
    s = sim_settings(tmp_path)
    sf = make_session_factory(s.database_url)
    now = datetime.now(timezone.utc)
    with sf() as db:
        sig = Signal(dedupe_key="k", symbol="XAUUSD", category="metal", direction="BUY", setup_type="t",
                     order_type="limit", entry=2650.0, entry_zone_low=2648.0, entry_zone_high=2650.0,
                     stop=2642.0, tp1=2666.0, tp2=2674.0, tp3=2682.0, rr=[2.0, 3.0, 4.0], score=88,
                     score_breakdown={}, classification="High quality", entry_timeframe="M15",
                     session="London/New York", expires_at=now + timedelta(hours=4), payload={"technical": ["x"]})
        db.add(sig)
        db.commit()
        sid = sig.id
    n = Notifier(None, None, "http://x")

    async def go():
        n.queue(sid, "published")
        r1 = await n.flush(sf)
        n.queue(sid, "published")
        r2 = await n.flush(sf)
        return r1, r2

    r1, r2 = asyncio.run(go())
    assert len(r1) == 1 and r2 == []
    with sf() as db:
        assert db.query(Notification).count() == 1
        text = format_signal(db.get(Signal, sid), "published", "http://x")
    assert "NEW TRADING OPPORTUNITY" in text and "2650.00" in text and "1:2 / 1:3 / 1:4" in text


def test_closed_market_is_shown_but_never_traded(tmp_path, monkeypatch):
    """Weekend: FX shows its last close and feeds currency strength, but produces no setups."""
    from app.db.models import InstrumentSnapshot
    from app.engine import scanner as scanner_mod
    from app.instruments import INSTRUMENTS
    monkeypatch.setattr(scanner_mod.sessions, "market_open", lambda inst, now: inst.trades_24_7)
    s = sim_settings(tmp_path)
    sf = make_session_factory(s.database_url)
    md = MarketData(s)
    sc = Scanner(s, md, Calendar(), sf, Notifier(None, None, "http://x"))
    syms = ["EURUSD", "GBPUSD", "USDJPY", "EURJPY", "GBPJPY", "BTCUSD"]

    async def go():
        r = await sc.run(datetime.now(timezone.utc), symbols=syms)
        await md.aclose()
        return r
    res = asyncio.run(go())
    with sf() as db:
        run = db.query(ScanRun).one()
        snaps = {x.symbol: x for x in db.query(InstrumentSnapshot).all()}
        sigs = db.query(Signal).all()
    assert snaps["EURUSD"].data_status == "market_closed" and snaps["EURUSD"].price
    assert "market closed" in snaps["EURUSD"].tags
    assert run.strength.get("table") and "closed" in run.strength.get("note", "")
    assert all(INSTRUMENTS[x.symbol].trades_24_7 for x in sigs)
    assert all(INSTRUMENTS[r["symbol"]].trades_24_7 for r in run.top_opportunities)
    assert "EURUSD" not in res["failed"]


def test_off_session_setups_limited_to_crypto(tmp_path, monkeypatch):
    from app.engine import scanner as scanner_mod
    from app.instruments import INSTRUMENTS
    monkeypatch.setattr(scanner_mod.sessions, "market_open", lambda inst, now: True)
    s = sim_settings(tmp_path)
    sf = make_session_factory(s.database_url)
    md = MarketData(s)
    sc = Scanner(s, md, Calendar(), sf, Notifier(None, None, "http://x"))

    async def go():
        r = await sc.run(datetime.now(timezone.utc), symbols=["EURUSD", "GBPUSD", "BTCUSD", "ETHUSD"],
                         setup_symbols={"BTCUSD", "ETHUSD"})
        await md.aclose()
        return r
    asyncio.run(go())
    with sf() as db:
        run = db.query(ScanRun).one()
        sigs = db.query(Signal).all()
    assert all(INSTRUMENTS[x.symbol].trades_24_7 for x in sigs)
    assert {r["symbol"] for r in run.top_opportunities} <= {"BTCUSD", "ETHUSD"}
