"""Learning from results: groups, suggestions, approvals, and what an approved change does to an order."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from app import execution as ex
from app.db.models import AutoTrade, ExecLog, LearnedRule, Signal
from app.engine import adaptive as ad
from test_execution import NOW, FakeMD, add_signal, sf, trader  # noqa: F401  (sf is a fixture)

T0 = datetime(2026, 1, 5, 9, tzinfo=timezone.utc)


def trades(n, mean, condition="trending", strategy="apa", session="London", seed=1, start=T0, step=1.0, sd=1.0):
    rs = np.random.default_rng(seed).normal(0, sd, n)
    rs = rs - rs.mean() + mean
    return [{"strategy": strategy, "condition": condition, "session": session, "opened": start + timedelta(days=i * step),
             "closed": start + timedelta(days=i * step, hours=5), "r": float(r), "symbol": "EURUSD", "direction": "BUY",
             "source": "signals"} for i, r in enumerate(rs)]


def learned(rows, **kw):
    now = max(t["closed"] for t in rows) + timedelta(days=1)
    return {(g.strategy, g.trait, g.value): g.learned for g in ad.learn(rows, now, 180, **kw) if g.learned}


# ------------------------------------------------------------------ learning
def test_a_condition_that_loses_is_singled_out():
    rows = trades(60, 0.4) + trades(60, -0.7, "ranging", seed=2)
    assert learned(rows) == {("apa", "condition", "ranging"): "skip"}


def test_a_strategy_that_loses_everywhere_gets_one_suggestion():
    rows = trades(60, -0.7) + trades(60, -0.7, "ranging", seed=2)
    assert learned(rows) == {("apa", "all", ""): "skip"}


def test_weaker_evidence_asks_for_half_size():
    # Eight groups that break even make a loss of this size less surprising than it is on its own.
    rows = trades(60, -0.22)
    for k in range(8):
        rows += trades(60, 0.05, strategy=f"custom:{k}", seed=10 + k)
    assert set(learned(rows).values()) == {"half"}


def test_too_few_trades_or_days_say_nothing():
    assert learned(trades(19, -0.9)) == {}
    assert learned(trades(60, -0.9, step=0.1)) == {}        # 60 trades within 6 days


def test_trades_opened_on_one_day_do_not_count_as_separate_evidence():
    # Fifteen days with one result each, repeated over eight pairs, is still fifteen observations.
    days = trades(15, -0.2)
    one = ad._measure(*(np.array(x, float) for x in ([t["r"] for t in days], [1] * 15, range(15))))
    rep = ad._measure(*(np.array(x, float) for x in ([t["r"] for t in days] * 8, [1] * 120, list(range(15)) * 8)))
    assert rep[1] == pytest.approx(one[1]) and rep[2] == 15


def test_recent_trades_count_more():
    rows = trades(60, 0.6) + trades(60, -0.6, seed=2, start=T0 + timedelta(days=60))
    now = rows[-1]["closed"]
    even, recent = (next(g for g in ad.learn(rows, now, h) if g.trait == "all") for h in (3650, 20))
    assert even.avg_r == pytest.approx(0, abs=0.02) and recent.avg_r < -0.4


def test_an_approved_change_stays_until_the_group_stops_losing():
    key = {"apa|condition|ranging": "skip"}
    slight = trades(60, 0.4) + trades(60, -0.05, "ranging", seed=2)
    assert learned(slight) == {} and learned(slight, in_force=key) == {("apa", "condition", "ranging"): "skip"}
    assert learned(trades(60, 0.4) + trades(60, 0.05, "ranging", seed=2), in_force=key) == {}


def test_replay_uses_only_trades_already_closed():
    rows = trades(120, -0.6, sd=0.5)
    res = ad.replay(rows, 180)
    assert res["verdict"] == "helped" and res["skipped"] > 50
    assert res["after"]["trades"] >= ad.MIN_TRADES              # the first ones had nothing to learn from
    assert res["gain_r"] == pytest.approx(res["after"]["total_r"] - res["before"]["total_r"], abs=0.02)
    late = [t | {"closed": rows[-1]["opened"] + timedelta(days=9)} for t in rows]      # nothing known until the end
    assert ad.replay(late, 180)["verdict"] == "none"
    assert ad.replay(rows[:30], 180)["needed"] == 30


# ------------------------------------------------------------------ suggestions and approvals
def closed_signal(sf, i, r, condition, **payload):
    sid = add_signal(sf, setup_type="A.P.A", status="stopped" if r < 0 else "tp3", outcome_r=r, session="London",
                     created_at=T0 + timedelta(days=i), closed_at=T0 + timedelta(days=i, hours=4), entry=1.1, stop=1.05,
                     payload={"status": "actionable", "strategy": "apa", "market_condition": condition, **payload})
    with sf() as db:
        s = db.get(Signal, sid)
        s.dedupe_key = f"k{sid}"
        db.commit()
    return sid


def fill(sf, ranging=-0.8):
    for i in range(30):
        closed_signal(sf, i, 0.5 + 0.1 * (-1) ** i, "trending")
        closed_signal(sf, i, ranging + 0.1 * (-1) ** i, "ranging")


def rule(sf):
    with sf() as db:
        return db.query(LearnedRule).filter_by(key="apa|condition|ranging").one()


def test_a_suggestion_changes_nothing_until_approved(sf):
    fill(sf)
    news = ad.refresh(sf, NOW)
    assert [(n["key"], n["action"]) for n in news] == [("apa|condition|ranging", "skip")]
    assert ad.check(sf, "apa", "ranging", "London") is None
    assert ad.refresh(sf, NOW + timedelta(hours=1)) == []           # announced once
    r = rule(sf)
    with pytest.raises(ad.Outdated):
        ad.decide(sf, r.id, "approve", "half")                      # not what is suggested now
    assert "Skip" in ad.decide(sf, r.id, "approve", "skip")
    assert ad.check(sf, "apa", "ranging", "London")[0] == "skip"
    assert ad.check(sf, "apa", "trending", "London") is None and ad.check(sf, "apa", None, "London") is None
    assert ad.check(sf, "sweep_mss", "ranging", "London") is None and ad.check(sf, None, "ranging", "London") is None


def test_dismissed_and_removed_ones_stay_away_until_there_is_more_evidence(sf):
    fill(sf)
    ad.refresh(sf, NOW)
    ad.decide(sf, rule(sf).id, "dismiss", "skip")
    ad.refresh(sf, NOW)
    assert rule(sf).proposed is None
    ad.decide(sf, rule(sf).id, "reconsider")
    ad.refresh(sf, NOW)
    ad.decide(sf, rule(sf).id, "approve", "skip")
    ad.decide(sf, rule(sf).id, "remove")
    ad.refresh(sf, NOW)
    assert rule(sf).active is None and rule(sf).proposed is None
    for i in range(30, 50):
        closed_signal(sf, i, -0.8 + 0.1 * (-1) ** i, "ranging")
    ad.refresh(sf, NOW)
    assert rule(sf).proposed == "skip"


def test_recovery_suggests_lifting_and_waits_for_approval(sf):
    fill(sf)
    ad.refresh(sf, NOW)
    ad.decide(sf, rule(sf).id, "approve", "skip")
    for i in range(30, 100):
        closed_signal(sf, i, 1.0 + 0.1 * (-1) ** i, "ranging")
    assert [n["action"] for n in ad.refresh(sf, NOW)] == ["lift"]
    assert rule(sf).active == "skip"
    ad.decide(sf, rule(sf).id, "approve", "lift")
    assert ad.check(sf, "apa", "ranging", "London") is None


def test_what_is_learned_from(sf):
    a = closed_signal(sf, 0, 1.0, "trending")
    closed_signal(sf, 1, 1.0, "trending", status="pending_confirmation")        # never auto-traded: left out
    closed_signal(sf, 2, 1.0, "trending")
    with sf() as db:
        db.add(AutoTrade(signal_id=a, client_id="s1", symbol="EURUSD", direction="BUY", kind="market", account="demo",
                         status="closed", entry=1.1, stop=1.05, risk_money=50, profit=-25))
        db.commit()
    got = ad.collect(sf, ad.AdaptiveSettings(backtest_run=99))
    assert (got["live"], got["real"], got["backtest"]) == (2, 1, 0) and "#99" in got["note"]
    assert got["trades"][0]["r"] == -0.5 and 0.9 < got["trades"][1]["r"] < 1.0      # the real result; costs taken off


def test_renaming_a_custom_strategy_keeps_its_changes(sf):
    with sf() as db:
        db.add(LearnedRule(key="custom:A|all|", strategy="custom:A", trait="all", value="", active="half"))
        db.commit()
    ex.Executor(sf, trader()).rename_strategy("custom:A", "custom:B")
    assert ad.check(sf, "custom:B", None, None)[0] == "half" and ad.check(sf, "custom:A", None, None) is None


# ------------------------------------------------------------------ auto-trading
@pytest.mark.parametrize("active,trait,value,risk", [("half", "condition", "ranging", 25), ("skip", "session", "London", None),
                                                     (None, "condition", "ranging", 50), ("skip", "condition", "trending", 50)])
def test_only_approved_changes_reach_an_order(sf, active, trait, value, risk):
    with sf() as db:
        db.add(LearnedRule(key=f"apa|{trait}|{value}", strategy="apa", trait=trait, value=value, active=active, proposed="skip"))
        db.commit()
    e = ex.Executor(sf, trader(), FakeMD())
    e.update_settings({"enabled": True})
    sid = add_signal(sf, session="London", payload={"status": "actionable", "strategy": "apa", "market_condition": "ranging"})
    res = asyncio.run(e.execute(sid, NOW))
    if risk is None:
        assert res["status"] == "skipped" and "learned adjustment you approved" in res["reason"]
        return
    body = next(c[1] for c in e.trader.fake.calls if c[0] == "order")
    assert body["risk_money"] == risk
    with sf() as db:
        text = db.query(ExecLog).filter_by(action="order_placed").one().message
    assert ("Half size" in text) == (active == "half")
