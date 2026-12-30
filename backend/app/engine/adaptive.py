"""Learning from results: how each strategy does in each market condition, what to change, and the changes you approved.

Learn     Every closed trade is filed under its strategy, the market condition at entry (trending, ranging, high
          volatility) and the session. Recent trades count more (half as much per `half_life_days` of age). Published
          signals keep being tracked when auto-trading skips them, so a group that is switched off can still recover.
Suggest   A group that loses more than chance explains gets a suggestion: skip it, or trade it at half size. When a group
          you switched off is no longer losing, the suggestion is to lift the change.
Adjust    Only what you approve is applied (app/execution.py, just before an order is sized), to live and demo accounts
          alike. An adjustment can only skip a trade or halve it. Nothing here can raise risk or loosen a limit.

Rules for every strategy (strategy "*") come from engine/manual.py: conditions in which both your own trades and the
platform's lose. They use the same suggestions, approvals and limits.

`replay` answers whether this would have helped: it goes through past trades week by week, learning only from trades that
had already closed, and compares the result with taking every trade.

The figures are for trades after costs. Trades opened on the same day often win or lose together, so the test for chance
treats a day, not a trade, as one observation, and it allows for the number of groups looked at (Benjamini-Hochberg).
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..db.models import AutoTrade, BacktestRun, CacheEntry, LearnedRule, Signal
from ..instruments import INSTRUMENTS
from . import insights
from .strategies import strategy_key, strategy_label

KEY = "settings.adaptive"
SKIP, HALF, LIFT = "skip", "half", "lift"
EVERY = "*"              # a rule for every strategy
STRENGTH = {None: 0, HALF: 1, SKIP: 2}
SIZE = {None: 1.0, HALF: 0.5, SKIP: 0.0}
CONDITIONS = ("trending", "ranging", "high volatility")
TRAITS = ("all", "condition", "session")

MIN_TRADES = 20         # fewest trades in a group before anything is suggested about it
MIN_DAYS = 10           # and the fewest different days they were opened on
MIN_EXTRA = 10          # a second group for the same strategy must add at least this many trades of its own
Q_SKIP = 0.05           # skip: chance of a loss this large by luck, allowing for how many groups were looked at
P_HALF = 0.10           # half size: the same chance for this group alone
MORE_EVIDENCE = 1.5     # a suggestion you dismissed comes back only once the group has this many times the trades
REMIND_DAYS = 7
MIN_REPLAY = 60


class AdaptiveSettings(BaseModel):
    half_life_days: int = Field(180, ge=14, le=3650, description="a trade this old counts half as much as one from today")
    backtest_run: int | None = Field(None, description="also learn from this finished backtest")
    model_config = {"extra": "forbid"}


def load_settings(sf) -> AdaptiveSettings:
    with sf() as db:
        row = db.get(CacheEntry, KEY)
        value = dict(row.value) if row and row.value else {}
    try:
        return AdaptiveSettings.model_validate(value)
    except ValueError:
        return AdaptiveSettings()


def save_settings(sf, s: AdaptiveSettings) -> None:
    with sf() as db:
        db.merge(CacheEntry(key=KEY, value=s.model_dump(), updated_at=datetime.now(timezone.utc)))
        db.commit()


# ------------------------------------------------------------------ the trades it learns from
def _row(t: dict, strategy: str | None, r: float) -> dict | None:
    if strategy is None or t["closed"] is None:
        return None
    return {"strategy": strategy, "condition": t["condition"], "session": t["session"], "opened": t["opened"],
            "closed": t["closed"], "r": r, "symbol": t["symbol"], "direction": t["direction"], "source": t["source"],
            "weekday": weekday(t["opened"]), "stretched": "yes" if insights._stretched(t) else None}


def weekday(at: datetime) -> str:
    return at.astimezone(insights.WAT).strftime("%A")


def from_backtest(trades: list[dict]) -> list[dict]:
    """A backtest's published trades, plus those an auto-trading run did not take: they still show how the setup did."""
    out = []
    for raw in trades or []:
        t = insights.from_backtest(raw) if raw.get("published") or raw.get("skip") else None
        row = _row(t, strategy_key(raw["setup_type"]), t["r"]) if t else None
        if row:
            out.append(row)
    return out


