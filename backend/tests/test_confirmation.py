"""Setups that need an entry confirmation are never auto-traded before it prints.

Covers the confirmation step of Trend pullback and Breakout and retest, and the scanner replacing an
unconfirmed signal with the confirmed one (the executor side is in test_execution).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd

from app.analysis.mtf import MTFResult
from app.analysis.structure import Event, Structure, Swing, Zone
from app.config import Settings
from app.db.models import Signal, make_session_factory
from app.engine import setups
from app.engine.risk import RiskConfig
from app.engine.scanner import InstState, Scanner
from app.instruments import INSTRUMENTS

NOW = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
INST = INSTRUMENTS["EURUSD"]


def m15(lows, highs=None):
    idx = pd.date_range(NOW - timedelta(minutes=15 * len(lows)), periods=len(lows), freq="15min", tz="UTC")
    highs = highs or [x + 0.002 for x in lows]
    return pd.DataFrame({"open": lows, "high": highs, "low": lows, "close": lows, "volume": 1.0}, index=idx)


def ctx(price, structures, atr=0.005):
    mtf = MTFResult(structures=structures, indicators={"H1": {"atr": atr}, "M15": {"atr": atr / 4}},
                    bias="bullish")
    return setups.Context(INST, mtf, [], price, 0.00001, NOW, "London", 1.0, None, None, RiskConfig())


def t(df, i):
    return df.index[i].isoformat()


# ------------------------------------------------------------ trend pullback
ZONE = Zone("bullish_ob", top=1.1000, bottom=1.0990, idx=50, time="2026-12-13T10:00:00+00:00")


def pullback(price, lows, chochs):
    df = m15(lows)
    st = Structure("bullish", 1.0, events=[Event("CHOCH", "bullish", i, t(df, i), 1.1005) for i in chochs])
    h1 = Structure("bullish", 1.0, order_blocks=[ZONE])
    return setups._zone_pullback(ctx(price, {"H1": h1, "M15": st}), "BUY", {"M15": df})


def test_pullback_waits_for_tap_then_choch():
    above = [1.1010] * 20
    tapped = [1.1010] * 14 + [1.0996] + [1.1003] * 5          # candle 14 reaches the zone
    # No CHOCH yet: only marks the zone, never traded.
    s = pullback(1.0997, tapped, [])
    assert s.status == "pending_confirmation"
    # A CHOCH that printed before price reached the zone is not a confirmation.
    assert pullback(1.0997, tapped, [10]).status == "pending_confirmation"
    # Price never reached the zone: a CHOCH alone is not enough.
    assert pullback(1.1008, above, [17]).status == "pending_confirmation"
    # Tap, then CHOCH, price still in the zone: confirmed, at market.
    s = pullback(1.0997, tapped, [17])
    assert s.status == "actionable" and s.order_type == "market" and s.entry == 1.0997


def test_confirmed_pullback_above_the_zone_waits_for_the_retrace():
    tapped = [1.1010] * 14 + [1.0996] + [1.1008] * 5
    s = pullback(1.1008, tapped, [17])
    assert s.status == "actionable" and s.order_type == "limit" and s.entry == ZONE.top


# ------------------------------------------------------------ breakout and retest
def breakout(chochs_after_bos: list[int]):
    h1_df = m15([1.0950] * 30)        # timestamps only; 15-minute spacing is fine for the test
    bos_i = 26
    h1 = Structure("bullish", 1.0, swings=[Swing(20, t(h1_df, 20), 1.0960, "low")],
                   events=[Event("BOS", "bullish", bos_i, t(h1_df, bos_i), 1.1000)])
    m = m15([1.1002] * 20)
    m_st = Structure("bullish", 1.0, events=[Event("CHOCH", "bullish", i, t(m, i), 1.1004) for i in chochs_after_bos])
    # The M15 frame ends at NOW like the H1 one: candle i of M15 is NOW - (20 - i) * 15 min,
    # the BOS is NOW - 4 * 15 min, so M15 candles 17-19 are after it and 10 is before it.
    return setups._breakout_retest(ctx(1.1002, {"H1": h1, "M15": m_st}), "BUY", {"H1": h1_df, "M15": m})


def test_breakout_retest_is_unconfirmed_without_an_m15_choch():
    s = breakout([])
    assert s.status == "pending_confirmation" and s.order_type == "limit"
    assert breakout([13]).status == "pending_confirmation"      # CHOCH before the breakout


def test_breakout_retest_confirmed_by_choch_at_the_retest_enters_at_market():
    s = breakout([18])
    assert s.status == "actionable" and s.order_type == "market" and s.entry == 1.1002


# ------------------------------------------------------------ scanner
def _setup(status, entry, order="limit"):
    return setups.Setup("EURUSD", "BUY", "Breakout and retest", order, status, entry, (entry, entry), 1.0960,
                        [1.1100, 1.1150, 1.1200], ["x"] * 3, "H1", 1.1002, score=85.0, classification="High",
                        rr=[2.5, 3.6, 4.8], expiry=NOW + timedelta(hours=4))


def _scanner(tmp_path):
    s = Settings(database_url=f"sqlite:///{tmp_path}/c.db", calendar_provider=None, telegram_bot_token=None,
                 anthropic_api_key=None)
    sf = make_session_factory(s.database_url)
    sc = Scanner(s, SimpleNamespace(), SimpleNamespace(), sf)
    st = InstState(INST, quote=SimpleNamespace(mid=1.1002), status="ok", row={})
    return sc, sf, st


def test_confirmed_setup_replaces_the_unconfirmed_signal(tmp_path):
    sc, sf, st = _scanner(tmp_path)
    first = sc._select_and_persist(1, {}, {}, [(st, _setup("pending_confirmation", 1.1000))], {}, NOW, RiskConfig())
    assert len(first) == 1 and first[0]["status"] == "pending_confirmation"
    # The same unconfirmed idea next hour is not published again.
    again = sc._select_and_persist(1, {}, {}, [(st, _setup("pending_confirmation", 1.1000))], {}, NOW, RiskConfig())
    assert again == []
    # Confirmation prints: the confirmed setup is published (same dedupe key) and replaces the first.
    later = NOW + timedelta(hours=1)
    conf = sc._select_and_persist(1, {}, {}, [(st, _setup("actionable", 1.1002, "market"))], {}, later, RiskConfig())
    assert len(conf) == 1 and conf[0]["status"] == "actionable" and conf[0]["min_rr_required"] == 2.0
    with sf() as db:
        old = db.get(Signal, first[0]["signal_id"])
        new = db.get(Signal, conf[0]["signal_id"])
        assert old.status == "expired" and "Replaced by the confirmed setup" in old.outcome_reason
        assert new.status == "triggered"
    # An unconfirmed copy of an idea that is already confirmed is not published.
    assert sc._select_and_persist(1, {}, {}, [(st, _setup("pending_confirmation", 1.1000))], {}, later, RiskConfig()) == []
