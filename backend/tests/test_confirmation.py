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
# Zone 1.0990-1.1000, complete at the close of the frame's candle 5. Quiet candles sit above it at 1.1010.
QUIET = (1.1010, 1.1012, 1.1008, 1.1010)
HAMMER = (1.1006, 1.1009, 1.0994, 1.1008)            # wick into the zone, closes near its high
RED, ENGULF = (1.1006, 1.1007, 1.0997, 1.0998), (1.0997, 1.1012, 1.0996, 1.1010)


def frame(last, tf_min=15, n=40):
    rows = [QUIET] * (n - len(last)) + list(last)
    idx = pd.date_range(NOW - timedelta(minutes=tf_min * n), periods=n, freq=f"{tf_min}min", tz="UTC")
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx).assign(volume=1.0)


def flip(rows):
    """The same candles upside down around 1.1000: a demand setup becomes a supply setup."""
    return [(2.2 - o, 2.2 - lo, 2.2 - h, 2.2 - c) for o, h, lo, c in rows]


def zone(sign=1, ready=5, **kw):
    bottom, top = (1.0990, 1.1000) if sign > 0 else (1.1000, 1.1010)
    return Zone("bullish_ob" if sign > 0 else "bearish_ob", top, bottom, 3, "2026-12-13T10:00:00+00:00",
                ready_idx=ready, **kw)


def pullback(price, last=(), zones=None, sign=1, params=None, h1=()):
    """zones: {timeframe: Zone}; last / h1: the newest M15 / H1 candles."""
    frames = {"M15": frame(last), "M30": frame((), 30), "H1": frame(h1, 60), "H4": frame((), 240)}
    if sign < 0:
        frames = {tf: pd.DataFrame(flip(df[["open", "high", "low", "close"]].to_numpy()), index=df.index,
                                   columns=["open", "high", "low", "close"]) for tf, df in frames.items()}
    zones = zones or {"H1": zone(sign)}
    c = ctx(price, {tf: Structure("bullish", 1.0, order_blocks=[zones[tf]] if tf in zones else []) for tf in frames})
    c.mtf.indicators = {tf: {"atr": 0.0015} for tf in frames}
    return setups._zone_pullback(c, "BUY" if sign > 0 else "SELL", frames, params)


def test_pullback_needs_a_closed_bullish_candle_at_the_zone():
    s = pullback(1.1008)                                             # near the zone, no pattern: only an alert
    assert s.status == "pending_confirmation" and s.order_type == "limit" and s.entry == 1.1000
    s = pullback(1.1008, [HAMMER])
    assert (s.direction, s.setup_type, s.status, s.order_type) == ("BUY", "Trend pullback to demand", "actionable", "market")
    assert "M15 bullish rejection candle" in s.technical[1] and 1.0990 < s.stop < 1.0994      # just beyond the candle
    assert pullback(1.1008, [HAMMER], params={"day_trading": False}).stop < 1.0990              # beyond the zone
    assert "engulfing" in pullback(1.1009, [RED, ENGULF]).technical[1]
    # The same shape away from the zone, or a candle that closes through it, confirms nothing.
    high = tuple(x + 0.0010 for x in HAMMER)
    assert pullback(1.1012, [high]).status == "pending_confirmation"
    assert pullback(1.0995, [(1.1004, 1.1005, 1.0970, 1.0989)]).status == "pending_confirmation"


def test_pullback_to_supply_is_the_mirror_image():
    s = pullback(1.0992, [HAMMER], sign=-1)
    assert (s.direction, s.setup_type, s.status) == ("SELL", "Trend pullback to supply", "actionable")
    assert "M15 bearish rejection candle" in s.technical[1] and 1.1006 < s.stop < 1.1010
    assert setups.candle_pattern(frame([HAMMER]), 39, -1, 0.0015) is None      # a bullish candle never confirms a sell


