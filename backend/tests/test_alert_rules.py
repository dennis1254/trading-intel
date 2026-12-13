"""Alert routing: which signals reach Telegram."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.db.models import Notification, Signal, make_session_factory
from app.notify import alert_rules as ar
from app.notify.telegram import Notifier

R = ar.AlertRule


def test_session_label_parsing():
    assert ar.sessions_in("London/New York") == {"London", "New York"}
    assert ar.sessions_in("Asian + London") == {"Asian", "London"}
    assert ar.sessions_in("Off-session") == set()


@pytest.mark.parametrize("rule, args, ok", [
    (R(), ("EURUSD", "Breakout and retest", "London", 80), True),
    (R(symbols=["eurusd", "GBPUSD"]), ("EURUSD", "x", "Asian", 80), True),
    (R(symbols=["GBPUSD"]), ("EURUSD", "x", "Asian", 80), False),
    (R(strategies=["Trend pullback to demand / supply"]), ("EURUSD", "Trend pullback to supply", "London", 80), True),
    (R(strategies=["Breakout and retest"]), ("EURUSD", "H4 trend + M15 CHOCH", "London", 80), False),
    (R(sessions=["New York"]), ("EURUSD", "x", "London/New York", 80), True),
    (R(sessions=["Asian"]), ("EURUSD", "x", "London/New York", 80), False),
    (R(min_score=85), ("EURUSD", "x", "London", 80), False),
    (R(sessions=["best"]), ("USDJPY", "x", "Asian", 80), True),       # JPY is best in Asia by default
    (R(sessions=["best"]), ("EURUSD", "x", "Sydney", 80), False),
])
def test_rule_matching(rule, args, ok):
    assert ar.rule_matches(rule, *args) is ok


def test_best_sessions_use_your_edits():
    assert ar.rule_matches(R(sessions=["best"]), "EURUSD", "x", "Sydney", 80, {"EURUSD": ["Sydney"]})


def test_modes_and_validation():
    all_ = ar.AlertRules()
    assert ar.should_send(all_, "EURUSD", "x", "Off-session", 0)
    none = ar.AlertRules(mode="rules")
    assert not ar.should_send(none, "EURUSD", "x", "London", 90)
    two = ar.AlertRules(mode="rules", rules=[R(symbols=["GBPUSD"]), R(strategies=["x"], sessions=["London"])])
    assert ar.should_send(two, "EURUSD", "x", "London", 90) and not ar.should_send(two, "EURUSD", "y", "London", 90)
    with pytest.raises(ValidationError, match="unknown instruments"):
        R(symbols=["NOPE"])
    with pytest.raises(ValidationError, match="unknown sessions"):
        R(sessions=["Tokyo"])


def test_notifier_skips_telegram_but_keeps_in_app(tmp_path, monkeypatch):
    sf = make_session_factory(f"sqlite:///{tmp_path}/n.db")
    now = datetime(2026, 12, 14, 10, tzinfo=timezone.utc)
    ids = []
    with sf() as db:
        for sym in ("EURUSD", "GBPUSD"):
            s = Signal(dedupe_key=sym, symbol=sym, category="major", direction="BUY", setup_type="Breakout and retest",
                       order_type="limit", entry=1.1, entry_zone_low=1.1, entry_zone_high=1.1, stop=1.09, tp1=1.12,
                       tp2=1.13, tp3=1.14, rr=[2, 3, 4], score=80, score_breakdown={}, classification="High",
                       entry_timeframe="H1", session="London", created_at=now, expires_at=now + timedelta(hours=4),
                       payload={}, simulated=False, status="pending")
            db.add(s)
            db.commit()
            ids.append(s.id)
    ar.save(sf, ar.AlertRules(mode="rules", rules=[R(symbols=["EURUSD"], sessions=["London"])]))
    n = Notifier("tok", "chat", "http://x")
    sent = []

    async def fake_send(text):
        sent.append(text)
    monkeypatch.setattr(n, "send_telegram", fake_send)
    for i in ids:
        n.queue(i, "published")
    asyncio.run(n.flush(sf))
    assert len(sent) == 1 and "EURUSD" in sent[0]
    with sf() as db:
        chans = sorted((x.signal_id, x.channel) for x in db.query(Notification).all())
    assert chans == sorted([(ids[0], "inapp"), (ids[0], "telegram"), (ids[1], "inapp")])


def test_alert_rules_api(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/a.db")
    monkeypatch.setenv("API_TOKEN", "tok")
    from app.api import main
    h = {"X-API-Token": "tok"}
    with TestClient(main.app) as c:
        assert c.get("/api/alert-rules").json() == {"mode": "all", "rules": []}
        opts = c.get("/api/alert-rules/options").json()
        assert "EURGBP" in opts["instruments"]["minor"] and "Breakout and retest" in opts["strategies"]
        body = {"mode": "rules", "rules": [{"name": "London majors", "symbols": ["EURUSD"], "strategies": [],
                                            "sessions": ["London"], "min_score": 75}]}
        assert c.put("/api/alert-rules", json=body).status_code == 401
        assert c.put("/api/alert-rules", headers=h, json=body).json()["rules"][0]["name"] == "London majors"
        assert c.get("/api/alert-rules").json()["mode"] == "rules"
        assert c.put("/api/alert-rules", headers=h, json={"mode": "some"}).status_code == 422
