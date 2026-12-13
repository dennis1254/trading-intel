"""Which signals reach you on Telegram (Settings → Alert routing, key settings.alert_rules).

Mode "all" sends every published signal (the old behaviour). Mode "rules" sends a signal only if at
least one rule matches it; a rule matches when the pair, the strategy and the session all fit. An
empty list in a rule means "any". Follow-up alerts (entry, TPs, stop) follow the same decision as
the signal's first alert, so you never get updates for a trade you were not told about.

Signals are still found, published in the app and (if switched on) auto-traded as before: these
rules only decide what is pushed to Telegram.
"""
from __future__ import annotations

from datetime import datetime, timezone

from pydantic import BaseModel, Field, field_validator

from ..instruments import INSTRUMENTS

KEY = "settings.alert_rules"
SESSION_NAMES = ("Sydney", "Asian", "London", "New York")
BEST = "best"     # the pair's own best sessions (Strategies → Best sessions)


class AlertRule(BaseModel):
    name: str = Field("", max_length=60)
    symbols: list[str] = Field(default_factory=list)       # empty = any pair
    strategies: list[str] = Field(default_factory=list)    # setup names, e.g. "Breakout and retest"; empty = any
    sessions: list[str] = Field(default_factory=list)      # Sydney/Asian/London/New York/best; empty = any
    min_score: float = Field(0, ge=0, le=100)
    model_config = {"extra": "forbid"}

    @field_validator("symbols")
    @classmethod
    def _known(cls, v):
        v = [s.upper() for s in v]
        bad = [s for s in v if s not in INSTRUMENTS]
        if bad:
            raise ValueError(f"unknown instruments: {', '.join(bad)}")
        return v

    @field_validator("sessions")
    @classmethod
    def _sessions(cls, v):
        bad = [s for s in v if s not in SESSION_NAMES + (BEST,)]
        if bad:
            raise ValueError(f"unknown sessions: {', '.join(bad)} (use {', '.join(SESSION_NAMES)} or best)")
        return v


class AlertRules(BaseModel):
    mode: str = Field("all", pattern="^(all|rules)$")
    rules: list[AlertRule] = Field(default_factory=list, max_length=50)
    model_config = {"extra": "forbid"}


def sessions_in(label: str) -> set[str]:
    """'London/New York' or 'Asian + London' -> {'London', 'New York'} / {'Asian', 'London'}."""
    parts = set()
    for chunk in (label or "").replace("/", " + ").split(" + "):
        if chunk.strip() in SESSION_NAMES:
            parts.add(chunk.strip())
    return parts


def strategy_name(setup_type: str) -> str:
    """The strategy a signal came from, as named on the Strategies page."""
    if setup_type in ("Trend pullback to demand", "Trend pullback to supply"):
        return "Trend pullback to demand / supply"
    return setup_type


def rule_matches(rule: AlertRule, symbol: str, setup_type: str, session: str, score: float,
                 best: dict[str, list[str]] | None = None) -> bool:
    if rule.symbols and symbol not in rule.symbols:
        return False
    if rule.strategies and strategy_name(setup_type) not in rule.strategies:
        return False
    if score < rule.min_score:
        return False
    if rule.sessions:
        now = sessions_in(session)
        wanted = {s for s in rule.sessions if s != BEST}
        if BEST in rule.sessions:
            from ..engine.sessions import default_best_sessions
            inst = INSTRUMENTS.get(symbol)
            wanted |= set((best or {}).get(symbol) or (default_best_sessions(inst) if inst else []))
        if not (now & wanted):
            return False
    return True


def should_send(rules: AlertRules, symbol: str, setup_type: str, session: str, score: float,
                best: dict[str, list[str]] | None = None) -> bool:
    if rules.mode == "all":
        return True
    return any(rule_matches(r, symbol, setup_type, session, score, best) for r in rules.rules)


def load(session_factory) -> AlertRules:
    from ..db.models import CacheEntry
    with session_factory() as db:
        row = db.get(CacheEntry, KEY)
        value = dict(row.value) if row and row.value else {}
    try:
        return AlertRules.model_validate(value)
    except Exception:   # never silently drop alerts because of a bad stored value
        return AlertRules()


def save(session_factory, rules: AlertRules) -> None:
    from ..db.models import CacheEntry
    with session_factory() as db:
        db.merge(CacheEntry(key=KEY, value=rules.model_dump(), updated_at=datetime.now(timezone.utc)))
        db.commit()
