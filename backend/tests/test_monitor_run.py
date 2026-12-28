"""run_monitor: one bad signal must not stop the rest, and the database must stay writable while candles load."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from app.db.models import ScanRun, Signal, make_session_factory
from app.engine.monitor import run_monitor

NOW = datetime.now(timezone.utc)


def _signal(symbol: str) -> Signal:
    """An unfilled BUY limit that has passed its expiry."""
    return Signal(dedupe_key=symbol, symbol=symbol, category="x", direction="BUY", setup_type="t", order_type="limit",
                  entry=1.1, entry_zone_low=1.1, entry_zone_high=1.1, stop=1.09, tp1=1.12, tp2=1.13, tp3=1.14,
                  rr=[2.0, 3.0, 4.0], score=80, score_breakdown={}, classification="", entry_timeframe="M15", session="",
                  created_at=NOW - timedelta(hours=3), expires_at=NOW - timedelta(hours=1), payload={}, status="pending")


class MD:
    """Flat candles just above the entry. `during` runs while each request is waiting."""
    def __init__(self, during=None, broken=()):
        self.during, self.broken = during, broken

    async def candles(self, inst, tf, count):
        await asyncio.sleep(0)
        if self.during:
            self.during()
        if inst.symbol in self.broken:
            raise RuntimeError("unexpected")
        idx = pd.date_range(NOW - timedelta(hours=2), NOW, freq="5min")
        return SimpleNamespace(df=pd.DataFrame({"open": 1.11, "high": 1.111, "low": 1.109, "close": 1.11}, index=idx))


def _setup(tmp_path, *symbols):
    sf = make_session_factory(f"sqlite:///{tmp_path}/t.db")
    with sf() as db:
        for s in symbols:
            db.add(_signal(s))
            db.commit()
    return sf


def _statuses(sf) -> dict:
    with sf() as db:
        return {s.symbol: s.status for s in db.query(Signal).all()}


@pytest.mark.parametrize("bad, broken", [("DELISTEDUSDT", ()), ("GBPUSD", ("GBPUSD",))])
def test_one_failing_signal_does_not_stop_or_undo_the_others(tmp_path, bad, broken):
    sf = _setup(tmp_path, "EURUSD", bad, "USDCAD")
    events = asyncio.run(run_monitor(MD(broken=broken), sf))
    assert _statuses(sf) == {"EURUSD": "expired", bad: "pending", "USDCAD": "expired"}
    assert [e["symbol"] for e in events] == ["EURUSD", "USDCAD"]


def test_database_is_writable_while_candles_load(tmp_path):
    sf = _setup(tmp_path, "EURUSD", "GBPUSD", "USDCAD")
    n = []

    def scan_writes():      # what the hourly scan does at the same moment, in the same process
        n.append(1)
        with sf() as db:
            db.add(ScanRun(cycle_key=f"c{len(n)}", sessions=[]))
            db.commit()
    asyncio.run(run_monitor(MD(during=scan_writes), sf))
    assert len(n) == 3 and set(_statuses(sf).values()) == {"expired"}
