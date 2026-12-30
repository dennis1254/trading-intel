"""Why trades won or lost, and which changes would have improved the results.

Everything here is computed from recorded trades: no AI, no API key, and nothing is changed for you.

Two separate questions, answered differently:
  * What happened in one trade (`explain`): read from its recorded path, i.e. the best and worst price it
    reached (MFE / MAE, in R), the exit and the costs. The conditions listed beside it (score components,
    warnings, how similar trades did) are associations. They do not prove what caused one result.
  * What to change (`suggest`): each idea is replayed over all the trades ("without the Asian session...").
    It is offered only if the trades it removes lost money, did worse than the rest in both the earlier and
    the later half, and the gap is larger than chance usually produces. The number of ideas checked is
    reported and allowed for (Benjamini-Hochberg), because some always look good by luck.

A higher win rate can still lose money (small wins, full-size losses). So average R decides, and ideas that
raise the win rate while lowering average R are listed separately, as ones to avoid.
"""
from __future__ import annotations

import math
from collections import Counter
from datetime import datetime, timezone
from typing import Callable
from zoneinfo import ZoneInfo

import numpy as np

from ..instruments import INSTRUMENTS
from . import sessions
from .setups import SCORE_WEIGHTS, stretched_against

WAT = ZoneInfo("Africa/Lagos")
MIN_TRADES = 30          # below this no suggestion is made
MIN_GROUP = 10           # fewest trades an idea may remove, or keep
MIN_HALF = 3             # fewest of those trades in each half of the history
MIN_WALK_FORWARD = 60
P_POSSIBLE = 0.05        # chance of a gap this large if the condition made no difference
Q_STRONG = 0.05          # the same after allowing for how many ideas were checked
EARLY_R, GAVE_BACK_R = 0.3, 1.0
TARGETS_R = (0.5, 1.0, 1.5)
SCORE_STEPS = (78, 80, 82, 85, 88, 90)
MAX_FILTERS = 5

COMPONENTS = {
    "htf_alignment": ("agreement with the higher timeframes", "Higher timeframes agreed with the trade"),
    "structure": ("market structure", "Market structure was clear"),
    "sr_liquidity": ("support, resistance and liquidity", "The entry was at a strong level"),
    "entry_confirmation": ("entry confirmation", "The entry was well confirmed"),
    "risk_reward": ("risk to reward", "The planned reward was large for the risk"),
    "momentum_volatility": ("momentum and volatility", "Momentum supported the trade"),
    "fundamental_news": ("news and fundamentals", "News and fundamentals supported the trade"),
}

LOSS_CAUSES = {
    "never_worked": ("Went against the entry almost at once",
                     "The direction or the timing was wrong from the start. A different exit would not have helped; "
                     "avoiding weak conditions might."),
    "faded": ("Moved your way a little, then hit the stop",
              "The idea started to work but had no follow-through."),
    "gave_back": ("Was at least 1R in profit, then lost",
                  "The entry worked at first and the exit gave it back. An earlier target or a break-even stop is what to test."),
    "time_exit": ("Closed on time while losing", "The trade had not worked by the time it had to be closed."),
    "direction_exit": ("Closed early on a change of direction",
                       "Auto-trading closed it when structure turned against the trade, before the stop was hit."),
    "costs": ("Broke even, then costs made it a loss",
              "The price move itself ended level or slightly ahead. Spread, slippage and commission were the loss."),
    "stop": ("Hit the stop-loss", "No price path is recorded for this trade, so how close it came to working is unknown."),
    "by_hand": ("You closed it at a loss", "You got out before the stop. Compare it with what holding to the plan would have made."),
    "other": ("Closed at a loss", "It was closed before the full stop distance, by hand or by another rule."),
}
WIN_CAUSES = {
    "all_targets": ("Reached every target", "The move ran the full planned distance."),
    "partial": ("Took profit, then the rest closed at break-even or better",
                "The first target did its job. The remainder did not reach the last one."),
    "time_exit": ("Closed on time while in profit", "It was ahead when it had to be closed, without reaching the last target."),
    "direction_exit": ("Closed in profit on a change of direction", "Auto-trading protected the gain when structure turned."),
    "by_hand": ("You closed it in profit", "You took the gain before the target. Compare it with what holding to the plan would have made."),
    "moved_stop": ("Closed in profit by a stop you had moved", "The moved stop protected the gain."),
    "target": ("Closed in profit", "It reached its take-profit or was closed while ahead."),
}
FLAT = ("Closed at break-even", "It neither made nor lost money.")