def test_pattern_waits_for_its_close_price_and_expires():
    s = pullback(1.1011, [HAMMER])                                   # price already above the pattern's close
    assert s.status == "actionable" and s.order_type == "limit" and s.entry == 1.1008
    assert pullback(1.1009, [HAMMER] + [QUIET] * 3).status == "actionable"
    assert pullback(1.1009, [HAMMER] + [QUIET] * 4).status == "pending_confirmation"      # older than an hour
    assert pullback(1.1009, [HAMMER] + [QUIET] * 4, params={"confirm_within_bars": 5}).status == "actionable"


def test_candles_from_before_the_zone_was_complete_do_not_confirm_it():
    assert pullback(1.1008, [HAMMER], {"H1": zone(ready=38)}).status == "actionable"
    assert pullback(1.1008, [HAMMER], {"H1": zone(ready=39)}).status == "pending_confirmation"
    assert pullback(1.1008, [HAMMER], {"M15": zone(ready=39)}).status == "pending_confirmation"


def test_higher_timeframe_zone_ranks_first_and_scores_more():
    every = {tf: zone() for tf in ("M15", "H1", "H4", "M30")}
    assert pullback(1.1008, [HAMMER], every).zone_tf == "H4"
    assert pullback(1.1008, [HAMMER], {k: every[k] for k in ("M15", "M30")}).zone_tf == "M30"
    assert pullback(1.1008, [HAMMER], every, params={"zone_tfs": ["M15", "H1"]}).zone_tf == "H1"
    # A confirmed lower-timeframe zone is traded even while a higher one still waits.
    s = pullback(1.1008, [HAMMER], {"H4": zone(ready=39), "M15": zone()})
    assert s.zone_tf == "M15" and s.status == "actionable"
    pts = []
    for tf in ("M15", "M30", "H1", "H4"):
        s = pullback(1.1008, [HAMMER], {tf: zone()})
        c = ctx(1.1008, {})
        s.rr = [2, 3, 4]
        pts.append(setups.score(c, s, False)["sr_liquidity"])
    assert pts == [11, 12, 13, 14]


def test_pattern_on_a_higher_timeframe_counts():
    s = pullback(1.1008, h1=[HAMMER])
    assert s.status == "actionable" and "H1 bullish rejection candle" in s.technical[1]


def test_star_pattern_and_minimum_size():
    star = [(1.1020, 1.1021, 1.0999, 1.1000), (1.1000, 1.1003, 1.0996, 1.1001), (1.1002, 1.1016, 1.1001, 1.1015)]
    assert setups.candle_pattern(frame(star), 39, 1, 0.0015) == ("morning star", 3)
    assert setups.candle_pattern(frame(flip(star)), 39, -1, 0.0015) == ("evening star", 3)
    assert setups.candle_pattern(frame([HAMMER]), 39, 1, 0.0040) is None       # too small for this market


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


# ------------------------------------------------------------ a strategy's own minimum score
def _scored(strategy, score, setup_type="Breakout and retest", status="actionable"):
    s = _setup(status, 1.1002, "market")
    s.strategy, s.score, s.setup_type = strategy, score, setup_type
    return s


def test_strategy_score_lowers_the_publishing_floor_for_that_strategy_only(tmp_path):
    sc, sf, st = _scanner(tmp_path)
    publish = lambda s: sc._select_and_persist(1, {}, {}, [(st, s)], {}, NOW, RiskConfig())   # noqa: E731
    assert publish(_scored("news_shock_retest", 60, "News")) == []            # nothing set: 75 as before
    sc._strategy_scores = {"news_shock_retest": 55, "apa": 90}
    assert publish(_scored("news_shock_retest", 54.9, "News")) == []
    assert publish(_scored("breakout_retest", 74)) == []
    out = publish(_scored("news_shock_retest", 55, "News"))
    assert len(out) == 1 and out[0]["classification"] == "Below the usual minimum"
    assert any("own minimum is 55" in w for w in out[0]["warnings"])
    assert len(publish(_scored("apa", 80, "APA"))) == 1                        # higher: still published, just not traded


def test_strategy_score_covers_crypto_but_not_exchange_futures(tmp_path):
    import dataclasses
    from app.instruments import Category, get
    sc, _, _ = _scanner(tmp_path)
    sc._strategy_scores = {"apa": 55}
    btc = get("BTCUSD")
    assert sc.publish_min(btc, _scored("apa", 60)) == 55 and sc.publish_min(btc, _scored("sweep_mss", 60)) == 80
    fut = dataclasses.replace(btc, category=Category("binance_futures"))
    assert sc.publish_min(fut, _scored("apa", 60)) == 80


