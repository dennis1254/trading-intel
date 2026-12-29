"""Why a trade won or lost, and which changes are suggested (engine/insights.py)."""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

import pytest

from app.db.models import AutoTrade, BacktestRun, Signal
from app.engine import insights as ins

T0 = datetime(2026, 9, 7, 9, 0, tzinfo=timezone.utc)      # a Monday


def trade(r=-1.0, i=0, **kw) -> dict:
    """A tracked trade: entry 100, stop 99, targets +2R/+3R/+4R."""
    t = {"id": i, "signal_id": None, "source": "signals", "symbol": "EURUSD", "category": "major", "strategy": "A",
         "direction": "BUY", "session": "London", "score": 80, "timeframe": "M15", "opened": T0 + timedelta(hours=7 * i),
         "filled": None, "closed": None, "r": r, "gross_r": r, "cost_r": 0.0, "mfe": 0.5, "mae": -1.0,
         "planned_r": [2.0, 3.0, 4.0], "tracked": True, "reason": "Stop-loss hit.", "breakdown": {}, "warnings": [],
         "rsi_state": None, "condition": None}
    return t | kw


def win(r=2.0, **kw) -> dict:
    return trade(r, **({"mfe": 4.0, "mae": -0.2, "reason": "All targets reached."} | kw))


@pytest.mark.parametrize("t,expected", [
    (trade(mfe=0.1), "never_worked"),
    (trade(mfe=0.6), "faded"),
    (trade(mfe=1.4), "gave_back"),
    (trade(-0.12, gross_r=0.0, cost_r=0.12, mfe=1.2, reason="Stopped at break-even."), "costs"),
    (trade(-0.4, reason="Time exit after 5 days."), "time_exit"),
    (trade(-0.4, tracked=False, mfe=None, reason="M15 CHOCH bearish at 1.1 (closed candle x)"), "direction_exit"),
    (trade(-1.0, tracked=False, mfe=None, reason="stop-loss"), "stop"),
    (trade(-1.0, tracked=False, mfe=None, reason=""), "stop"),
    (trade(-0.3, tracked=False, mfe=None, reason=""), "other"),
    (win(3.0), "all_targets"),
    (win(0.67, reason="Stopped at break-even after TP1."), "partial"),
    (win(0.5, reason="Time exit after 5 days."), "time_exit"),
    (trade(0.0), "flat"),
])
def test_cause_comes_from_the_recorded_path(t, expected):
    assert ins.cause(t) == expected


def test_explanation_states_path_conditions_and_similar_trades():
    bad = trade(-1.15, gross_r=-1.0, cost_r=0.15, mfe=1.4, session="Off-session", condition="ranging",
                breakdown={"htf_alignment": 4, "structure": 15, "overbought_oversold": -5, "fundamental_news": 1},
                filled=T0, closed=T0 + timedelta(minutes=45))
    e = ins.explain(bad, peers=[bad] + [trade(i=i, session="Off-session") for i in range(1, 6)])
    assert e["outcome"] == "lost" and e["cause"] == "gave_back"
    text = " ".join(e["what_happened"])
    assert "+1.40R" in text and "+2.00R" in text and "0.15R" in text and "45 minutes" in text
    against = " ".join(e["against"])
    assert "higher timeframes: 4 of 20" in against and "overbought" in against and "ranging" in against
    assert any("structure" in x.lower() for x in e["in_favour"])
    rec = next(s for s in e["similar"] if s["trait"] == "Session")
    assert rec["trades"] == 6 and rec["win_rate"] == 0


def test_stop_candle_that_also_touched_tp1_is_not_counted_as_a_hit():
    """The monitor counts the stop first, so MFE beyond TP1 on a stopped trade is not a banked target."""
    assert not ins._tp1_hit(trade(mfe=2.5)) and ins._tp1_hit(win(0.67, reason="Stopped at break-even after TP1.", mfe=2.5))


