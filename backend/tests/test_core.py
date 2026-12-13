"""Unit tests for the deterministic engines. Synthetic candles here are test fixtures,
never used by the running application."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from app.analysis import indicators
from app.analysis.structure import analyse, find_swings
from app.data.base import resample
from app.data.service import check_fresh
from app.data.base import CandleSet
from app.engine import risk, sessions, strength
from app.engine.monitor import step
from app.db.models import Signal
from app.instruments import INSTRUMENTS, get


def frame(closes, start="2026-12-07 00:00", freq="1h", spread=0.0005):
    closes = np.asarray(closes, dtype=float)
    idx = pd.date_range(start, periods=len(closes), freq=freq, tz="UTC")
    opens = np.concatenate([[closes[0]], closes[:-1]])
    return pd.DataFrame({"open": opens, "high": np.maximum(opens, closes) + spread,
                         "low": np.minimum(opens, closes) - spread, "close": closes,
                         "volume": np.full(len(closes), 100.0)}, index=idx)


# ------------------------------------------------------------------ indicators
def test_ema_matches_pandas_definition():
    s = pd.Series(np.arange(1, 101, dtype=float))
    e = indicators.ema(s, 20)
    assert e.iloc[:19].isna().all()
    assert abs(e.iloc[-1] - s.ewm(span=20, adjust=False).mean().iloc[-1]) < 1e-9


def test_rsi_bounds_and_extremes():
    up = pd.Series(np.linspace(1, 2, 60))
    assert indicators.rsi(up).iloc[-1] == pytest.approx(100.0)
    down = pd.Series(np.linspace(2, 1, 60))
    assert indicators.rsi(down).iloc[-1] < 1


def test_atr_constant_range():
    df = frame(np.full(50, 1.1), spread=0.001)
    assert indicators.atr(df).iloc[-1] == pytest.approx(0.002, rel=1e-6)


# ------------------------------------------------------------------ structure
def zigzag(up=True, legs=8, leg_len=6, step=0.002, pull=0.6):
    px, out = 1.10, []
    for i in range(legs):
        direction = 1 if (i % 2 == 0) == up else -1
        size = step if direction == (1 if up else -1) else step * pull
        for _ in range(leg_len):
            px += direction * size / leg_len
            out.append(px)
    return out


def test_uptrend_detected_with_hh_hl():
    st = analyse(frame(zigzag(True), spread=0.00005))
    labels = {s.label for s in st.swings if s.label}
    assert st.trend == "bullish"
    assert {"HH", "HL"} <= labels
    assert any(e.kind == "BOS" and e.direction == "bullish" for e in st.events)


def test_downtrend_detected():
    st = analyse(frame(zigzag(False), spread=0.00005))
    assert st.trend == "bearish"


def test_swings_need_confirmation_bars():
    df = frame(zigzag(True), spread=0.00005)
    sw = find_swings(df, k=3)
    assert all(s.idx <= len(df) - 4 for s in sw)  # nothing in the last k bars


def test_fvg_detection():
    closes = [1.10] * 20 + [1.101, 1.110, 1.112] + [1.112] * 10
    df = frame(closes, spread=0.0001)
    st = analyse(df)
    assert any(z.kind == "bullish_fvg" for z in st.fvgs)


# ------------------------------------------------------------------ resample
def test_resample_drops_partial_bucket():
    df = frame(np.linspace(1, 2, 10), start="2026-12-07 00:00")  # 00:00..09:00
    h4 = resample(df, "H4", "H1")
    assert len(h4) == 2  # 00-04, 04-08 complete; 08-12 partial dropped
    assert h4["high"].iloc[0] == df["high"].iloc[:4].max()


# ------------------------------------------------------------------ freshness
def test_stale_data_rejected():
    df = frame(np.full(50, 1.1), start="2026-12-07 00:00")
    cs = CandleSet("EURUSD", "H1", df, "test")
    now = cs.last_close_time + timedelta(hours=5)
    assert check_fresh(cs, now, True) is not None
    assert check_fresh(cs, cs.last_close_time + timedelta(minutes=30), True) is None
    assert check_fresh(cs, now, False) is None  # closed market: no stale flag


# ------------------------------------------------------------------ sessions
def test_london_dst_shift_in_wat():
    winter = sessions.schedule_wat(datetime(2026, 1, 14, 12, tzinfo=timezone.utc))
    summer = sessions.schedule_wat(datetime(2026, 7, 14, 12, tzinfo=timezone.utc))
    lw = next(r for r in winter if r["session"] == "London")
    ls = next(r for r in summer if r["session"] == "London")
    assert lw["start_wat"] == "09:00" and ls["start_wat"] == "08:00"
    nyw = next(r for r in winter if r["session"] == "New York")
    assert nyw["start_wat"] == "14:00"


def test_weekend_fx_closed_crypto_open():
    sat = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
    assert not sessions.fx_market_open(sat)
    assert not sessions.market_open(get("EURUSD"), sat)
    assert sessions.market_open(get("BTCUSD"), sat)
    tue = datetime(2026, 12, 15, 15, tzinfo=timezone.utc)
    assert "London/New York overlap" in sessions.active_sessions(tue)


# ------------------------------------------------------------------ strength
def test_strength_recovers_known_ranking():
    # Construct prices where GBP > EUR > USD > JPY in a consistent way.
    true = {"GBP": 3.0, "EUR": 1.0, "USD": -1.0, "JPY": -3.0}
    rng = np.random.default_rng(0)
    pairs = [get(s) for s in ("EURUSD", "GBPUSD", "USDJPY", "EURGBP", "EURJPY", "GBPJPY")]
    h1 = {}
    for inst in pairs:
        drift = (true[inst.base] - true[inst.quote]) * 1e-4
        noise = rng.normal(0, 1e-4, 200)
        noise[-30:] = 0  # clean final window
        lr = noise + np.r_[np.zeros(170), np.full(30, drift)]
        h1[inst.symbol] = frame(np.exp(np.cumsum(lr)))
    res = strength.compute(h1, pairs, "24H")
    order = [c for c, _ in res.ranking()]
    assert order == ["GBP", "EUR", "USD", "JPY"]
    assert all(0 <= v <= 100 for v in res.scores.values())


# ------------------------------------------------------------------ risk
def test_position_size_eurusd():
    cfg = risk.RiskConfig(account_balance=5000, risk_per_trade_pct=1)
    plan = risk.position_plan(get("EURUSD"), 1.1000, 1.0980, [1.1040, 1.1060, 1.1080], cfg, {"EURUSD": 1.1})
    assert plan.lots == pytest.approx(0.25)
    assert plan.risk_amount == pytest.approx(50.0)
    assert plan.rr == [2.0, 3.0, 4.0]
    assert plan.stop_distance_pips == pytest.approx(20)


def test_position_size_jpy_quote_converts():
    cfg = risk.RiskConfig(account_balance=5000, risk_per_trade_pct=1)
    plan = risk.position_plan(get("USDJPY"), 150.00, 149.50, [151.0], cfg, {"USDJPY": 150.0})
    # 50 USD / (0.5 JPY * 100000 / 150) = 0.15 lots
    assert plan.lots == pytest.approx(0.15)
    assert plan.risk_amount <= 50.0


def test_position_size_rounds_down_never_exceeds_risk():
    cfg = risk.RiskConfig(account_balance=5000, risk_per_trade_pct=1)
    plan = risk.position_plan(get("XAUUSD"), 2650.0, 2642.3, [2670.0], cfg, {})
    assert plan.risk_amount <= 50.0


def test_correlation_flags_overlapping_usd_exposure():
    cfg = risk.RiskConfig(max_currency_exposure_multiple=1.5)
    active = [{"symbol": "EURUSD", "direction": "BUY"}]
    chk = risk.correlation_check({"symbol": "GBPUSD", "direction": "BUY"}, active, cfg)
    assert not chk["ok"] and "USD" in chk["breaches"]
    ok = risk.correlation_check({"symbol": "USDJPY", "direction": "BUY"}, active, cfg)
    assert ok["ok"]  # long USD offsets short USD


def test_daily_budget():
    cfg = risk.RiskConfig(account_balance=5000, max_daily_loss_pct=2, max_trades_per_day=2)
    assert risk.daily_budget(cfg, -100, 1)["can_trade"] is False
    assert risk.daily_budget(cfg, -50, 1)["can_trade"] is True
    assert risk.daily_budget(cfg, 0, 2)["can_trade"] is False


# ------------------------------------------------------------------ monitor
def make_signal(**kw):
    now = datetime(2026, 12, 7, tzinfo=timezone.utc)
    base = dict(symbol="EURUSD", direction="BUY", order_type="limit", entry=1.1000, stop=1.0980,
                tp1=1.1040, tp2=1.1060, tp3=1.1080, status="pending", created_at=now,
                expires_at=now + timedelta(hours=12), max_tp_hit=0, mfe=0.0, mae=0.0, payload={})
    base.update(kw)
    return Signal(**base)


def bars(rows, start="2026-12-07 01:00"):
    idx = pd.date_range(start, periods=len(rows), freq="5min", tz="UTC")
    return pd.DataFrame([{"open": o, "high": h, "low": l, "close": c, "volume": 1} for o, h, l, c in rows], index=idx)


def test_monitor_full_win_path():
    sig = make_signal()
    ev = step(sig, bars([(1.1010, 1.1012, 1.0999, 1.1005),   # entry fill
                         (1.1005, 1.1041, 1.1004, 1.1040),   # TP1
                         (1.1040, 1.1061, 1.1030, 1.1060),   # TP2
                         (1.1060, 1.1081, 1.1050, 1.1080)]), sig.created_at)
    kinds = [e[0] for e in ev]
    assert kinds == ["triggered", "tp1", "tp2", "tp3"]
    assert sig.status == "tp3"
    assert sig.outcome_r == pytest.approx(3.0)  # (2+3+4)/3


def test_monitor_breakeven_after_tp1():
    sig = make_signal()
    step(sig, bars([(1.1010, 1.1012, 1.0999, 1.1005),
                    (1.1005, 1.1041, 1.1004, 1.1040),
                    (1.1040, 1.1041, 1.0995, 1.1000)]), sig.created_at)
    assert sig.status == "stopped"
    assert sig.outcome_r == pytest.approx(2 / 3, rel=1e-3)  # 1/3 at 2R, rest at BE


def test_monitor_stop_first_when_ambiguous():
    sig = make_signal(status="triggered", triggered_at=datetime(2026, 12, 7, tzinfo=timezone.utc))
    step(sig, bars([(1.1000, 1.1045, 1.0975, 1.1000)]), sig.created_at)
    assert sig.status == "stopped" and sig.outcome_r == pytest.approx(-1.0)


def test_monitor_missed_entry_invalidated():
    sig = make_signal()
    step(sig, bars([(1.1030, 1.1045, 1.1020, 1.1040)]), sig.created_at)
    assert sig.status == "invalidated"


def test_monitor_expiry():
    sig = make_signal(expires_at=datetime(2026, 12, 7, 1, 5, tzinfo=timezone.utc))
    step(sig, bars([(1.1030, 1.1032, 1.1020, 1.1025), (1.1030, 1.1032, 1.1020, 1.1025)]), sig.created_at)
    assert sig.status == "expired"


# ------------------------------------------------------------------ registry
def test_registry_counts():
    from app.instruments import Category
    cats = {c: sum(1 for i in INSTRUMENTS.values() if i.category == c) for c in Category}
    assert cats[Category.MAJOR] == 7 and cats[Category.MINOR] == 21 and cats[Category.EXOTIC] == 16
    assert cats[Category.METAL] == 5 and cats[Category.INDEX] == 6 and cats[Category.CRYPTO] == 5


def test_fresh_check_ignores_the_weekend_close():
    from datetime import datetime, timezone
    import pandas as pd
    from app.data.base import CandleSet
    from app.data.service import check_fresh, weekend_closed_time
    # last H1 candle: Friday 11 Dec 2026 21:00-22:00 UTC (17:00 New York close)
    idx = pd.date_range("2026-12-11 12:00", "2026-12-11 21:00", freq="1h", tz="UTC")
    df = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0}, index=idx)
    cs = CandleSet("EURUSD", "H1", df, "test")
    sunday = datetime(2026, 12, 13, 22, 37, tzinfo=timezone.utc)          # 37 min after the Sunday open
    assert weekend_closed_time(cs.last_close_time, sunday).total_seconds() == 48 * 3600
    assert check_fresh(cs, sunday, True) is not None                       # 24/7 rules: stale
    assert check_fresh(cs, sunday, True, weekend_gap=True) is None         # FX: not stale
    late = datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc)              # 3 h after the open, still no candle
    assert check_fresh(cs, late, True, weekend_gap=True) is not None