# ------------------------------------------------------------------ one common shape for every kind of trade
def _aware(d: datetime | str | None) -> datetime | None:
    if isinstance(d, str):
        d = datetime.fromisoformat(d)
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


def _category(symbol: str) -> str:
    inst = INSTRUMENTS.get(symbol)
    return inst.category.value if inst else "other"


def _planned_r(entry: float, stop: float, targets: list[float]) -> list[float]:
    risk = abs(entry - stop)
    return [round(abs(t - entry) / risk, 3) for t in targets] if risk else []


def _setup_fields(payload: dict | None, breakdown: dict | None) -> dict:
    p = payload or {}
    return {"breakdown": breakdown or {}, "warnings": list(p.get("warnings") or []), "rsi_state": p.get("rsi_state"),
            "condition": p.get("market_condition")}


def from_signal(s) -> dict | None:
    """A closed theoretical signal. None while it has no result."""
    if s.outcome_r is None:
        return None
    return {"id": s.id, "signal_id": s.id, "source": "signals", "symbol": s.symbol, "category": _category(s.symbol),
            "strategy": s.setup_type, "direction": s.direction, "session": s.session, "score": s.score,
            "timeframe": s.entry_timeframe, "opened": _aware(s.created_at), "filled": _aware(s.triggered_at),
            "closed": _aware(s.closed_at), "r": s.outcome_r, "gross_r": s.outcome_r, "cost_r": 0.0, "mfe": s.mfe,
            "mae": s.mae, "planned_r": _planned_r(s.entry, s.stop, [s.tp1, s.tp2, s.tp3]), "tracked": True,
            "reason": s.outcome_reason or "", **_setup_fields(s.payload, s.score_breakdown)}


def from_backtest(t: dict) -> dict | None:
    """A finished backtest trade. One still open when the data ended has no result to explain."""
    if not t.get("triggered") or t.get("status") == "open_at_end":
        return None
    return {"id": f"{t['symbol']}|{t['time']}", "signal_id": None, "source": "backtest", "symbol": t["symbol"],
            "category": _category(t["symbol"]), "strategy": t["setup_type"], "direction": t["direction"],
            "session": t["session"], "score": t["score"], "timeframe": t["entry_tf"], "opened": _aware(t["time"]),
            "filled": _aware(t.get("filled")), "closed": _aware(t.get("closed")), "r": t["net_r"],
            "gross_r": t["gross_r"], "cost_r": t["cost_r"], "mfe": t["mfe"], "mae": t["mae"],
            "planned_r": _planned_r(t["entry"], t["stop"], t["targets"]), "tracked": True, "reason": t["reason"],
            **_setup_fields({"market_condition": t.get("market_condition")}, t.get("breakdown"))}


def from_order(t, sig, r: float | None, *, source: str, opened, reason: str | None) -> dict | None:
    """A real order: auto-traded, or logged by hand. Its own price path is not recorded, only its result; the
    linked signal's theoretical result is kept for comparison."""
    if r is None:
        return None
    at = _aware(opened)
    return {"id": t.id, "signal_id": sig.id if sig else None, "source": source, "symbol": t.symbol,
            "category": _category(t.symbol), "strategy": sig.setup_type if sig else "No signal linked",
            "direction": t.direction, "session": sig.session if sig else sessions.session_label(at),
            "score": sig.score if sig else None, "timeframe": sig.entry_timeframe if sig else None, "opened": at,
            "filled": at, "closed": _aware(t.closed_at), "r": r, "gross_r": None, "cost_r": None, "mfe": None, "mae": None,
            "planned_r": [], "tracked": False, "reason": reason or "",
            "signal_r": sig.outcome_r if sig else None,
            **_setup_fields(sig.payload if sig else None, sig.score_breakdown if sig else None)}


