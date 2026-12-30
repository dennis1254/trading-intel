"""A strategy made from your own trades, for the pairs you trade by hand.

It is made only when your trades have an edge: a profit that chance would rarely give, over enough trades and days, that
is still there when the entries are held to a fixed stop and target. (If only your exits earn the money, rules for the
entry would not capture it.)

What your entries have in common is read from a fixed list of conditions the strategy engine already knows. A condition
is kept when it is true at most of your entries and clearly less often at other times on the same pairs. The result is an
ordinary custom strategy: you can read it, edit it, backtest it and delete it. It is saved switched OFF. It publishes and
trades nothing until it has been backtested and you have approved it. Rules copy the pattern in your entries, not your
judgment, so the backtest matters more than the record it was made from.
"""
from __future__ import annotations

import logging
from collections import Counter
from datetime import datetime, timezone

import numpy as np
from sqlalchemy import select

from ..db.models import BacktestRun, CacheEntry, CustomStrategyRow
from ..instruments import CORE_SYMBOLS
from . import adaptive, insights
from .strategies import CUSTOM_PREFIX, CustomStrategy, check

log = logging.getLogger(__name__)
KEY = "manual.strategy"
NAME = "My manual edge"
TARGETS_R = (1.0, 1.5, 2.0, 2.5, 3.0)
P_EDGE = 0.05
MIN_SHARE = 0.65        # a condition must hold at this share of your entries
MIN_LIFT = 0.15         # and at this much less of the other times looked at
MIN_COVER = 0.4         # all conditions together must still describe this share of your entries
MAX_CONDITIONS = 4
MORE_TRADES = 1.25      # a draft is made again once there are this many times the trades


def _both(**kw) -> list[dict]:
    return [kw]


def _rsi(tf: str, buy: tuple[str, float]) -> list[dict]:
    """The same RSI rule for buys and, mirrored around 50, for sells."""
    op, v = buy
    return [{"type": "indicator", "tf": tf, "name": "rsi", "op": op, "value": v, "side": "buy"},
            {"type": "indicator", "tf": tf, "name": "rsi", "op": ">" if op == "<" else "<", "value": 100 - v, "side": "sell"}]


# id: (family, words, conditions in the custom-strategy format). At most one of a family is used.
FACTS: dict[str, tuple[str, str, list[dict]]] = {
    **{f"trend_{tf}_{how}": (f"trend_{tf}", f"{tf} structure {how} the trade", _both(type="trend", tf=tf, **{"is": how}))
       for tf in ("D1", "H4", "H1") for how in ("with", "against")},
    **{f"ema_{tf}": (f"trend_{tf}", f"{tf} moving averages with the trade", _both(type="ema_stack", tf=tf, **{"is": "with"}))
       for tf in ("H4", "H1")},
    **{f"side_{how}": ("side", f"H1 price {'beyond' if how == 'with' else 'still behind'} its 50 EMA",
                       _both(type="price_vs_ema", tf="H1", ema=50, **{"is": how})) for how in ("with", "against")},
    "rsi_pullback": ("rsi", "H1 RSI pulled back (under 45 for buys, over 55 for sells)", _rsi("H1", ("<", 45))),
    "rsi_extreme": ("rsi", "H1 RSI stretched (under 35 for buys, over 65 for sells)", _rsi("H1", ("<", 35))),
    "rsi_momentum": ("rsi", "H1 RSI with the trade (over 55 for buys, under 45 for sells)", _rsi("H1", (">", 55))),
    **{f"{kind.lower()}_{tf}": (f"event_{tf}", f"{word} on {tf} in the last {n} candles",
                               _both(type="event", tf=tf, kind=kind, within_bars=n, **{"is": "with"}))
       for tf, n in (("M15", 8), ("H1", 6))
       for kind, word in (("BOS", "Break of structure"), ("CHOCH", "Change of character"), ("SWEEP", "Liquidity sweep"))},
    **{f"zone_{tf}": ("zone", f"Price inside a {tf} zone", _both(type="in_zone", tf=tf, zone="any", **{"is": "with"}))
       for tf in ("H4", "H1", "M15")},
    **{f"impulse_{how}": ("impulse", f"A large M15 candle {how} the trade in the last hour",
                          _both(type="impulse", tf="M15", min_atr=1.5, within_bars=4, **{"is": how})) for how in ("with", "against")},
    "strong_trend": ("adx", "H1 ADX 25 or more", _both(type="indicator", tf="H1", name="adx", op=">=", value=25)),
    "quiet": ("adx", "H1 ADX under 20", _both(type="indicator", tf="H1", name="adx", op="<", value=20)),
}
_PARSED: dict[str, list] = {}