def mixed(n, bad_session_wins, seed=1):
    """Good London trades, and an Asian session whose win rate is chosen."""
    rng, out = random.Random(seed), []
    for i in range(n):
        asian = i % 3 == 0
        won = rng.random() < (bad_session_wins if asian else 0.5)
        out.append((win if won else trade)(i=i, session="Asian" if asian else "London"))
    return out


def test_losing_session_is_suggested_with_both_win_rate_and_average_r():
    s = ins.suggest(mixed(240, 0.08))
    top = s["suggestions"][0]
    assert top["key"] == "session:Asian" and top["evidence"] == "strong"
    assert top["after"]["win_rate"] > top["before"]["win_rate"] and top["after"]["avg_r"] > top["before"]["avg_r"]
    assert top["removed"]["trades"] == 80 and top["after"]["trades"] == 160
    assert s["walk_forward"]["chosen"] and s["walk_forward"]["after"]["avg_r"] > s["walk_forward"]["before"]["avg_r"]


def test_noise_rarely_gives_a_strong_suggestion():
    """Results unrelated to any condition: strong evidence should be rare."""
    hits = 0
    for seed in range(40):
        rng = random.Random(seed)
        ts = [(win if rng.random() < 0.34 else trade)(
            i=i, session=rng.choice(["Asian", "London", "New York"]), symbol=rng.choice(["EURUSD", "XAUUSD", "GBPUSD"]),
            score=rng.uniform(75, 92)) for i in range(150)]
        hits += any(x["evidence"] == "strong" and x["kind"] == "filter" for x in ins.suggest(ts)["suggestions"])
    assert hits <= 4


def test_no_suggestions_from_few_trades():
    s = ins.suggest(mixed(ins.MIN_TRADES - 1, 0.0))
    assert s["suggestions"] == [] and s["needed"] == 1
    assert ins.report([])["stats"]["win_rate"] is None


def test_a_weak_but_profitable_group_is_never_suggested():
    """Asian wins less often than London yet still makes money: dropping it lifts the win rate and loses R."""
    s = ins.suggest(mixed(300, 0.42))
    assert not any(x["key"] == "session:Asian" for x in s["suggestions"])


def test_nearer_target_that_wins_more_but_earns_less_is_listed_as_one_to_avoid():
    ts = []
    for i in range(120):       # 40% reach every target, 20% fail after +1.2R, the rest fail at once
        k = i % 5
        ts.append(win(3.0, i=i) if k < 2 else trade(i=i, mfe=1.2 if k == 2 else 0.1))
    s = ins.suggest(ts)
    one = next(x for x in s["avoid"] if x["key"] == "exit:+1R")
    assert one["after"]["win_rate"] == 0.6 and one["before"]["win_rate"] == 0.4
    assert one["after"]["avg_r"] == pytest.approx(0.2) and one["before"]["avg_r"] == pytest.approx(0.6)
    assert not any(x["kind"] == "exit" for x in s["suggestions"])


def test_nearer_target_is_suggested_when_it_earns_more():
    ts = [win(0.67, i=i, mfe=2.1, reason="Stopped at break-even after TP1.") if i % 2 else trade(i=i, mfe=0.1) for i in range(80)]
    s = ins.suggest(ts)
    e = next(x for x in s["suggestions"] if x["kind"] == "exit")
    assert e["key"] == "exit:TP1" and e["after"]["avg_r"] == pytest.approx(0.5)