def test_a_higher_score_that_cannot_publish_does_not_hide_one_that_can(tmp_path):
    sc, _, _ = _scanner(tmp_path)
    top, shock = _scored("breakout_retest", 70), _scored("news_shock_retest", 60)
    assert sc._pick(INST, [top, shock]) is top and sc._pick(INST, []) is None
    sc._strategy_scores = {"news_shock_retest": 55}
    assert sc._pick(INST, [top, shock]) is shock
    top.score = 76
    assert sc._pick(INST, [top, shock]) is top


def test_a_55_signal_is_published_by_a_scan_and_auto_traded(tmp_path):
    import asyncio
    from test_execution import FakeMD, trader
    from app.execution import Executor, load_settings
    sc, sf, st = _scanner(tmp_path)
    assert load_settings(sf).strategy_min_scores == {}
    tr = trader()
    e = Executor(sf, tr, FakeMD())
    e.update_settings({"enabled": True, "min_score": 70, "strategy_min_scores": {"news_shock_retest": 55}})
    sc._strategy_scores = load_settings(sf).strategy_min_scores
    now = datetime.now(timezone.utc)
    s = _scored("news_shock_retest", 55, "News Shock Retest v5.2")
    s.expiry = now + timedelta(hours=4)
    out = sc._select_and_persist(1, {}, {}, [(st, s)], {}, now, RiskConfig())
    assert asyncio.run(e.on_published(out, now))[0]["status"] == "open"


def test_backtests_load_m30_only_when_trend_pullback_runs():
    from app.engine import backtest as bt
    from app.engine import strategies as strat
    copy = strat.CustomStrategy.model_validate(strat.duplicate_builtin("zone_pullback", "My pullback"))
    assert bt._needs_m30(strat.StrategySet(["zone_pullback"], [])) and bt._needs_m30(strat.StrategySet([], [copy]))
    assert not bt._needs_m30(strat.StrategySet(["sweep_mss"], []))


# ------------------------------------------------------------ "only publish confirmed setups" trade rule
def _two_setups(monkeypatch, rules, event_risk=None):
    """An unconfirmed setup, and a confirmed one that scores less because its reward is smaller."""
    c = ctx(1.1, {})
    c.rules, c.event_risk = rules, event_risk
    mk = lambda name, status, tps: setups.Setup("EURUSD", "BUY", name, "limit", status, 1.1, (1.1, 1.1), 1.098,  # noqa: E731
                                                tps, ["x"] * 3, "M15", 1.1)
    wait = mk("waiting", "pending_confirmation", [1.104, 1.108, 1.112])
    ready = mk("ready", "actionable", [1.104, 1.1041, 1.1042])
    ready.from_sweep, wait.from_sweep = False, True
    monkeypatch.setattr(setups, "_candidates", lambda *a: [wait, ready])
    return {s.setup_type: s for s in setups.generate(c, {})}


def test_confirmed_only_rule_rejects_waiting_setups(monkeypatch):
    from app.engine.trade_rules import TradeRules
    assert TradeRules().confirmed_only is False
    off = _two_setups(monkeypatch, TradeRules(block_tp=False, eod_close=False))
    assert off["waiting"].rejected_reason is None and off["ready"].rejected_reason is None
    on = _two_setups(monkeypatch, TradeRules(block_tp=False, eod_close=False, confirmed_only=True))
    assert "confirmed setups only" in on["waiting"].rejected_reason and on["ready"].rejected_reason is None
    assert list(on) == ["ready", "waiting"]                 # the scanner takes the first: never hidden by a waiting one
    news = _two_setups(monkeypatch, TradeRules(block_tp=False, eod_close=False, confirmed_only=True),
                       [{"currency": "USD", "title": "CPI", "time_wat": "14:30"}])
    assert all(s.rejected_reason for s in news.values())    # high-impact news puts a confirmed setup back to waiting