def _parsed(key: str) -> list:
    if not _PARSED:
        shell = {"name": "facts", "entry": {"type": "market"}, "stop": {"type": "atr"}}
        for k, (_, _, conds) in FACTS.items():
            _PARSED[k] = CustomStrategy.model_validate(shell | {"conditions": conds}).conditions
    return _PARSED[key]


def facts_at(ctx, frames, direction: str) -> list[str]:
    """Which conditions held, judged by the strategy engine's own check."""
    return [k for k in FACTS if all(check(c, ctx, frames, direction)[0] for c in _parsed(k))]


# ------------------------------------------------------------------ is there an edge, and what is it?
def _p_gain(trades: list[dict]) -> tuple[float, int]:
    r = np.array([t["r"] for t in trades], dtype=float)
    day = np.array([t["opened"].astimezone(insights.WAT).date().toordinal() for t in trades])
    m, se, days = adaptive._measure(r, np.ones(len(r)), day)
    return 1 - adaptive._p_below(m, se), days


def held(t: dict, target: float) -> float | None:
    """The entry held to its first stop or `target` R, after typical costs."""
    f = t.get("free")
    if not f:
        return None
    return (target if f["best"] >= target else -1.0 if f["stopped"] else f["last"]) - t["cost"]


def _sessions(trades: list[dict]) -> list[str]:
    """The sessions that hold most of your trades; empty when you trade around the clock."""
    count, total, out = Counter(t["session"] for t in trades), len(trades), []
    got = 0
    for label, n in count.most_common():
        if got >= 0.8 * total:
            break
        got += n
        out += [label] if label in ("London/New York", "Off-session") else label.split(" + ")
    out = list(dict.fromkeys(out))
    return [] if len(out) > 3 else out


def _pattern(trades: list[dict]) -> tuple[list[str], float]:
    """(conditions, share of the entries they all hold at)."""
    n = len(trades)
    usual = [set(u) for t in trades for u in t["usual"]]
    if not usual:
        return [], 0.0
    mine = [set(t["facts"]) for t in trades]
    found = []
    for k, (family, _, _) in FACTS.items():
        share, base = sum(k in f for f in mine) / n, sum(k in f for f in usual) / len(usual)
        if share >= MIN_SHARE and share - base >= MIN_LIFT:
            found.append((share - base, family, k))
    kept, families = [], set()
    for _, family, k in sorted(found, reverse=True):
        if family in families or len(kept) == MAX_CONDITIONS:
            continue
        if sum(all(x in f for x in [*kept, k]) for f in mine) / n >= MIN_COVER:
            kept.append(k)
            families.add(family)
    return kept, sum(all(x in f for x in kept) for f in mine) / n if kept else 0.0