def collect(sf, cfg: AdaptiveSettings) -> dict:
    """{"trades", "live", "real", "backtest", "note"}. A signal that was auto-traded counts with its real result, any
    other with its tracked result less typical costs. Exchange futures and signals that never got their entry
    confirmation are left out: auto-trading does not take them."""
    from .backtest import _cost_r
    costs = SimpleNamespace(cost_overrides={})
    rows, real, note = [], 0, None
    with sf() as db:
        paid = {t.signal_id: t.profit / t.risk_money for t in db.scalars(
            select(AutoTrade).where(AutoTrade.status == "closed", AutoTrade.signal_id.is_not(None)))
            if t.profit is not None and t.risk_money}
        for s in db.scalars(select(Signal).where(Signal.simulated.is_(False), Signal.outcome_r.is_not(None))):
            inst, payload = INSTRUMENTS.get(s.symbol), s.payload or {}
            if (inst is not None and inst.is_exchange_futures) or s.category.endswith("_futures") \
                    or payload.get("status", "actionable") != "actionable":
                continue
            r = paid.get(s.id)
            real += r is not None
            if r is None:
                r = s.outcome_r - (_cost_r(inst, s.entry, s.stop, costs) if inst is not None else 0.0)
            row = _row(insights.from_signal(s), strategy_key(s.setup_type, payload), r)
            if row:
                rows.append(row)
        extra = []
        if cfg.backtest_run is not None:
            run = db.get(BacktestRun, cfg.backtest_run)
            if run is None or run.status != "ok":
                note = f"Backtest #{cfg.backtest_run} is no longer available, so only your signals are used."
            elif run.simulated:
                note = f"Backtest #{cfg.backtest_run} used simulated prices, so it is not used."
            else:
                extra = from_backtest(run.trades)
    # The same setup can be in both: what happened live wins.
    seen = {(x["strategy"], x["symbol"], x["direction"], x["opened"].strftime("%Y-%m-%dT%H")) for x in rows}
    extra = [x for x in extra
             if (x["strategy"], x["symbol"], x["direction"], x["opened"].strftime("%Y-%m-%dT%H")) not in seen]
    return {"trades": sorted(rows + extra, key=lambda x: x["opened"]), "live": len(rows), "real": real,
            "backtest": len(extra), "note": note}


# ------------------------------------------------------------------ learning
@dataclass
class Group:
    """What one strategy did in one kind of market."""
    strategy: str
    trait: str                      # all | condition | session
    value: str
    trades: int
    days: int
    win_rate: float
    avg_r: float                    # recent trades count more
    p_loss: float                   # chance of an average this low if the group broke even
    p_gain: float
    learned: str | None = None      # None | half | skip
    manual: dict | None = None      # your own trades in the same group (rules from engine/manual.py)

    @property
    def key(self) -> str:
        return rule_key(self.strategy, self.trait, self.value)


def rule_key(strategy: str, trait: str, value: str) -> str:
    return f"{strategy}|{trait}|{value}"


def where(trait: str, value: str) -> str:
    return {"condition": f"in {value} markets" if value != "high volatility" else "when volatility is high",
            "session": "outside the main sessions" if value == "Off-session" else f"during {value}",
            "symbol": f"on {value}", "weekday": f"on {value}s",
            "stretched": "when buying overbought or selling oversold"}.get(trait, "in every market")


def _measure(r: np.ndarray, w: np.ndarray, day: np.ndarray) -> tuple[float, float, int]:
    """(weighted average, its standard error, days). The error is clustered by the day the trades were opened."""
    total = w.sum()
    m = float((w * r).sum() / total)
    _, idx = np.unique(day, return_inverse=True)
    g = int(idx.max()) + 1
    if g < 2:
        return m, math.inf, g
    sums = np.bincount(idx, weights=w * (r - m))
    return m, math.sqrt(float((sums ** 2).sum()) * g / (g - 1)) / total, g


def _p_below(m: float, se: float) -> float:
    """Chance of an average of m or lower if the true one were zero."""
    if se == 0:
        return 0.0 if m < 0 else 1.0
    return 0.5 * math.erfc(-m / se / math.sqrt(2)) if math.isfinite(se) else 0.5