# ------------------------------------------------------------------ one trade
_STOPS = ("Stop-loss hit.", "Stopped at break-even.", "Stopped at break-even after TP1.", "Stop-loss hit after TP1.")


def _tp1_hit(t: dict) -> bool:
    """Whether TP1 was banked. A stop is counted before a target inside one candle, so MFE alone can overstate it."""
    if not t["tracked"] or not t["planned_r"]:
        return False
    return t["mfe"] >= t["planned_r"][0] - 1e-3 and t["reason"] not in _STOPS[:2]


def cause(t: dict) -> str:
    """Key into LOSS_CAUSES / WIN_CAUSES, or "flat"."""
    why = t["reason"].lower()
    if t["r"] == 0:
        return "flat"
    if t["source"] == "manual":
        how = t["how"]
        if t["r"] > 0:
            return "target" if how == "target" else "moved_stop" if how == "stop" else "by_hand"
        if how == "hand":
            return "by_hand"
        if t["mfe"] is None:
            return "stop"
        return "never_worked" if t["mfe"] < EARLY_R else "gave_back" if t["mfe"] >= GAVE_BACK_R else "faded"
    direction_exit = "choch" in why
    if t["r"] > 0:
        if direction_exit:
            return "direction_exit"
        if not t["tracked"]:
            return "time_exit" if "end of the trading day" in why or "time" in why.split() else "target"
        if t["reason"] == "All targets reached.":
            return "all_targets"
        return "partial" if t["reason"] in _STOPS[2:] else "time_exit"
    if direction_exit:
        return "direction_exit"
    if not t["tracked"]:
        if "stop-loss" in why:
            return "costs" if "breakeven" in why else "stop"
        if not why and t["r"] <= -0.95:      # a journal entry has no exit reason: a full 1R loss is the stop
            return "stop"
        return "time_exit" if "end of the trading day" in why or "time" in why.split() else "other"
    if t["gross_r"] >= 0:
        return "costs"
    if t["reason"] not in _STOPS:
        return "time_exit"
    return "never_worked" if t["mfe"] < EARLY_R else "gave_back" if t["mfe"] >= GAVE_BACK_R else "faded"


def _stretched(t: dict) -> bool:
    return stretched_against(t["direction"], t["rsi_state"]) or (t["breakdown"].get("overbought_oversold") or 0) < 0


def _hours(t: dict) -> str | None:
    a, b = t["filled"] or t["opened"], t["closed"]
    if not a or not b or b < a:
        return None
    m = round((b - a).total_seconds() / 60)
    return f"{m} minutes" if m < 90 else f"{m / 60:.0f} hours" if m < 48 * 60 else f"{m / 1440:.0f} days"


def _path(t: dict) -> list[str]:
    """What price did, in plain sentences."""
    out = []
    if t["tracked"]:
        first = t["planned_r"][0] if t["planned_r"] else None
        best = f"The best it reached was +{max(t['mfe'], 0):.2f}R"
        if first is not None:
            best += f"; the first target was at +{first:.2f}R"
        out.append(best + ".")
        if t["r"] > 0:
            out.append("It never went against the entry." if t["mae"] >= 0 else
                       f"The furthest it went against the entry was {t['mae']:.2f}R, out of the 1R risked.")
        if t["cost_r"] and t["cost_r"] >= 0.1:
            out.append(f"Spread, slippage and commission took {t['cost_r']:.2f}R.")
    held = _hours(t)
    if held:
        out.append(f"It was open for {held}.")
    if t.get("signal_r") is not None:
        out.append(f"The same signal, tracked to its own targets and stop, ended at {t['signal_r']:+.2f}R; "
                   f"this order made {t['r']:+.2f}R.")
    if t["reason"]:
        out.append(f"Exit: {t['reason'].rstrip('.')}.")
    return out


