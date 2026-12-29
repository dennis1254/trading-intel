"""Backtests of the auto-trading settings as a whole (engine/auto_backtest.py)."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from app.data.base import DataUnavailable
from app.data.providers import SimulatedProvider
from app.engine import auto_backtest as ab
from app.engine import backtest as bt
from app.engine.setups import Setup
from app.engine.strategies import StrategySet
from app.engine.trade_rules import TradeRules
from app.execution import ExecSettings
from app.instruments import get

T = pd.Timestamp("2026-12-14 10:00", tz="UTC")       # Monday
H = pd.Timedelta(hours=1)
FLAT = {s: pd.Series(1.1, index=pd.date_range(T - 24 * H, periods=2000, freq="15min"))
        for s in ("EURUSD", "GBPUSD", "AUDUSD", "NZDUSD")}


def cand(sym="EURUSD", at=T, hours=1.0, r=-1.0, score=80, part=None, **kw):
    """A signal of 1R = 0.0100 at 1.1000 that fills at once and closes `hours` later with r."""
    closed = (at + hours * H - ab.BAR).isoformat() if hours is not None else None
    tr = bt.BTTrade(sym, at.isoformat(), "BUY", "x", "M15", "London", score, "High", {}, "trending", 1.1, 1.09,
                    [1.12] * 3, [2, 2, 2], triggered=True, filled=at.isoformat())
    leg = ab.Leg(r, closed, False, "tp3" if r > 0 else "stopped", "Stop-loss hit.", r > 0)
    c = ab.Candidate(tr, leg, part, **kw)
    ab.settle(c, 0.5 if part else 0)
    return c


def trade(cands, closes=FLAT, capital=10_000, **cfg):
    acc = ab.trade_account(cands, ExecSettings(**{"max_trades_per_day": 10, "max_open_trades": 10, "daily_loss_pct": 100,
                                                  **cfg}), capital, closes)
    return acc, [c.trade.skip for c in cands]


# ------------------------------------------------------------------ the account
def test_limits_apply_across_pairs_in_time_order():
    # GBPUSD comes first in time although EURUSD's signals were simulated first.
    cs = [cand("EURUSD", T + 2 * H), cand("EURUSD", T + 5 * H), cand("GBPUSD", T), cand("AUDUSD", T + 24 * H)]
    _, skips = trade(cs, max_trades_per_day=2)
    assert skips == [None, ab.DAY_TRADES, None, None]
    assert [c.trade.published for c in cs] == [True, False, True, True]


def test_open_trades_and_one_trade_per_pair():
    cs = [cand("EURUSD", T, hours=5), cand("EURUSD", T + H), cand("GBPUSD", T + H, hours=5), cand("AUDUSD", T + 2 * H),
          cand("AUDUSD", T + 5 * H)]
    assert trade(cs, max_open_trades=2)[1] == [None, ab.SAME_PAIR, None, ab.OPEN_TRADES, None]


def test_best_score_goes_first_within_one_scan():
    cs = [cand("EURUSD", score=76), cand("GBPUSD", score=90)]
    assert trade(cs, max_trades_per_day=1)[1] == [ab.DAY_TRADES, None]


def test_the_day_follows_the_platform_time_zone():
    late = pd.Timestamp("2026-12-14 22:00", tz="UTC")              # 23:00 WAT; an hour later is the next day there
    assert trade([cand(at=late), cand("GBPUSD", late + H)], max_trades_per_day=1)[1] == [None, None]


def test_daily_loss_limit_counts_closed_and_open_losses():
    lost = [cand("EURUSD", T), cand("GBPUSD", T + 2 * H), cand("GBPUSD", T + 24 * H)]
    assert trade(lost, risk_pct=2, daily_loss_pct=1.9)[1] == [None, ab.DAY_LOSS, None]
    down = {**FLAT, "EURUSD": FLAT["EURUSD"] - 0.0095}             # EURUSD is open at -0.95R
    held = [cand("EURUSD", T, hours=9), cand("GBPUSD", T + 2 * H)]
    assert trade(held, closes=down, risk_pct=2, daily_loss_pct=1.8)[1] == [None, ab.DAY_LOSS]
    held = [cand("EURUSD", T, hours=9), cand("GBPUSD", T + 2 * H)]
    assert trade(held, risk_pct=2, daily_loss_pct=1.8)[1] == [None, None]


def test_risk_is_a_share_of_the_balance_at_that_moment():
    cs = [cand(r=2.0), cand("GBPUSD", T + 2 * H), cand("AUDUSD", T + 2.25 * H, hours=1)]
    acc, _ = trade(cs, risk_pct=10)
    # $10,000 at 10% over a $1,000 stop per lot; the third trade opens before the second has closed.
    assert [c.trade.lots for c in cs] == [1.0, 1.2, 1.2]
    assert [c.trade.pnl for c in cs] == [2000, -1200, -1200]
    assert acc["final_balance"] == 9600 and acc["max_drawdown"] == 2400 and acc["trades"] == 3


def test_a_risk_below_the_minimum_lot_is_refused_and_does_not_use_up_the_day():
    cs = [cand(size_mult=0.01), cand("GBPUSD", T + H)]
    acc, skips = trade(cs, capital=5_000, max_trades_per_day=1)
    assert skips == [ab.TOO_SMALL, None] and acc["skipped_too_small"] == 1


def test_max_risk_amount_limits_the_planned_loss():
    def lots(slip=0.0, capital=200, **kw):
        c = cand(slip=slip, **kw)
        acc, _ = trade([c], capital=capital, risk_pct=20, max_risk_amount=30)
        per_lot = abs(c.trade.entry - c.trade.stop) * 100_000
        assert "at most 30" in acc["sizing"] and c.trade.lots * per_lot <= 30 + 1e-6
        return c.trade.lots, per_lot
    n, per_lot = lots()
    assert (n + 0.01) * per_lot > 30                        # the largest lot size that stays within 30, not 40
    slipped, _ = lots(slip=0.0002)                          # a market order leaves room for its entry slippage
    assert slipped < n and slipped * (per_lot + 20) <= 30 + 1e-6
    assert lots(size_mult=0.5)[0] * per_lot <= 15 + 1e-6
    assert lots(capital=100)[0] * per_lot <= 20 + 1e-6      # below the maximum the percentage applies


def test_losing_streak_rule():
    def run(action):
        cs = [cand("EURUSD", T), cand("GBPUSD", T + 2 * H, loss_streak={"after": 1, "action": action})]
        return trade(cs, risk_pct=10)[1], cs[1].trade.lots
    assert run("stop") == ([None, ab.STREAK], None)
    assert run("half_size") == ([None, None], 0.45)


def test_tp1_part_is_banked_when_it_closes_and_small_positions_stay_whole():
    part = lambda: ab.Leg(1.5, (T + H).isoformat(), False, "tp3", "All targets reached.", True)
    a, b = cand(hours=5, part=part()), cand("GBPUSD", T + 3 * H)
    trade([a, b], risk_pct=10)
    assert a.trade.gross_r == pytest.approx(0.25) and a.trade.pnl == 250 and a.trade.reason == "Stop-loss hit after TP1."
    assert b.trade.lots == 1.07                                    # sized on 10,000 + 750 taken at TP1
    small = cand(hours=5, part=part())
    acc, _ = trade([small], capital=1_500)                         # $15 risk = 0.01 lots
    assert small.trade.gross_r == -1 and small.trade.tp1_share is None and acc["unsplit"] == 1


def test_open_trades_at_the_end_of_the_data_are_valued():
    acc, _ = trade([cand(hours=None, r=0.5)], risk_pct=10)
    assert acc["net_profit"] == 500


# ------------------------------------------------------------------ one signal
def setup(**kw):
    d = dict(direction="BUY", order_type="market", entry=1.1, stop=1.09, targets=[1.12, 1.13, 1.14], tp_weights=None,
             be_r=None, tp_capped=None, follow_exits=False, close_by=None, close_reason=None, size_mult=1.0,
             loss_streak=None, expiry=(T + 4 * H).to_pydatetime())
    return SimpleNamespace(**{"fixed_exits": False, **d, **kw})


def outcome(s, bars, rules=None, flips=(), spread=0.0, **cfg):
    """bars: (low, high) of consecutive M15 candles."""
    idx = pd.date_range(T, periods=len(bars), freq="15min")
    m15 = pd.DataFrame({"open": [(a + b) / 2 for a, b in bars], "high": [b for _, b in bars], "low": [a for a, _ in bars],
                        "close": [(a + b) / 2 for a, b in bars]}, index=idx)
    ex = ExecSettings(**{"exit_on_choch": bool(flips), "breakeven_at_r": 0, **cfg})
    tr = bt.BTTrade("EURUSD", T.isoformat(), s.direction, "x", "M15", "London", 80, "High", {}, "trending", s.entry, s.stop,
                    s.targets, [2, 3, 4])
    return ab.simulate(s, ex, rules, get("EURUSD"), tr, m15, T, spread, {"BUY": list(flips), "SELL": []}).trade


def test_a_resting_limit_order_fills_and_stops_in_one_candle_and_is_not_cancelled_at_tp1():
    limit = setup(order_type="limit")
    assert outcome(limit, [(1.101, 1.102), (1.085, 1.102)]).net_r == -1        # a signal would be "invalidated"
    tr = outcome(limit, [(1.101, 1.125), (1.099, 1.12), (1.10, 1.131)])         # TP1 first, then the entry
    assert tr.triggered and tr.gross_r == 3
    assert not outcome(limit, [(1.101, 1.102)] * 20).triggered                  # expires


def test_break_even_covers_the_spread_and_buffer():
    bars = [(1.099, 1.101), (1.101, 1.111), (1.095, 1.105)]
    tr = outcome(setup(), bars, breakeven_at_r=1, spread=0.0001, breakeven_buffer_pips=2)
    assert tr.reason == "Stopped at break-even." and tr.gross_r == pytest.approx(0.03)
    assert outcome(setup(), [(1.099, 1.101), (1.0995, 1.1015), (1.099, 1.1005)], breakeven_at_r=0.05, spread=0.002).status \
        == "open_at_end"                                                        # price never got past the new stop


def test_change_of_direction_end_of_day_and_no_time_limit():
    flat = [(1.099, 1.101)] * 700                                               # over 7 days
    tr = outcome(setup(), flat, flips=[T + H])
    assert "change of direction" in tr.reason and tr.closed == (T + 1.25 * H).isoformat()
    tr = outcome(setup(), flat, rules=TradeRules())
    assert tr.closed == "2026-12-14T21:45:00+00:00"                             # 16:45 New York
    assert outcome(setup(), flat).status == "open_at_end"                       # signals stop after 5 days, orders do not


def test_strategy_time_stop_only_when_its_exits_are_followed():
    flat, cb = [(1.099, 1.101)] * 40, (T + 2 * H).to_pydatetime()
    assert outcome(setup(close_by=cb), flat).status == "open_at_end"
    assert outcome(setup(close_by=cb, close_reason="Time stop.", follow_exits=True), flat).reason == "Time stop."


def test_price_checks_at_the_entry():
    ex = ExecSettings()
    check = lambda s, price, spread=0.0, rr=2.0: ab._entry_checks(s, ex, price, spread, rr)
    assert check(setup(), 1.1) == (None, None)
    assert check(setup(), 1.1, spread=0.001) == (ab.RR_NOW, None)               # the ask is nearer TP1
    assert check(setup(), 1.103) == (ab.DRIFT, None)
    assert check(setup(order_type="limit"), 1.102) == (None, None)
    assert check(setup(order_type="limit"), 1.0995) == (None, ab.PASSED)
    assert check(setup(order_type="stop"), 1.102) == (None, ab.PASSED)


# ------------------------------------------------------------------ whole runs
def _loader(missing=()):
    sim = SimulatedProvider()

    async def load(inst, tf, s, e):
        if inst.symbol in missing:
            raise DataUnavailable(f"no history for {inst.symbol}")
        return (await sim.history(inst, tf, s, e)).df, "simulated", True
    return load


@pytest.fixture
def signals(monkeypatch):
    """A confirmed BUY at the market price every hour, with a stop of 1%. The engine itself is tested elsewhere."""
    def generate(ctx, frames, active):
        x = ctx.price
        s = Setup(ctx.inst.symbol, "BUY", "Fake", "market", "actionable", x, (x, x), x * 0.99,
                  [x * 1.021, x * 1.03, x * 1.04], [], "M15", x, score=80, rr=[2.1, 3, 4])
        s.strategy = "sweep_mss"
        s.expiry = ctx.now + timedelta(hours=4)
        return [s]
    monkeypatch.setattr(ab, "generate", generate)
    monkeypatch.setattr(StrategySet, "needs_neutral_bias", True)


def _run(symbols=("BTCUSD", "ETHUSD"), missing=(), days=3, floor=0, **cfg):
    start = datetime(2026, 11, 2, tzinfo=timezone.utc)
    auto = ab.AutoRun(settings=ExecSettings(**{"min_score": 0, "max_open_trades": 10, "max_trades_per_day": 10,
                                               **cfg}).model_dump(), publish_min=floor, publish_min_crypto=floor)
    conf = bt.BTConfig(symbols=list(symbols), start=start, end=start + timedelta(days=days), auto=auto.__dict__, capital=10_000,
                       rules=TradeRules().model_dump())
    return asyncio.run(bt.run(None, None, conf, history_loader=_loader(missing)))


def test_whole_run_reports_traded_and_skipped_signals(signals):
    rep = _run(pair_strategies={"ETHUSD": []})
    traded = [t for t in rep["trades"] if t["published"]]
    assert traded and all(t["skip"] is None and t["symbol"] == "BTCUSD" for t in traded)
    eth = [t for t in rep["trades"] if t["symbol"] == "ETHUSD"]
    assert eth and {t["skip"] for t in eth} == {ab.STRATEGY}
    assert rep["not_traded"][ab.STRATEGY]["signals"] == len(eth)
    assert sum(t["pnl"] or 0 for t in traded) == pytest.approx(rep["account"]["net_profit"], abs=0.05)
    assert rep["config"]["auto"]["pair_strategies"] == {"ETHUSD": []}


def test_hours_and_score_settings_block_signals(signals):
    closed = {"start": "00:00", "end": "00:00", "days": list(range(7))}
    assert set(_run(["BTCUSD"], blackouts=[closed])["not_traded"]) == {ab.HOURS}
    assert set(_run(["BTCUSD"], min_score=100)["not_traded"]) == {ab.SCORE}


def test_a_pair_without_history_is_left_out():
    rep = _run(missing=("ETHUSD",), days=2)
    assert list(rep["missing"]) == ["ETHUSD"] and list(rep["data"]) == ["BTCUSD"]
    with pytest.raises(DataUnavailable):
        _run(missing=("BTCUSD", "ETHUSD"), days=2)


# ------------------------------------------------------------------ API
def test_api_runs_the_saved_settings_on_every_eligible_or_chosen_pair(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from app.config import get_settings
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/auto.db")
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
        assert c.post("/api/backtests", json=body, headers=h).status_code == 422               # no instrument, not auto
        c.put("/api/exec/settings", headers=h, json={"all_symbols": False, "symbols": ["EURUSD", "XAUUSD", "GBPUSD"],
                                                     "pair_strategies": {"GBPUSD": []}, "risk_pct": 0.5})
        assert sorted(c.get("/api/exec").json()["eligible_pairs"]) == ["EURUSD", "XAUUSD"]     # GBPUSD has no strategy
        post = lambda **kw: c.post("/api/backtests", json={**body, **kw}, headers=h)
        assert post(auto={}).status_code == 200
        assert sorted(seen[-1].symbols) == ["EURUSD", "XAUUSD"] and seen[-1].auto["settings"]["risk_pct"] == 0.5
        assert post(auto={"risk_pct": 2}, symbols=["XAUUSD"]).status_code == 200
        assert seen[-1].symbols == ["XAUUSD"] and seen[-1].auto["settings"]["risk_pct"] == 2
        assert c.get("/api/exec").json()["settings"]["risk_pct"] == 0.5                        # the settings are untouched
        assert post(auto={}, symbols=["USDJPY"]).status_code == 422
        assert post(auto={"risk_pct": 500}).status_code == 422
        assert post(auto={"nonsense": 1}).status_code == 422
        assert "XAUUSD" in c.get("/api/backtests").json()[0]["config"]["symbols"]
    get_settings.cache_clear()