def learn(trades: list[dict], now: datetime, half_life_days: float, in_force: dict[str, str] | None = None) -> list[Group]:
    """Every group with its record and what it calls for. `in_force`: approved changes by rule_key; one of those stays
    until its group stops losing, so a change is not proposed and withdrawn over and over."""
    in_force = in_force or {}
    if not trades:
        return []
    r = np.array([t["r"] for t in trades], dtype=float)
    age = np.array([(now - t["opened"]).total_seconds() / 86400 for t in trades]).clip(min=0)
    w = 0.5 ** (age / half_life_days)
    day = np.array([t["opened"].astimezone(insights.WAT).date().toordinal() for t in trades])
    strategies = np.array([t["strategy"] for t in trades], dtype=object)
    found: list[tuple[Group, np.ndarray]] = []
    for s in sorted(set(strategies)):
        mine = strategies == s
        for trait in TRAITS:
            col = np.array([t[trait] if trait != "all" else "" for t in trades], dtype=object)
            for v in sorted({x for x in col[mine] if x is not None}):
                mask = mine & (col == v)
                m, se, days = _measure(r[mask], w[mask], day[mask])
                p = _p_below(m, se)
                found.append((Group(s, trait, v, int(mask.sum()), days, round(float((r[mask] > 0).mean()), 3), round(m, 3),
                                    p, 1 - p), mask))

    ready = [(g, mask) for g, mask in found if g.trades >= MIN_TRADES and g.days >= MIN_DAYS]
    for (g, _), q in zip(ready, insights._adjust([g.p_loss for g, _ in ready])):
        if g.avg_r >= 0:
            continue
        g.learned = SKIP if q <= Q_SKIP else HALF if g.p_loss <= P_HALF else None
        now_on = in_force.get(g.key)
        if STRENGTH[now_on] > STRENGTH[g.learned]:
            g.learned = now_on
    for g, _ in found:      # too few trades to judge again: leave an approved change alone
        if g.key in in_force and (g.trades < MIN_TRADES or g.days < MIN_DAYS):
            g.learned = in_force[g.key]

    # One loss should lead to one suggestion. Within a strategy, take the clearest group first and drop another that only
    # repeats it; the strategy as a whole is suggested only if it still loses without the groups already taken.
    for s in sorted(set(strategies)):
        gone = np.zeros(len(r), dtype=bool)
        part = [(g, m) for g, m in found if g.strategy == s and g.trait != "all" and g.learned]
        for g, mask in sorted(part, key=lambda x: (x[0].key not in in_force, x[0].p_loss)):
            left = mask & ~gone
            if g.key not in in_force and (left.sum() < MIN_EXTRA or np.average(r[left], weights=w[left]) >= 0):
                g.learned = None
                continue
            gone |= mask
        whole, mask = next(x for x in found if x[0].strategy == s and x[0].trait == "all")
        if whole.learned and whole.key not in in_force and gone.any():
            left = mask & ~gone
            # With almost nothing outside those groups, one suggestion for the strategy says it better.
            if left.sum() >= MIN_EXTRA and (left.sum() < MIN_TRADES or
                                            _p_below(*_measure(r[left], w[left], day[left])[:2]) > P_HALF):
                whole.learned = None
        if whole.learned:
            for g, _ in part:
                if g.key not in in_force and STRENGTH[g.learned] <= STRENGTH[whole.learned]:
                    g.learned = None
    return [g for g, _ in found]


def strongest(rules: list[tuple[str, str, str, str]], strategy: str | None, condition: str | None,
              session: str | None, **more: str | None) -> tuple[str, str, str] | None:
    """The strongest change that covers a trade, as (action, trait, value). rules: (strategy, trait, value, action)."""
    have = {"all": "", "condition": condition, "session": session, **more}
    hits = [(a, t, v) for s, t, v, a in rules if s in (strategy, EVERY) and have.get(t) == v]
    return max(hits, key=lambda h: STRENGTH[h[0]], default=None)