def _conditions(t: dict) -> tuple[list[str], list[str]]:
    good, bad = [], []
    for key, (name, positive) in COMPONENTS.items():
        pts, weight = t["breakdown"].get(key), SCORE_WEIGHTS[key]
        if pts is None or (key == "fundamental_news" and t["source"] == "backtest"):   # no news history there
            continue
        if pts <= 0.4 * weight:
            bad.append(f"Weak on {name}: {pts:g} of {weight} points")
        elif pts >= 0.85 * weight:
            good.append(f"{positive}: {pts:g} of {weight} points")
    if _stretched(t):
        bad.append(f"Entered late: {'bought when overbought' if t['direction'] == 'BUY' else 'sold when oversold'} on H1 RSI")
    if t["session"] == "Off-session":
        bad.append("Taken outside the main trading sessions")
    if t["condition"] == "ranging":
        bad.append("The market was ranging, not trending")
    elif t["condition"] == "trending":
        good.append("The market was trending")
    bad += [w for w in t["warnings"] if "RSI" not in w]
    return good, bad


TRAITS: dict[str, tuple[str, Callable[[dict], str | None]]] = {
    "strategy_pair": ("Strategy and pair", lambda t: f"{t['strategy']} · {t['symbol']}"),
    "session": ("Session", lambda t: t["session"]),
    "condition": ("Market condition", lambda t: t["condition"]),
    "weekday": ("Weekday", lambda t: t["opened"].astimezone(WAT).strftime("%A")),
}


def _stats(rs) -> dict:
    n = len(rs)
    return {"trades": n, "win_rate": round(sum(1 for r in rs if r > 0) / n, 3) if n else None,
            "avg_r": round(float(np.mean(rs)), 3) if n else None, "total_r": round(float(np.sum(rs)), 2) if n else 0.0}


def _records(trades: list[dict]) -> dict:
    groups: dict = {}
    for t in trades:
        for key, (_, fn) in TRAITS.items():
            v = fn(t)
            if v:
                groups.setdefault((key, v), []).append(t["r"])
    return {k: _stats(v) for k, v in groups.items()}


def explain(t: dict, peers: list[dict] | None = None, records: dict | None = None) -> dict:
    """Why one trade ended the way it did. `peers`: the trades to compare it with (itself included)."""
    key = cause(t)
    label, takeaway = FLAT if key == "flat" else (WIN_CAUSES if t["r"] > 0 else LOSS_CAUSES)[key]
    good, bad = _conditions(t)
    records = records if records is not None else _records(peers or [])
    similar = []
    for trait, (name, fn) in TRAITS.items():
        rec = records.get((trait, fn(t)))
        if rec and rec["trades"] >= 5:
            similar.append({"trait": name, "value": fn(t), **rec})
    return {"id": t["id"], "signal_id": t["signal_id"], "symbol": t["symbol"], "direction": t["direction"],
            "strategy": t["strategy"], "session": t["session"], "score": t["score"], "opened": t["opened"],
            "closed": t["closed"], "r": t["r"],
            "outcome": "won" if t["r"] > 0 else "lost" if t["r"] < 0 else "flat",
            "cause": key, "headline": label, "takeaway": takeaway, "what_happened": _path(t),
            "in_favour": good, "against": bad, "similar": similar}


# ------------------------------------------------------------------ all trades: what to change
def _p_less(group: np.ndarray, everyone: np.ndarray) -> float:
    """Chance that a random pick of this many trades averages as low as `group` (permutation variance)."""
    n, k = len(everyone), len(group)
    sd = everyone.std(ddof=1)
    if sd == 0 or k >= n:
        return 1.0
    z = (everyone.mean() - group.mean()) / (sd * math.sqrt((n - k) / (n * k)))
    return 0.5 * math.erfc(z / math.sqrt(2))


def _p_gain(d: np.ndarray) -> float:
    """Chance of an average gain this large if the change made no difference (paired)."""
    sd = d.std(ddof=1)
    return 1.0 if sd == 0 else 0.5 * math.erfc(d.mean() / sd * math.sqrt(len(d)) / math.sqrt(2))