def propose(closed: list[dict]) -> dict:
    """{"status", ...}: few | no_edge | exits_only | no_pattern | ready (with "definition")."""
    trades = [t for t in closed if t["facts"] is not None and t["settled"] and t["stop_atr"] and t["symbol"] in CORE_SYMBOLS]
    out: dict = {"status": "few", "trades": len(trades), "needed": max(insights.MIN_TRADES - len(trades), 0)}
    if out["needed"]:
        return out
    p, days = _p_gain(trades)
    out |= {"record": insights._stats([t["r"] for t in trades]), "days": days}
    if days < adaptive.MIN_DAYS:
        return out
    if out["record"]["avg_r"] <= 0 or p > P_EDGE:
        return out | {"status": "no_edge"}
    # Only the pairs you trade by hand, without one that has clearly not worked for you.
    pairs, left_out = [], []
    for s in sorted({t["symbol"] for t in trades}):
        rs = [t["r"] for t in trades if t["symbol"] == s]
        (left_out if len(rs) >= insights.MIN_GROUP and sum(rs) < 0 else pairs).append(s)
    trades = [t for t in trades if t["symbol"] in pairs]
    tests = {x: float(np.mean([held(t, x) for t in trades])) for x in TARGETS_R}
    target = max(tests, key=lambda x: tests[x])
    out |= {"symbols": pairs, "left_out": left_out, "target": target, "held_avg_r": round(tests[target], 3)}
    if tests[target] <= 0:
        return out | {"status": "exits_only"}
    kept, cover = _pattern(trades)
    fits = [t for t in trades if all(k in t["facts"] for k in kept)]
    if not kept or np.mean([held(t, target) for t in fits]) <= 0:
        return out | {"status": "no_pattern"}

    conditions = [c for k in kept for c in FACTS[k][2]]
    words = [FACTS[k][1] for k in kept]
    hours = _sessions(trades)
    if hours:
        conditions.append({"type": "session", "in": hours})
        words.append("Session: " + ", ".join(hours))
    buys = sum(t["direction"] == "BUY" for t in trades) / len(trades)
    side = "buy" if buys >= 0.9 else "sell" if buys <= 0.1 else "both"
    # Where you did place a stop; otherwise the distance your risk was estimated with.
    real = [t["stop_atr"] for t in trades if t["stop_source"] != "assumed"] or [t["stop_atr"] for t in trades]
    stop = round(min(max(float(np.median(real)), 0.5), 5.0), 1)
    definition = CustomStrategy.model_validate({
        "name": NAME, "description": f"Made from {len(trades)} trades you opened by hand.", "symbols": pairs,
        "direction": side, "entry_timeframe": "H1", "conditions": conditions, "entry": {"type": "market"},
        "stop": {"type": "atr", "multiple": stop}, "targets": {"type": "fixed_rr", "rr": target}, "expiry_hours": 4,
        "follow_exits": True}).model_dump(by_alias=True)
    return out | {"status": "ready", "definition": definition, "words": words, "cover": round(cover, 3), "stop_atr": stop,
                  "direction": side}


# ------------------------------------------------------------------ the saved draft
def load(sf) -> dict:
    with sf() as db:
        row = db.get(CacheEntry, KEY)
        return dict(row.value) if row and row.value else {}


def save(sf, value: dict) -> None:
    with sf() as db:
        db.merge(CacheEntry(key=KEY, value=value, updated_at=datetime.now(timezone.utc)))
        db.commit()