# ------------------------------------------------------------------ would it have helped?
def replay(trades: list[dict], half_life_days: float) -> dict:
    """Past trades again, week by week, applying what had been learned by the start of each week."""
    trades = sorted(trades, key=lambda t: t["opened"])
    out = {"trades": len(trades), "needed": max(MIN_REPLAY - len(trades), 0)}
    if out["needed"]:
        return out
    size = np.ones(len(trades))
    rules: dict[str, tuple[str, str, str, str]] = {}
    start, i = trades[0]["opened"], 0
    while i < len(trades):
        known = [t for t in trades[:i] if t["closed"] <= start]
        groups = learn(known, start, half_life_days, {k: v[3] for k, v in rules.items()})
        rules = {g.key: (g.strategy, g.trait, g.value, g.learned) for g in groups if g.learned}
        end = start + timedelta(days=7)
        while i < len(trades) and trades[i]["opened"] < end:
            t = trades[i]
            hit = strongest(list(rules.values()), t["strategy"], t["condition"], t["session"])
            size[i] = SIZE[hit[0] if hit else None]
            i += 1
        start = end
    r = np.array([t["r"] for t in trades], dtype=float)
    day = np.array([t["opened"].astimezone(insights.WAT).date().toordinal() for t in trades])

    def result(sz: np.ndarray) -> dict:
        curve = np.concatenate([[0.0], np.cumsum(sz * r)])
        taken = sz > 0
        return {"trades": int(taken.sum()), "win_rate": round(float((r[taken] > 0).mean()), 3) if taken.any() else None,
                "avg_r": round(float((sz * r).sum() / sz.sum()), 3) if taken.any() else None,
                "total_r": round(float((sz * r).sum()), 2),
                "worst_fall_r": round(float((np.maximum.accumulate(curve) - curve).max()), 2)}

    gain = (size - 1) * r
    changed = size < 1
    verdict = "none"
    if changed.any():
        # Judged on the trades it changed: did they lose more than chance explains, by days?
        m, se, days = _measure(r[changed], 1 - size[changed], day[changed])
        p = _p_below(m, se)
        verdict = "unclear" if days < MIN_DAYS or P_HALF / 2 < p < 1 - P_HALF / 2 else "helped" if m < 0 else "hurt"
    return out | {"from": trades[0]["opened"], "to": trades[-1]["opened"], "before": result(np.ones(len(r))),
                  "after": result(size), "skipped": int((size == 0).sum()), "halved": int((size == 0.5).sum()),
                  "gain_r": round(float(gain.sum()), 2), "verdict": verdict}


# ------------------------------------------------------------------ suggestions and approvals
def _proposal(active: str | None, learned: str | None) -> str | None:
    """What to ask for, or None. A weaker reading never loosens an approved change by itself: `learn` keeps it."""
    return None if active == learned else learned or LIFT


def _turned_down(row, want: str | None) -> bool:
    """Whether you already said no to this, or to more than this."""
    if want is None or row.dismissed is None or LIFT in (want, row.dismissed):
        return want is not None and want == row.dismissed
    return STRENGTH[want] <= STRENGTH[row.dismissed]


def refresh(sf, now: datetime | None = None) -> list[dict]:
    """Learn from the trades closed so far and update the suggestions. Returns suggestions not announced lately.
    Changes in force are never touched here."""
    now = now or datetime.now(timezone.utc)
    cfg = load_settings(sf)
    data = collect(sf, cfg)
    groups = learn(data["trades"], now, cfg.half_life_days, in_force(sf, every=False))
    return record(sf, groups, now, every=False)


def in_force(sf, every: bool) -> dict[str, str]:
    """Approved changes by key: those for every strategy, or those for single strategies."""
    with sf() as db:
        return {r.key: r.active for r in db.scalars(select(LearnedRule).where(LearnedRule.active.is_not(None)))
                if (r.strategy == EVERY) == every}