def _adjust(ps: list[float]) -> list[float]:
    """Benjamini-Hochberg q-values."""
    order = sorted(range(len(ps)), key=lambda i: ps[i], reverse=True)
    q, low = [1.0] * len(ps), 1.0
    for rank, i in enumerate(order):
        low = min(low, ps[i] * len(ps) / (len(ps) - rank))
        q[i] = low
    return q


def _filters(trades: list[dict]) -> list[dict]:
    """Every "stop taking these" idea big enough to judge: {key, title, action, link, drop, mask}."""
    out = []

    def add(key, title, action, link, drop: Callable[[dict], bool]):
        out.append({"key": key, "title": title, "action": action, "link": link, "drop": drop,
                    "mask": np.array([bool(drop(t)) for t in trades])})

    def each(fn, make):
        for v in sorted({fn(t) for t in trades} - {None, ""}):
            add(*make(v), lambda t, v=v: fn(t) == v)

    each(lambda t: t["session"], lambda v: (
        f"session:{v}", "Skip trades outside the main sessions" if v == "Off-session" else f"Skip trades taken during {v}",
        "Auto-trading, trading hours: turn on the session filter and tick only the sessions you want.", "/trading"))
    each(lambda t: t["symbol"], lambda v: (
        f"pair:{v}", f"Stop trading {v}", "Auto-trading, pairs: untick it.", "/trading"))
    each(lambda t: t["strategy"], lambda v: (
        f"strategy:{v}", f"Switch off {v}", "Strategies page: switch it off, or change its settings and backtest it.", "/strategies"))
    each(lambda t: f"{t['strategy']} · {t['symbol']}", lambda v: (
        f"strategy_pair:{v}", f"Stop trading {v}", "Auto-trading, strategies per pair: leave this strategy out for the pair.", "/trading"))
    each(lambda t: t["opened"].astimezone(WAT).strftime("%A"), lambda v: (
        f"weekday:{v}", f"Skip {v}s", "Auto-trading, blackout times: add a weekly blackout for this day.", "/trading"))
    each(lambda t: t["condition"], lambda v: (
        f"condition:{v}", f"Skip {v} markets", "There is no switch for this yet. The market condition is H1 ADX and ATR at entry.", None))
    for step in SCORE_STEPS:
        add(f"score:{step}", f"Only take setups scoring {step} or more",
            "Auto-trading: raise the minimum score.", "/trading",
            lambda t, step=step: t["score"] is not None and t["score"] < step)
    add("stretched", "Skip buying overbought and selling oversold",
        "Auto-trading: turn on “skip overbought buys and oversold sells”.", "/trading", _stretched)
    # Unconfirmed setups score 6 of 15 here and confirmed ones 15, so "under half" means "not confirmed yet".
    add("component:entry_confirmation", "Skip setups still waiting for their entry confirmation",
        "Settings, Trade rules: turn on “Only publish confirmed setups”. It applies to new signals. Auto-trading and "
        "backtests already skip unconfirmed setups, so a backtest cannot test this one.", "/settings",
        lambda t: t["breakdown"].get("entry_confirmation", 15) < SCORE_WEIGHTS["entry_confirmation"] / 2)
    for key, (name, _) in COMPONENTS.items():
        if key == "entry_confirmation":
            continue
        add(f"component:{key}", f"Skip setups that score under half on {name}",
            "There is no switch for this yet. Check the score breakdown on the signal before taking it.", None,
            lambda t, key=key: t["breakdown"].get(key) is not None and t["breakdown"][key] < SCORE_WEIGHTS[key] / 2)
    n = len(trades)
    return [f for f in out if MIN_GROUP <= f["mask"].sum() <= n - MIN_GROUP]


def _halves_agree(r: np.ndarray, mask: np.ndarray) -> bool:
    mid = len(r) // 2
    for part in (slice(0, mid), slice(mid, None)):
        m, x = mask[part], r[part]
        if m.sum() < MIN_HALF or (~m).sum() < MIN_HALF or x[m].mean() >= x[~m].mean():
            return False
    return True