def refresh(sf, closed: list[dict], now: datetime) -> list[dict]:
    """Make the strategy when there is an edge, and make a draft again when there is much more to go on. A strategy you
    approved, switched on or edited is left alone, and one you deleted is not brought back on the same evidence."""
    had, got = load(sf), propose(closed)
    old = had.get("made") or {}
    if got["status"] != "ready" or (old and got["trades"] < MORE_TRADES * old["trades"]):
        save(sf, had | {"now": {k: v for k, v in got.items() if k != "definition"}})
        return []
    with sf() as db:
        row = db.get(CustomStrategyRow, had["id"]) if had.get("id") else None
        if row is not None and (row.enabled or had.get("approved_at") or row.definition != had.get("definition")):
            db.commit()
            save(sf, had | {"now": {k: v for k, v in got.items() if k != "definition"}})
            return []
        same = row is not None and {k: v for k, v in row.definition.items() if k != "description"} == \
            {k: v for k, v in got["definition"].items() if k not in ("description", "name")} | {"name": row.name}
        if row is None:
            names, name, n = set(db.scalars(select(CustomStrategyRow.name))), NAME, 1
            while name in names:
                n += 1
                name = f"{NAME} ({n})"
            row = CustomStrategyRow(name=name, enabled=False)
            db.add(row)
        definition = got["definition"] | {"name": row.name}
        row.definition = definition
        db.commit()
        sid = row.id
    made = {k: v for k, v in got.items() if k != "definition"}
    save(sf, {"id": sid, "definition": definition, "made": made, "now": made, "made_at": now.isoformat(),
              "run": had.get("run") if same else None})
    if same:
        return []
    r = got["record"]
    return [{"key": KEY, "action": "strategy", "text": f"A strategy made from your own trades, \"{definition['name']}\", for "
             f"{', '.join(got['symbols'])}. It is switched off until you have backtested and approved it",
             "stats": {"trades": r["trades"], "avg_r": r["avg_r"]}}]


def status(sf) -> dict:
    """The strategy as it stands, with its backtest, for the page."""
    had = load(sf)
    out = {k: had.get(k) for k in ("id", "made", "now", "made_at", "approved_at")} | {"name": None, "enabled": False,
                                                                                    "edited": False, "backtest": None}
    with sf() as db:
        row = db.get(CustomStrategyRow, had["id"]) if had.get("id") else None
        if row is None:
            return out | {"id": None}
        out |= {"name": row.name, "enabled": row.enabled, "edited": row.definition != had.get("definition")}
        run = db.get(BacktestRun, had["run"]["id"]) if had.get("run") else None
        # A backtest speaks for the strategy only as it was when it ran.
        if run is not None and had["run"]["definition"] == row.definition:
            s = (run.summary or {}).get("published") or {}
            out["backtest"] = {"id": run.id, "status": run.status, "trades": s.get("triggered", s.get("trades")),
                               "win_rate": s.get("win_rate"), "avg_r": s.get("expectancy_r"), "total_r": s.get("total_r"),
                               "start": run.config.get("start"), "end": run.config.get("end"), "simulated": run.simulated}
    return out


def approve(sf, executor, now: datetime | None = None) -> str:
    """Switch the strategy on and let auto-trading use it on its pairs. Needs a finished backtest of it as it is now."""
    st = status(sf)
    if st["id"] is None:
        raise LookupError("There is no strategy made from your trades.")
    b = st["backtest"]
    if b is None or b["status"] != "ok" or b["simulated"]:
        raise ValueError("Backtest it first: approving needs a finished backtest of the strategy as it is now.")
    had = load(sf)
    with sf() as db:
        row = db.get(CustomStrategyRow, st["id"])
        row.enabled = True
        name, symbols = row.name, list(row.definition.get("symbols") or [])
        db.commit()
    key, cfg = CUSTOM_PREFIX + name, executor.settings()
    changes = {}
    if not cfg.all_strategies and key not in cfg.strategies:
        changes["strategies"] = [*cfg.strategies, key]
    own = {s: [*ks, key] if s in symbols and key not in ks else ks for s, ks in cfg.pair_strategies.items()}
    if own != cfg.pair_strategies:
        changes["pair_strategies"] = own
    if changes:
        executor.update_settings(changes)
    save(sf, had | {"approved_at": (now or datetime.now(timezone.utc)).isoformat()})
    executor.audit("learning", f"you approved the strategy made from your trades: {name} is switched on for {', '.join(symbols)}")
    out = [s for s in symbols if not cfg.symbol_allowed(s)]
    return f"{name} is switched on." + (f" Auto-trading still leaves out {', '.join(out)}: tick them under Auto-trading, "
                                        "Settings." if out else "")