def record(sf, groups: list[Group], now: datetime, every: bool) -> list[dict]:
    """Save what `groups` call for as suggestions; returns those not announced lately. `every`: see in_force."""
    news = []
    with sf() as db:
        rows = {r.key: r for r in db.scalars(select(LearnedRule)) if (r.strategy == EVERY) == every}
        seen = set()
        for g in groups:
            seen.add(g.key)
            row = rows.get(g.key)
            if row is None:
                if not g.learned:
                    continue
                row = LearnedRule(key=g.key, strategy=g.strategy, trait=g.trait, value=g.value)
                db.add(row)
            row.stats, row.updated_at = asdict(g), now
            want = _proposal(row.active, g.learned)
            if _turned_down(row, want) and g.trades < MORE_EVIDENCE * (row.dismissed_trades or 0):
                want = None
            row.proposed = want
            told = row.notified_at.replace(tzinfo=timezone.utc) if row.notified_at and row.notified_at.tzinfo is None \
                else row.notified_at
            if want and not (row.notified == want and told and now - told < timedelta(days=REMIND_DAYS)):
                row.notified, row.notified_at = want, now
                news.append({"key": g.key, "action": want, "text": describe(g.strategy, g.trait, g.value, want),
                             "stats": asdict(g)})
        for key, row in rows.items():
            if key not in seen:             # its trades are gone (another backtest chosen): nothing to base an idea on
                row.proposed = None
        db.commit()
    return news


def describe(strategy: str, trait: str, value: str, action: str) -> str:
    name, place = "every strategy" if strategy == EVERY else strategy_label(strategy), where(trait, value)
    return {SKIP: f"Skip {name} {place}", HALF: f"Trade {name} at half size {place}",
            LIFT: f"Trade {name} normally again {place}"}[action]


class Outdated(ValueError):
    """The suggestion changed after it was shown."""


def decide(sf, rule_id: int, decision: str, action: str | None = None, now: datetime | None = None) -> str:
    """Your answer: approve (the `action` you were shown), dismiss, remove a change in force, or reconsider a dismissed
    one. Returns what was done, for the audit log."""
    now = now or datetime.now(timezone.utc)
    with sf() as db:
        r = db.get(LearnedRule, rule_id)
        if r is None:
            raise LookupError("No such suggestion.")
        trades = (r.stats or {}).get("trades", 0)
        if decision in ("approve", "dismiss"):
            if r.proposed is None or r.proposed != action:
                raise Outdated("This suggestion has changed since the page was loaded. Check it again.")
            text = describe(r.strategy, r.trait, r.value, action)
            if decision == "approve":
                r.active = None if action == LIFT else action
                r.dismissed = r.dismissed_trades = None
            else:
                r.dismissed, r.dismissed_trades = action, trades
            r.proposed = None
        elif decision == "remove":
            if not r.active:
                raise Outdated("This change is not in force any more.")
            text = describe(r.strategy, r.trait, r.value, r.active)
            r.dismissed, r.dismissed_trades, r.active, r.proposed = r.active, trades, None, None
        else:
            if not r.dismissed:
                raise Outdated("This suggestion was not dismissed.")
            text = describe(r.strategy, r.trait, r.value, r.dismissed)
            r.dismissed = r.dismissed_trades = None
        r.decided_at = now
        db.commit()
    return {"approve": "approved", "dismiss": "dismissed", "remove": "removed", "reconsider": "reopened"}[decision] + f": {text}"


def check(sf, strategy: str | None, condition: str | None, session: str | None,
          **more: str | None) -> tuple[str, str] | None:
    """(skip or half, why) from the changes you approved, for a trade about to be placed; None = trade as usual."""
    with sf() as db:
        rules = [(r.strategy, r.trait, r.value, r.active)
                 for r in db.scalars(select(LearnedRule).where(LearnedRule.active.is_not(None)))]
    hit = strongest(rules, strategy, condition, session, **more)
    if not hit:
        return None
    whose = strategy if any(r == (strategy, hit[1], hit[2], hit[0]) for r in rules) else EVERY
    return hit[0], describe(whose, hit[1], hit[2], hit[0])


def rename_strategy(sf, old: str, new: str) -> None:
    """Keep approved changes when a custom strategy is renamed."""
    with sf() as db:
        for r in db.scalars(select(LearnedRule).where(LearnedRule.strategy == old)).all():
            key = rule_key(new, r.trait, r.value)
            if db.scalar(select(LearnedRule.id).where(LearnedRule.key == key)) is None:
                r.strategy, r.key = new, key
        db.commit()