def _pick_filters(r: np.ndarray, filters: list[dict]) -> list[dict]:
    """Best ideas first, dropping any that adds nothing once the better ones are applied."""
    good = [f for f in filters if f["p"] <= P_POSSIBLE and r[f["mask"]].mean() < 0 and _halves_agree(r, f["mask"])]
    good.sort(key=lambda f: (f["q"] > Q_STRONG, r[f["mask"]].sum()))
    kept, gone = [], np.zeros(len(r), dtype=bool)
    for f in good:
        extra = f["mask"] & ~gone
        left = ~(gone | f["mask"])
        if extra.sum() < MIN_GROUP or left.sum() < MIN_GROUP or r[extra].mean() >= min(0.0, r[left].mean()):
            continue
        kept.append(f)
        gone |= f["mask"]
        if len(kept) == MAX_FILTERS:
            break
    return kept


def _exits(trades: list[dict]) -> list[dict]:
    """Ideas about getting out. For orders: letting trades run that were closed early on a change of direction.
    For tracked trades: taking the whole position off at one nearer target instead. That never looks past TP1: until then every trade is
    still whole, so its recorded best price says exactly whether the nearer target was reached."""
    early = [t for t in trades if cause(t) == "direction_exit" and t.get("signal_r") is not None]
    if len(early) >= MIN_GROUP:
        return [{"key": "exit:choch", "title": "Turn off the early exit on a change of direction",
                 "action": "Auto-trading: turn off the exit on a change of direction. The estimate uses each signal's own "
                           "theoretical result, before your broker's costs.", "link": "/trading",
                 "alt": np.array([t["signal_r"] if cause(t) == "direction_exit" and t.get("signal_r") is not None
                                  else t["r"] for t in trades])}]
    if not trades or not all(t["tracked"] and t["planned_r"] for t in trades):
        return []
    out = []
    for level in (*TARGETS_R, None):
        alt = []
        for t in trades:
            tp1 = t["planned_r"][0]
            goal = tp1 if level is None else min(level, tp1)
            hit = _tp1_hit(t) or (goal < tp1 and t["mfe"] >= goal)
            alt.append(goal - t["cost_r"] if hit else t["r"])
        name = "TP1" if level is None else f"+{level:g}R"
        out.append({"key": f"exit:{name}", "title": f"Close the whole trade at {name}",
                    "action": ("Auto-trading: set take-profit to TP1." if level is None else
                               "Set a nearer take-profit in the strategy's settings, where it has one, and backtest it."),
                    "link": "/trading" if level is None else "/strategies", "alt": np.array(alt)})
    return out


def _analyse(trades: list[dict], find=None) -> tuple[np.ndarray, list[dict], list[dict]]:
    """(results in time order, filter ideas, exit ideas), each idea with its p and q. `find`: (filters, exits), the
    functions that list the ideas; engine/manual.py has its own for trades you took by hand."""
    r = np.array([t["r"] for t in trades], dtype=float)
    filters, exits = (f(trades) for f in find or (_filters, _exits))
    for f in filters:
        f["p"] = _p_less(r[f["mask"]], r)
    exits = [e for e in exits if np.abs(e["alt"] - r).max() > 1e-6]
    for e in exits:
        e["p"] = _p_gain(e["alt"] - r)
    ideas = filters + exits
    for idea, q in zip(ideas, _adjust([i["p"] for i in ideas])):
        idea["q"] = q
    return r, filters, exits


def _idea(i: dict, before: dict, after: dict, **extra) -> dict:
    return {"key": i["key"], "title": i["title"], "action": i["action"], "link": i["link"],
            "before": before, "after": after, "evidence": "strong" if i["q"] <= Q_STRONG else "possible",
            "backtestable": i["key"] != "component:entry_confirmation", **extra}