def test_api_reports_signals_orders_and_backtests(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/ins.db")
    monkeypatch.setenv("API_TOKEN", "tok")
    from app.config import get_settings
    get_settings.cache_clear()
    from app.api import main
    with TestClient(main.app) as c:
        with main.rt.sf() as db:
            s = Signal(dedupe_key="k", symbol="EURUSD", category="major", direction="BUY", setup_type="A", order_type="limit",
                       entry=1.1, entry_zone_low=1.1, entry_zone_high=1.1, stop=1.09, tp1=1.12, tp2=1.13, tp3=1.14,
                       rr=[2, 3, 4], score=80, score_breakdown={"structure": 3}, classification="High quality",
                       entry_timeframe="M15", session="London", expires_at=T0, payload={"warnings": ["W1"]},
                       created_at=T0, triggered_at=T0, closed_at=T0 + timedelta(hours=3), status="stopped", mfe=1.3, mae=-1.0,
                       outcome_r=-1.0, outcome_reason="Stop-loss hit.")
            waiting = Signal(**{k: getattr(s, k) for k in ("symbol", "category", "direction", "setup_type", "order_type", "entry",
                                "entry_zone_low", "entry_zone_high", "stop", "tp1", "tp2", "tp3", "rr", "score", "score_breakdown",
                                "classification", "entry_timeframe", "session", "expires_at", "payload")}, dedupe_key="k2")
            bt_trade = {"symbol": "BTCUSD", "time": T0.isoformat(), "direction": "SELL", "setup_type": "B", "entry_tf": "M15",
                        "session": "Off-session", "score": 78, "breakdown": {}, "market_condition": "ranging", "entry": 100,
                        "stop": 101, "targets": [98, 97, 96], "status": "stopped", "triggered": True, "gross_r": -1.0,
                        "cost_r": 0.1, "net_r": -1.1, "mfe": 0.1, "mae": -1.0, "closed": None, "filled": T0.isoformat(),
                        "reason": "Stop-loss hit.", "published": True}
            run = BacktestRun(status="ok", trades=[bt_trade, bt_trade | {"symbol": "ETHUSD", "status": "open_at_end"},
                                                   bt_trade | {"symbol": "SOLUSD", "triggered": False}])
            db.add_all([s, waiting, run])
            db.flush()
            db.add(AutoTrade(signal_id=s.id, client_id="c1", symbol="EURUSD", direction="BUY", kind="market", account="demo",
                             status="closed", entry=1.1, stop=1.09, risk_money=50.0, profit=-20.0, opened_at=T0, closed_at=T0,
                             close_reason="M15 CHOCH bearish at 1.096 (closed candle x)"))
            db.commit()
            sid, wid, rid = s.id, waiting.id, run.id
        d = c.get("/api/insights").json()
        assert d["total"] == 1 and d["losses"][0]["key"] == "gave_back" and d["needed"] == ins.MIN_TRADES - 1
        assert d["trades"][0]["against"][-1] == "W1"
        assert c.get("/api/insights", params={"symbol": "GBPUSD"}).json()["total"] == 0
        a = c.get("/api/insights", params={"source": "auto"}).json()["trades"][0]
        assert a["cause"] == "direction_exit" and a["r"] == -0.4 and any("-1.00R" in x for x in a["what_happened"])
        b = c.get("/api/insights", params={"source": "backtest", "run_id": rid}).json()
        assert b["total"] == 1 and b["trades"][0]["cause"] == "never_worked"
        assert c.get("/api/insights", params={"source": "backtest", "run_id": 99}).status_code == 404
        one = c.get(f"/api/backtests/{rid}/explain", params={"symbol": "BTCUSD", "time": T0.isoformat()}).json()
        assert one["r"] == -1.1 and "The market was ranging, not trending" in one["against"]
        assert c.get(f"/api/backtests/{rid}/explain", params={"symbol": "SOLUSD", "time": T0.isoformat()}).status_code == 404
        assert c.get(f"/api/signals/{sid}").json()["why"]["cause"] == "gave_back"
        assert c.get(f"/api/signals/{wid}").json()["why"] is None
    get_settings.cache_clear()


def test_unconfirmed_setups_suggestion_points_to_its_switch():
    ts = [trade(i=i, breakdown={"entry_confirmation": 6.0}) if i % 2 else
          (win if i % 4 else trade)(i=i, breakdown={"entry_confirmation": 15.0}) for i in range(60)]
    top = next(x for x in ins.suggest(ts)["suggestions"] if x["key"] == "component:entry_confirmation")
    assert top["link"] == "/settings" and "Only publish confirmed setups" in top["action"]
    assert top["backtestable"] is False and top["removed"]["trades"] == 30