def suggest(trades: list[dict], find=None) -> dict:
    trades = sorted(trades, key=lambda t: t["opened"])
    n = len(trades)
    out: dict = {"suggestions": [], "avoid": [], "combined": None, "walk_forward": None, "checked": 0,
                 "needed": max(MIN_TRADES - n, 0)}
    if n < MIN_TRADES:
        return out
    r, filters, exits = _analyse(trades, find)
    before = _stats(r)
    out["checked"] = len(filters) + len(exits)
    kept = _pick_filters(r, filters)
    for f in kept:
        out["suggestions"].append(_idea(f, before, _stats(r[~f["mask"]]), kind="filter", removed=_stats(r[f["mask"]])))

    mid = n // 2
    better = [e for e in exits if e["p"] <= P_POSSIBLE and (e["alt"] - r)[:mid].mean() > 0 and (e["alt"] - r)[mid:].mean() > 0]
    if better:
        e = max(better, key=lambda e: e["alt"].mean())
        out["suggestions"].append(_idea(e, before, _stats(e["alt"]), kind="exit", removed=None))
    out["suggestions"].sort(key=lambda s: s["evidence"] != "strong")

    # Ideas that flatter the win rate and cost money: say so before they are tried.
    tempting = [_idea(e, before, _stats(e["alt"]), kind="exit", removed=None) for e in exits]
    tempting += [_idea(f, before, _stats(r[~f["mask"]]), kind="filter", removed=_stats(r[f["mask"]])) for f in filters]
    tempting = [t for t in tempting if t["after"]["win_rate"] >= before["win_rate"] + 0.03
                and t["after"]["avg_r"] < before["avg_r"] and t["after"]["total_r"] < before["total_r"]]
    tempting.sort(key=lambda t: -t["after"]["win_rate"])
    out["avoid"] = tempting[:3]

    if len(kept) > 1:
        gone = np.logical_or.reduce([f["mask"] for f in kept])
        if (~gone).sum() >= MIN_GROUP:
            out["combined"] = {"ideas": len(kept), "before": before, "after": _stats(r[~gone])}
    if kept and n >= MIN_WALK_FORWARD:
        out["walk_forward"] = _walk_forward(trades, find)
    return out


def _walk_forward(trades: list[dict], find=None) -> dict:
    """Choose filters on the first 60% of trades only, then apply them to the later 40%, which played no part."""
    cut = int(len(trades) * 0.6)
    early, late = trades[:cut], trades[cut:]
    r, filters, _ = _analyse(early, find)
    chosen = _pick_filters(r, filters)
    before = _stats([t["r"] for t in late])
    left = [t["r"] for t in late if not any(f["drop"](t) for f in chosen)]
    return {"chosen": [f["title"] for f in chosen], "before": before, "after": _stats(left)}


# ------------------------------------------------------------------ the report
def _cause_rows(trades: list[dict], table: dict) -> list[dict]:
    counts = Counter(cause(t) for t in trades)
    rows = []
    for key, n in counts.most_common():
        rs = [t["r"] for t in trades if cause(t) == key]
        rows.append({"key": key, "label": table[key][0], "detail": table[key][1], "trades": n,
                     "share": round(n / len(trades), 3), "total_r": round(sum(rs), 2)})
    return rows


def report(trades: list[dict], limit: int = 200, find=None) -> dict:
    trades = sorted(trades, key=lambda t: t["opened"], reverse=True)
    records = _records(trades)
    lost, won = [t for t in trades if t["r"] < 0], [t for t in trades if t["r"] > 0]
    stats = _stats([t["r"] for t in trades])
    aw = round(float(np.mean([t["r"] for t in won])), 3) if won else None
    al = round(float(np.mean([t["r"] for t in lost])), 3) if lost else None
    # With these average sizes, the win rate at which the results add up to zero.
    needed = round(-al / (aw - al), 3) if aw is not None and al is not None else None
    back = [t for t in lost if cause(t) == "gave_back"]
    return {"stats": stats | {"wins": len(won), "losses": len(lost), "avg_win_r": aw, "avg_loss_r": al,
                              "break_even_win_rate": needed},
            "losses": _cause_rows(lost, LOSS_CAUSES), "wins": _cause_rows(won, WIN_CAUSES),
            "gave_back": {"trades": len(back), "r": round(-sum(t["r"] for t in back), 2)} if back else None,
            **suggest(trades, find), "total": len(trades),
            "trades": [explain(t, records=records) for t in trades[:limit]]}
