"""Trades you open by hand: read from MT5, explained, compared with auto-trading, and learned from.

Read      Every minute the worker asks the MT5 bridge for positions you opened yourself (no magic number, placed from the
          desktop, mobile or web terminal). Entries in the executed-trade journal count too. Nothing here ever changes,
          closes or opens a trade of yours.
Analyse   The market at entry (trend, H1 condition, session, RSI, the platform's own setups at that minute), from candles
          that had closed by then. After the close: the price path, and what the same entry would have made with
          auto-trading's exit rules.
Suggest   While a trade is open: what stands out about it. Over many trades: habits that cost money (the statistics of
          engine/insights.py, with ideas about your own trading).
Compare   Your results and auto-trading's, in R after costs, so different lot sizes do not matter.
Improve   Conditions in which your trades lose are looked up in the platform's own signals. Only when those lose there
          as well is a change to auto-trading suggested, on the Learning page's terms: it waits for your approval and can
          only skip trades or halve them. engine/manual_strategy.py turns an edge of yours into a strategy.

1R is the distance to the first stop. A trade without one is measured against ASSUMED_ATR x H1 ATR and marked as such.
"""
from __future__ import annotations

import asyncio
import html
import logging
import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
from pydantic import BaseModel
from sqlalchemy import or_, select

from ..data.base import DataUnavailable
from ..db.models import AutoTrade, CacheEntry, ExecutedTrade, ManualTrade, Signal
from ..instruments import CORE_SYMBOLS, INSTRUMENTS
from . import adaptive, insights, manual_strategy, sessions, trade_rules
from . import backtest as bt
from .exits import ExitSettings
from .setups import generate, market_condition, stretched_against
from .strategies import load_active, strategy_label

log = logging.getLogger(__name__)
KEY, SYNC = "settings.manual", "manual.sync"
ASSUMED_ATR = 1.5
TIGHT_ATR = 0.2             # a stop added later and nearer than this is a stop already moved up, not the risk taken
HISTORY_DAYS = 365
PER_RUN = 6                 # trades analysed per minute, so a long history does not hold up the bridge
MAX_TRIES = 6
FRESH = timedelta(hours=1)  # only trades this new are announced on Telegram
WARMUP = {"W1": timedelta(weeks=160), "D1": timedelta(days=420), "H1": timedelta(days=45), "M15": timedelta(days=10)}
CONTROLS_H = (25, 49, 74, 98)   # hours before the entry: what the market usually looks like, for manual_strategy
OWN_IDEA = "Your own idea"
P_COMPARE = 0.05


class ManualSettings(BaseModel):
    enabled: bool = True
    telegram: bool = True
    model_config = {"extra": "forbid"}


def _cache(sf, key: str) -> dict:
    with sf() as db:
        row = db.get(CacheEntry, key)
        return dict(row.value) if row and row.value else {}


def put_cache(sf, key: str, value: dict) -> None:
    with sf() as db:
        db.merge(CacheEntry(key=key, value=value, updated_at=datetime.now(timezone.utc)))
        db.commit()


def load_settings(sf) -> ManualSettings:
    try:
        return ManualSettings.model_validate(_cache(sf, KEY))
    except ValueError:
        return ManualSettings()


def save_settings(sf, s: ManualSettings) -> None:
    put_cache(sf, KEY, s.model_dump())


def sync_state(sf) -> dict:
    return _cache(sf, SYNC)


def utc(d: datetime | str | None) -> datetime | None:
    if isinstance(d, str):
        d = datetime.fromisoformat(d)
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


# ------------------------------------------------------------------ reading them
def _valid_stop(direction: str, entry: float, stop: float | None) -> bool:
    return bool(stop) and (entry - stop) * (1 if direction == "BUY" else -1) > 0


def _store(db, acc: dict, p: dict, now: datetime) -> None:
    t = db.scalar(select(ManualTrade).where(ManualTrade.login == acc["login"], ManualTrade.ticket == p["ticket"]))
    is_open = "exit_price" not in p
    if t is None:
        t = ManualTrade(login=acc["login"], ticket=p["ticket"], account="demo" if acc.get("demo") else "live",
                        currency=acc.get("currency"), symbol=p["symbol"], direction=p["side"], opened_at=utc(p["opened"]),
                        volume=p["volume"], entry=p["entry"])
        if is_open and now - t.opened_at < FRESH:
            t.balance = acc.get("balance")
        db.add(t)
    elif t.closed_at is not None:
        return
    t.volume, t.entry, t.risk_per_price = p["volume"], p["entry"], p.get("risk_per_price") or t.risk_per_price
    if t.stop_source in (None, "assumed"):
        for stop, source in ((p.get("order_sl"), "order"), (p.get("sl"), "later")):
            near = (t.entry_info or {}).get("atr_h1")
            if _valid_stop(t.direction, t.entry, stop) and not (
                    source == "later" and near and abs(t.entry - stop) < TIGHT_ATR * near):
                t.stop, t.stop_source = stop, source
                break
    t.tp = p.get("tp") or t.tp or p.get("order_tp")
    if is_open:
        t.current_stop, t.price, t.profit = p.get("sl"), p.get("price"), p.get("profit")
    else:
        t.closed_at, t.exit_price, t.exit_kind, t.profit = utc(p["closed"]), p["exit_price"], p["exit"], p["profit"]
        t.tries, t.tried_at = 0, None


def _store_journal(db) -> None:
    """Journal entries you typed in, unless the same trade was read from MT5."""
    auto = set(db.scalars(select(AutoTrade.executed_id).where(AutoTrade.executed_id.is_not(None))))
    have = {t.ticket: t for t in db.scalars(select(ManualTrade).where(ManualTrade.login == 0))}
    real = [(t.symbol, t.direction, utc(t.opened_at)) for t in db.scalars(select(ManualTrade).where(ManualTrade.login != 0))]
    rows = {e.id: e for e in db.scalars(select(ExecutedTrade)) if e.id not in auto
            and not (e.notes or "").startswith("Auto-executed on MT5")}
    for e in rows.values():
        twin = any(s == e.symbol and d == e.direction and abs(utc(e.opened_at) - at) < timedelta(minutes=15)
                   for s, d, at in real)
        t = have.get(e.id)
        if twin:
            if t is not None:
                db.delete(t)
        elif t is None and _valid_stop(e.direction, e.entry, e.stop):
            closed = e.closed_at if e.exit_price is not None else None
            if e.exit_price is not None and closed is None:
                continue        # no closing time, so its path cannot be read
            db.add(ManualTrade(login=0, ticket=e.id, account="journal", signal_id=e.signal_id, symbol=e.symbol,
                               direction=e.direction, volume=e.lots, opened_at=utc(e.opened_at), entry=e.entry, stop=e.stop,
                               stop_source="order", closed_at=utc(closed), exit_price=e.exit_price, exit_kind="hand"
                               if closed else None, profit=e.pnl))
    for k, t in have.items():
        if k not in rows:
            db.delete(t)


async def sync(sf, trader, now: datetime | None = None) -> dict:
    """Bring the stored trades up to date with MT5 and the journal. Returns the state shown on the page."""
    from ..execution import BridgeError
    now = now or datetime.now(timezone.utc)
    state = sync_state(sf)
    full = state.get("full") or {}
    error = None
    if trader.configured:
        try:
            acc = await trader.manual(3, CORE_SYMBOLS)
            last = utc(full.get(str(acc["login"])))
            if last is None or now - last > timedelta(days=1):
                acc = await trader.manual(HISTORY_DAYS, CORE_SYMBOLS)
                full[str(acc["login"])] = now.isoformat()
            with sf() as db:
                for p in [*acc["open"], *acc["closed"]]:
                    _store(db, acc, p, now)
                db.commit()
            state |= {"login": acc["login"], "account": "demo" if acc.get("demo") else "live"}
        except BridgeError as exc:
            error = str(exc)
            if "HTTP 404" in error:
                error = "The MT5 bridge is an older version that cannot list your own trades. Update it and restart it."
    else:
        error = "The MT5 bridge is not set up, so only journal entries are used."
    with sf() as db:
        _store_journal(db)
        db.commit()
    state |= {"full": full, "at": now.isoformat(), "error": error}
    put_cache(sf, SYNC, state)
    return state


# ------------------------------------------------------------------ the market around one trade
async def _candles(md, inst, start: datetime, end: datetime) -> dict[str, pd.DataFrame]:
    """W1, D1, H1 and M15 up to `end`. The broker's own feed is asked first, since the trade was filled there."""
    mt5 = getattr(md, "providers", {}).get("mt5")
    out = {}
    for tf, warm in WARMUP.items():
        cs = None
        if mt5 is not None:
            try:
                cs = await mt5.history(inst, tf, start - warm, end)
            except DataUnavailable:
                pass
        cs = cs or await md.history(inst, tf, start - warm, end)
        if cs.simulated:
            raise DataUnavailable("only simulated prices are available")
        out[tf] = cs.df
    return out


def entry_info(inst, data: dict[str, pd.DataFrame], direction: str, opened: datetime, active, rules, facts: bool = True) -> dict:
    """What the platform saw when the trade was opened, from candles closed by then."""
    cfg = bt.BTConfig([inst.symbol], opened, opened)
    # Your trade needs no bias to be looked at, whichever strategies are switched on.
    seen_by = SimpleNamespace(builtins=active.builtins, custom=active.custom, needs_neutral_bias=True)
    memo: dict = {}
    at = pd.Timestamp(opened)
    seen = bt.scan_at(inst, data, cfg, seen_by, rules, at, memo)
    if seen is None:
        raise DataUnavailable("not enough price history before the entry")
    ctx, frames = seen
    h1 = ctx.mtf.indicators.get("H1", {})
    want = "bullish" if direction == "BUY" else "bearish"
    bias = ctx.mtf.bias
    setups = [{"key": s.strategy, "name": strategy_label(s.strategy), "score": s.score, "confirmed": s.status == "actionable"}
              for s in generate(ctx, frames, active) if s.direction == direction and s.rejected_reason is None and s.strategy]
    out = {"condition": market_condition(ctx.mtf.indicators), "bias": bias,
           "trend": "unclear" if bias == "neutral" else "with" if bias == want else "against",
           "rsi_h1": h1.get("rsi"), "rsi_state": (rules or trade_rules.TradeRules()).rsi_state(h1.get("rsi")),
           "atr_h1": h1.get("atr"), "setups": setups}
    if facts:
        out["facts"] = manual_strategy.facts_at(ctx, frames, direction)
        out["usual"] = []
        for h in CONTROLS_H:
            t = at - pd.Timedelta(hours=h)
            if sessions.market_open(inst, t.to_pydatetime()):
                before = bt.scan_at(inst, data, cfg, seen_by, rules, t, memo)
                if before:
                    out["usual"].append(manual_strategy.facts_at(*before, direction))
    return out


def outcome(inst, data: dict[str, pd.DataFrame], t: ManualTrade, exits: ExitSettings, rules, now: datetime) -> dict:
    """How far price went while the trade was open, and how the same entry ends when left to rules."""
    sign, risk = (1 if t.direction == "BUY" else -1), abs(t.entry - t.stop)
    opened, closed = utc(t.opened_at), utc(t.closed_at)
    m15 = data["M15"]
    after = m15[m15.index >= pd.Timestamp(opened)]      # the candle the trade was opened in is left out: part of it came before
    step = pd.Timedelta(minutes=15)
    held = after[after.index + step <= pd.Timestamp(closed)]
    r = lambda px: (px - t.entry) * sign / risk     # noqa: E731
    hi, lo = ("high", "low") if sign > 0 else ("low", "high")
    ends = [0.0, r(t.exit_price)]
    out = {"mfe": round(max([*ends, *(r(x) for x in held[hi])]), 3), "mae": round(min([*ends, *(r(x) for x in held[lo])]), 3)}

    # Held to the first stop, for at most five days: the best it offered.
    free = after[after.index < pd.Timestamp(opened + bt.MAX_OPEN)]
    best, stopped, last = 0.0, False, 0.0
    for h, l, c in zip(free[hi], free[lo], free["close"]):
        if r(l) <= -1:
            stopped = True
            break
        best, last = max(best, r(h)), r(c)
    out["free"] = {"best": round(best, 3), "stopped": stopped, "last": round(last, 3)}

    targets = [t.entry + sign * k * risk for k in (2, 3, 4)]
    s = SimpleNamespace(follow_exits=False, direction=t.direction, entry=t.entry, stop=t.stop, targets=targets,
                        tp_capped=None, close_reason=None, expiry=opened, tp_weights=None, be_r=None)
    tr = bt.BTTrade(t.symbol, opened.isoformat(), t.direction, "", "M15", "", 0, "", {}, "", t.entry, t.stop, targets, [])
    tr.targets, extra = bt.auto_exits(s, exits, data, pd.Timestamp(opened))
    tr.cost_r = round(bt._cost_r(inst, t.entry, t.stop, SimpleNamespace(cost_overrides={})), 3)
    out["cost_r"] = tr.cost_r
    bt.simulate_trade(tr, "market", after, opened, opened + bt.MAX_OPEN, rules.close_by(inst, opened), extra)
    final = now >= opened + bt.MAX_OPEN + timedelta(hours=1)
    out["auto"] = {"r": tr.net_r, "reason": tr.reason} if tr.closed or final else None
    out["pending"] = not final and (out["auto"] is None or not (stopped or best >= max(manual_strategy.TARGETS_R)))
    return out


def _signal_link(db, t: ManualTrade) -> int | None:
    """The platform's signal on this pair that was live when you opened the trade, whichever way it pointed."""
    at = utc(t.opened_at)
    for s in db.scalars(select(Signal).where(Signal.symbol == t.symbol, Signal.simulated.is_(False),
                                             Signal.created_at <= at, Signal.created_at >= at - timedelta(days=2))
                        .order_by(Signal.created_at.desc())):
        if utc(s.closed_at or s.expires_at) >= at:
            return s.id
    return None


def _todo(sf, now: datetime) -> list[int]:
    with sf() as db:
        rows = db.scalars(select(ManualTrade).where(or_(ManualTrade.entry_info.is_(None), ManualTrade.closed_at.is_not(None)))
                          .order_by(ManualTrade.closed_at.is_not(None), ManualTrade.opened_at.desc())).all()
    out = []
    for t in rows:
        o = t.outcome or {}
        need = not t.entry_info or (t.closed_at is not None and (
            not o or (o.get("pending") and now >= utc(t.opened_at) + bt.MAX_OPEN + timedelta(hours=1))))
        wait = timedelta(minutes=5 * 3 ** t.tries)
        if need and t.symbol in INSTRUMENTS and t.tries < MAX_TRIES and (t.tried_at is None or now - utc(t.tried_at) >= wait):
            out.append(t.id)
    return out[:PER_RUN]


async def analyse_new(sf, md, exits: ExitSettings, now: datetime | None = None) -> int:
    """Look at trades not analysed yet, newest first. Returns how many were done."""
    now = now or datetime.now(timezone.utc)
    todo = _todo(sf, now)
    if not todo:
        return 0
    active, rules = await asyncio.to_thread(load_active, sf), trade_rules.load(sf)
    done = 0
    for tid in todo:
        with sf() as db:
            t = db.get(ManualTrade, tid)
        inst, opened = INSTRUMENTS[t.symbol], utc(t.opened_at)
        info, result, error = t.entry_info, t.outcome, None
        try:
            end = min(now, max(utc(t.closed_at) or opened, opened + bt.MAX_OPEN) + timedelta(hours=1)) if t.closed_at else now
            data = await _candles(md, inst, opened, end)
            if not info:
                info = await asyncio.to_thread(entry_info, inst, data, t.direction, opened, active, rules)
            if t.stop is None and info.get("atr_h1"):
                t.stop = t.entry - (1 if t.direction == "BUY" else -1) * ASSUMED_ATR * info["atr_h1"]
                t.stop_source = "assumed"
            if t.closed_at is not None and t.stop is not None:
                result = await asyncio.to_thread(outcome, inst, data, t, exits, rules, now)
            done += 1
        except Exception as exc:        # one trade that cannot be read must not stop the others
            error = str(exc) or type(exc).__name__
            log.warning("manual trade %s %s could not be analysed: %s", t.symbol, t.ticket, error)
        with sf() as db:
            row = db.get(ManualTrade, tid)
            if row is None:
                continue
            row.entry_info, row.outcome = info, result
            if row.stop is None:
                row.stop, row.stop_source = t.stop, t.stop_source
            row.tries, row.tried_at = (row.tries + 1 if error else 0), now
            if row.signal_id is None:
                row.signal_id = _signal_link(db, row)
            db.commit()
    return done


# ------------------------------------------------------------------ one common shape, with your habits
def result_r(t: ManualTrade) -> float | None:
    """Result (or running result) in R."""
    risk = abs(t.entry - t.stop) if t.stop is not None else 0
    if not risk:
        return None
    if t.profit is not None and t.risk_per_price:
        return round(t.profit / (t.risk_per_price * risk), 3)
    px = t.exit_price if t.closed_at is not None else t.price
    return round((px - t.entry) * (1 if t.direction == "BUY" else -1) / risk, 3) if px is not None else None


def risk_money(t: ManualTrade) -> float | None:
    return round(t.risk_per_price * abs(t.entry - t.stop), 2) if t.risk_per_price and t.stop is not None else None


HABITS = {      # key: (what to stop doing, what it says about one trade)
    "against_trend": ("Skip trades against the higher-timeframe trend", "Against the higher-timeframe trend"),
    "unclear_trend": ("Skip trades when the higher timeframes show no clear trend", "No clear higher-timeframe trend"),
    "no_stop": ("Do not trade without a stop-loss", "No stop-loss was set, so 1R is an estimate"),
    "after_loss": ("Wait an hour after a loss before trading again", "Opened within an hour of a losing trade"),
    "stacked": ("Do not add to a pair while a trade on it is open", "Another trade the same way on this pair was already open"),
    "oversize": ("Do not risk far more than usual on one trade", "Risked over 1.5 times your usual amount"),
    "small_target": ("Skip trades whose target is nearer than the stop", "The target was nearer than the stop"),
    "against_signal": ("Do not trade against a live platform signal", "A platform signal pointed the other way"),
    "no_setup": ("Skip entries where none of the platform's strategies sees a setup", None),
}
EXIT_REASON = {"stop": "Stop-loss hit.", "target": "Target reached.", "stop_out": "Closed by the broker: margin stop-out.",
               "hand": "Closed by you."}


def rows(sf, account: str | None = None) -> list[dict]:
    """Every manual trade with a readable result, oldest first, in the shape of engine/insights.py. Open ones have r = the
    running result and closed None."""
    with sf() as db:
        q = select(ManualTrade, Signal).outerjoin(Signal, ManualTrade.signal_id == Signal.id).order_by(ManualTrade.opened_at)
        found = db.execute(q.where(ManualTrade.account == account) if account else q).all()
    out, past = [], []
    for t, sig in found:
        r, opened, closed = result_r(t), utc(t.opened_at), utc(t.closed_at)
        info, res = t.entry_info or {}, t.outcome or {}
        risk, usual = risk_money(t), [p["risk"] for p in past if p["risk"] and p["login"] == t.login][-30:]
        planned = [round(abs(t.tp - t.entry) / abs(t.entry - t.stop), 3)] if t.tp and t.stop and t.stop != t.entry else []
        agree = None if sig is None else "same" if sig.direction == t.direction else "opposite"
        on = {"against_trend": info.get("trend") == "against", "unclear_trend": info.get("trend") == "unclear",
              "no_stop": t.stop_source == "assumed",
              "after_loss": any(p["closed"] and p["r"] < 0 and timedelta(0) <= opened - p["closed"] <= timedelta(hours=1)
                                for p in past),
              "stacked": any(p["symbol"] == t.symbol and p["direction"] == t.direction
                             and (p["closed"] is None or p["closed"] > opened) for p in past),
              "oversize": bool(risk and len(usual) >= 10 and t.stop_source != "assumed"
                               and risk > 1.5 * float(np.median(usual))),
              "small_target": bool(planned and planned[0] < 1), "against_signal": agree == "opposite",
              "no_setup": bool(info) and not info.get("setups")}
        row = {"id": t.id, "signal_id": t.signal_id, "source": "manual", "symbol": t.symbol,
               "category": insights._category(t.symbol), "direction": t.direction,
               "strategy": info["setups"][0]["name"] if info.get("setups") else OWN_IDEA,
               "session": sessions.session_label(opened), "score": None, "timeframe": None, "opened": opened, "filled": opened,
               "closed": closed, "r": r, "gross_r": r, "cost_r": 0.0, "mfe": res.get("mfe"), "mae": res.get("mae"),
               "planned_r": planned, "tracked": "mfe" in res, "reason": EXIT_REASON.get(t.exit_kind or "", ""),
               "how": t.exit_kind, "breakdown": {}, "rsi_state": info.get("rsi_state"), "condition": info.get("condition"),
               "warnings": [text for k, (_, text) in HABITS.items() if on[k] and text],
               "habits": {k for k, v in on.items() if v}, "agree": agree, "risk": risk, "login": t.login,
               "account": t.account, "profit": t.profit, "auto_r": (res.get("auto") or {}).get("r"),
               "auto_reason": (res.get("auto") or {}).get("reason"), "free": res.get("free"),
               "settled": bool(res) and not res.get("pending"), "cost": res.get("cost_r") or 0.0,
               "stop_atr": abs(t.entry - t.stop) / info["atr_h1"] if info.get("atr_h1") and t.stop is not None else None,
               "stop_source": t.stop_source, "facts": info.get("facts"), "usual": info.get("usual") or []}
        if r is not None:
            out.append(row)
            past.append(row)
    return out


def closed_rows(every: list[dict]) -> list[dict]:
    return [t for t in every if t["closed"] is not None]


# ------------------------------------------------------------------ what to change in your own trading
def _own_filters(trades: list[dict]) -> list[dict]:
    out = []

    def add(key, title, drop):
        out.append({"key": key, "title": title, "action": "This is about trades you open yourself.", "link": None,
                    "drop": drop, "mask": np.array([bool(drop(t)) for t in trades])})

    for k, (title, _) in HABITS.items():
        add(f"habit:{k}", title, lambda t, k=k: k in t["habits"])
    add("stretched", "Skip buying overbought and selling oversold", lambda t: stretched_against(t["direction"], t["rsi_state"]))
    for name, fn, say in (("session", lambda t: t["session"], lambda v: "Skip trades outside the main sessions"
                           if v == "Off-session" else f"Skip trades during {v}"),
                          ("pair", lambda t: t["symbol"], lambda v: f"Stop trading {v}"),
                          ("condition", lambda t: t["condition"], lambda v: f"Skip {v} markets"),
                          ("weekday", lambda t: adaptive.weekday(t["opened"]), lambda v: f"Skip {v}s"),
                          ("direction", lambda t: t["direction"], lambda v: f"Stop {'buying' if v == 'BUY' else 'selling'}")):
        for v in sorted({fn(t) for t in trades} - {None}):
            add(f"{name}:{v}", say(v), lambda t, fn=fn, v=v: fn(t) == v)
    return [f for f in out if insights.MIN_GROUP <= f["mask"].sum() <= len(trades) - insights.MIN_GROUP]


def _own_exits(trades: list[dict]) -> list[dict]:
    if sum(t["auto_r"] is not None for t in trades) < insights.MIN_TRADES:
        return []
    return [{"key": "exit:auto", "title": "Leave your trades to auto-trading's exit rules",
             "action": "Set the stop and target when you enter and stop closing by hand. This replays your entries with your "
                       "auto-trading exit settings, targets at 2R, 3R and 4R.", "link": "/trading",
             "alt": np.array([t["r"] if t["auto_r"] is None else t["auto_r"] for t in trades])}]


OWN = (_own_filters, _own_exits)


def report(closed: list[dict], limit: int = 200) -> dict:
    out = insights.report(closed, limit, OWN)
    by_id = {t["id"]: t for t in closed}
    for x in out["trades"]:
        t = by_id[x["id"]]
        x |= {k: t[k] for k in ("profit", "account", "auto_r", "auto_reason", "agree", "stop_source")}
    return out


# ------------------------------------------------------------------ you against auto-trading
def auto_rows(sf, account: str | None = None) -> list[dict]:
    with sf() as db:
        q = select(AutoTrade, Signal).outerjoin(Signal, AutoTrade.signal_id == Signal.id).where(AutoTrade.status == "closed")
        found = db.execute(q.where(AutoTrade.account == account) if account else q).all()
    out = []
    for t, s in found:
        if t.profit is None or not t.risk_money:
            continue
        opened = utc(t.opened_at or t.created_at)
        out.append({"symbol": t.symbol, "direction": t.direction, "r": t.profit / t.risk_money, "profit": t.profit,
                    "opened": opened, "closed": utc(t.closed_at), "session": sessions.session_label(opened),
                    "condition": ((s.payload or {}).get("market_condition")) if s else None})
    return sorted(out, key=lambda x: x["opened"])


def _spread_of(trades: list[dict]) -> tuple[float, float, int]:
    """(average R, its standard error, days): trades opened on one day count as one observation."""
    r = np.array([t["r"] for t in trades], dtype=float)
    day = np.array([t["opened"].astimezone(insights.WAT).date().toordinal() for t in trades])
    return adaptive._measure(r, np.ones(len(r)), day)


def side(trades: list[dict]) -> dict:
    r = np.array([t["r"] for t in trades], dtype=float)
    out = insights._stats(r) | {"profit_factor": None, "worst_fall_r": None, "net_profit": None}
    if len(r):
        won, lost = r[r > 0].sum(), -r[r < 0].sum()
        curve = np.concatenate([[0.0], np.cumsum(r)])
        out |= {"profit_factor": round(float(won / lost), 2) if lost else None,
                "worst_fall_r": round(float((np.maximum.accumulate(curve) - curve).max()), 2)}
        cash = [t["profit"] for t in trades if t.get("profit") is not None]
        out["net_profit"] = round(float(sum(cash)), 2) if len(cash) == len(r) else None
    return out


def compare(mine: list[dict], auto: list[dict]) -> dict:
    """Both sides over the time both were trading."""
    out = {"from": None, "manual": side(mine), "auto": side(auto), "verdict": "few", "p": None, "groups": {}}
    if mine and auto:
        start = max(mine[0]["opened"], auto[0]["opened"])
        mine, auto = ([t for t in x if t["opened"] >= start] for x in (mine, auto))
        out |= {"from": start, "manual": side(mine), "auto": side(auto)}
    if mine and auto:
        (a, sa, da), (b, sb, db) = _spread_of(mine), _spread_of(auto)
        if min(len(mine), len(auto)) >= adaptive.MIN_TRADES and min(da, db) >= adaptive.MIN_DAYS:
            p = 2 * adaptive._p_below(-abs(a - b), math.hypot(sa, sb))
            out |= {"p": round(p, 4), "verdict": "even" if p > P_COMPARE else "manual" if a > b else "auto"}
    for key in ("session", "condition", "symbol"):
        values = {t[key] for t in [*mine, *auto]} - {None}
        got = [{"value": v, "manual": insights._stats([t["r"] for t in mine if t[key] == v]),
                "auto": insights._stats([t["r"] for t in auto if t[key] == v])} for v in values]
        out["groups"][key] = sorted(got, key=lambda g: (-g["manual"]["trades"], -g["auto"]["trades"], g["value"]))
    return out


def agreement(mine: list[dict]) -> list[dict]:
    names = {"same": "Same way as a live platform signal", "opposite": "Against a live platform signal",
             None: "No platform signal at the time"}
    return [{"value": label, **insights._stats([t["r"] for t in mine if t["agree"] == k])} for k, label in names.items()
            if any(t["agree"] == k for t in mine)]


def exit_check(mine: list[dict]) -> dict | None:
    """Your exits against auto-trading's, on the same entries."""
    both = [t for t in mine if t["auto_r"] is not None]
    if not both:
        return None
    diff = [t | {"r": t["r"] - t["auto_r"]} for t in both]
    m, se, days = _spread_of(diff)
    enough = len(both) >= adaptive.MIN_TRADES and days >= adaptive.MIN_DAYS
    p = 2 * adaptive._p_below(-abs(m), se)
    return {"you": insights._stats([t["r"] for t in both]), "auto": insights._stats([t["auto_r"] for t in both]),
            "verdict": "few" if not enough else "even" if p > P_COMPARE else "you" if m > 0 else "auto"}


# ------------------------------------------------------------------ from your trades to auto-trading
TRAITS = ("condition", "session", "symbol", "weekday", "stretched")


def _traits(t: dict) -> dict:
    return {"condition": t["condition"], "session": t["session"], "symbol": t["symbol"], "weekday": adaptive.weekday(t["opened"]),
            "stretched": t["stretched"] if "stretched" in t else
            "yes" if stretched_against(t["direction"], t["rsi_state"]) else None}


def shared_losses(mine: list[dict], signals: list[dict], now: datetime, half_life: float, in_force: dict[str, str]) -> list:
    """Conditions in which your trades lose AND the platform's signals lose: two separate sets of trades that say the same.
    Your trades choose what to look at; the platform's own results decide."""
    r = np.array([t["r"] for t in mine], dtype=float)
    have = [_traits(t) for t in mine]
    theirs = [_traits(t) for t in signals]
    sr = np.array([t["r"] for t in signals], dtype=float)
    age = np.array([(now - t["opened"]).total_seconds() / 86400 for t in signals]).clip(min=0)
    w = 0.5 ** (age / half_life)
    day = np.array([t["opened"].astimezone(insights.WAT).date().toordinal() for t in signals])
    out = []
    pairs = {(k, v) for h in have for k, v in h.items() if v} | {tuple(k.split("|")[1:]) for k in in_force}
    for trait, value in sorted(pairs):
        mask = np.array([h[trait] == value for h in have], dtype=bool)
        there = np.array([h[trait] == value for h in theirs], dtype=bool)
        key = adaptive.rule_key(adaptive.EVERY, trait, value)
        if not there.any():
            continue
        found = (len(r) >= insights.MIN_TRADES and insights.MIN_GROUP <= mask.sum() <= len(r) - insights.MIN_GROUP
                 and r[mask].mean() < 0 and insights._p_less(r[mask], r) <= insights.P_POSSIBLE
                 and insights._halves_agree(r, mask))
        if not found and key not in in_force:
            continue
        m, se, days = adaptive._measure(sr[there], w[there], day[there])
        p = adaptive._p_below(m, se)
        out.append(adaptive.Group(adaptive.EVERY, trait, value, int(there.sum()), days,
                                  round(float((sr[there] > 0).mean()), 3), round(m, 3), p, 1 - p,
                                  manual=insights._stats(r[mask]) if mask.any() else None))
    ready = [g for g in out if g.trades >= adaptive.MIN_TRADES and g.days >= adaptive.MIN_DAYS]
    for g, q in zip(ready, insights._adjust([g.p_loss for g in ready])):
        if g.avg_r < 0:
            g.learned = adaptive.SKIP if q <= adaptive.Q_SKIP else adaptive.HALF if g.p_loss <= adaptive.P_HALF else None
            if adaptive.STRENGTH[in_force.get(g.key)] > adaptive.STRENGTH[g.learned]:
                g.learned = in_force[g.key]
    for g in out:
        if g not in ready:
            g.learned = in_force.get(g.key)
    return out


def refresh(sf, now: datetime | None = None) -> list[dict]:
    """Update the suggestions for every strategy, and the strategy made from your trades. Returns what is new."""
    now = now or datetime.now(timezone.utc)
    cfg = adaptive.load_settings(sf)
    mine = closed_rows(rows(sf))
    groups = shared_losses(mine, adaptive.collect(sf, cfg)["trades"], now, cfg.half_life_days, adaptive.in_force(sf, True))
    return adaptive.record(sf, groups, now, every=True) + manual_strategy.refresh(sf, mine, now)


def blocked_edges(mine: list[dict], signals: list[dict], cfg) -> list[dict]:
    """Pairs and sessions where you make money, the platform's signals do too, and your settings keep auto-trading out."""
    names = lambda s: set(s.replace("London/New York", "London + New York").split(" + "))     # noqa: E731
    tests = []
    for trait in ("symbol", "session"):
        for v in sorted({t[trait] for t in mine}):
            shut = not cfg.symbol_allowed(v) if trait == "symbol" else \
                cfg.session_filter and not cfg.trade_windows and not names(v) & set(cfg.sessions)
            own, theirs = [t for t in mine if t[trait] == v], [t for t in signals if t[trait] == v]
            if not shut or (trait == "symbol" and v not in CORE_SYMBOLS) or len(own) < adaptive.MIN_TRADES or not theirs:
                continue
            m, se, days = _spread_of(own)
            if days >= adaptive.MIN_DAYS:
                tests.append((1 - adaptive._p_below(m, se), trait, v, own, theirs))
    out = []
    for q, (_, trait, v, own, theirs) in zip(insights._adjust([x[0] for x in tests]), tests):
        s = insights._stats([t["r"] for t in theirs])
        if q <= P_COMPARE and s["trades"] >= insights.MIN_GROUP and s["avg_r"] > 0:
            out.append({"trait": trait, "value": v, "manual": insights._stats([t["r"] for t in own]), "signals": s,
                        "text": f"Allow auto-trading {adaptive.where(trait, v)}"})
    return out


# ------------------------------------------------------------------ a trade that is open now
def _entry_advice(t: ManualTrade, row: dict, cfg, bad: list[dict]) -> list[tuple[str, str]]:
    out, info = [], t.entry_info or {}
    if t.current_stop is None and t.account != "journal":
        out.append(("no_stop", f"It has no stop-loss. {ASSUMED_ATR:g}x the H1 ATR would be at {t.stop:.6g}." if t.stop else
                    "It has no stop-loss."))
    risk = row["risk"]
    if risk and t.balance and t.stop_source != "assumed" and risk > 2 * t.balance * cfg.risk_pct / 100:
        out.append(("risk", f"It risks {risk / t.balance * 100:.1f}% of your balance. Your auto-trading setting is {cfg.risk_pct:g}%."))
    if info.get("trend") == "against":
        out.append(("trend", f"It goes against the higher-timeframe trend, which is {info['bias']}."))
    if stretched_against(t.direction, info.get("rsi_state")):
        out.append(("rsi", f"H1 RSI is {info['rsi_h1']:.0f}, {info['rsi_state']}, so the entry is late in the move."))
    if row["planned_r"] and row["planned_r"][0] < 1:
        out.append(("target", f"The target is {row['planned_r'][0]:.2f}R away, nearer than the stop."))
    if "oversize" in row["habits"]:
        out.append(("size", "It risks over 1.5 times your usual amount."))
    if "after_loss" in row["habits"]:
        out.append(("after_loss", "You opened it within an hour of a losing trade."))
    for i in bad:
        out.append((f"habit:{i['key']}", f"Trades like this have cost you money: {i['removed']['trades']} of them averaged "
                                         f"{i['removed']['avg_r']:+.2f}R (\"{i['title']}\")."))
    return out


async def review_open(sf, executor, calendar, notifier, base_url: str, now: datetime | None = None) -> None:
    """Refresh the remarks on open trades, and send the new ones for trades opened a short while ago."""
    now = now or datetime.now(timezone.utc)
    login = sync_state(sf).get("login")
    with sf() as db:
        live = db.scalars(select(ManualTrade).where(ManualTrade.closed_at.is_(None), ManualTrade.login == login,
                                                    ManualTrade.login != 0)).all()
    live = [t for t in live if t.entry_info or t.tries or t.symbol not in INSTRUMENTS]      # wait for the first look
    if not live:
        return
    every = await asyncio.to_thread(rows, sf)
    by_id, past = {r["id"]: r for r in every}, closed_rows(every)
    ideas = insights.suggest(past, OWN)["suggestions"] if len(past) >= insights.MIN_TRADES else []
    drops = {f["key"]: f["drop"] for f in _own_filters(past)} if ideas else {}
    cfg, tell = executor.settings(), load_settings(sf).telegram and getattr(notifier, "telegram_enabled", False)
    for t in live:
        row, inst = by_id.get(t.id), INSTRUMENTS.get(t.symbol)
        points: list[tuple[str, str]] = []
        if row is None:         # no stop and no volatility to estimate one from
            points.append(("no_stop", "It has no stop-loss."))
        else:
            points = _entry_advice(t, row, cfg, [i for i in ideas if i["key"] in drops and drops[i["key"]](row)])
            sign, at = (1 if t.direction == "BUY" else -1), cfg.breakeven_at_r or 1.0
            safe = t.current_stop is not None and (t.current_stop - t.entry) * sign >= 0
            if row["r"] >= at and not safe and t.stop_source != "assumed":
                points.append(("breakeven", f"It is up {row['r']:.1f}R and the stop is still behind the entry. Auto-trading "
                                            f"moves its stop to break-even at {at:g}R."))
        if inst is not None:
            for e in calendar.risk_for(inst, now) if calendar is not None and calendar.fetched_at else []:
                points.append((f"news:{e['title']}:{e['time'][:10]}",
                               f"High-impact news for {e['currency']}: {e['title']}, {e['time_wat']} WAT."))
            if executor.md is not None and t.entry_info:
                old = next((a for a in t.advice or [] if a["key"] == "choch"), None)
                bucket = int(now.timestamp()) // 900
                if old:
                    points.append(("choch", old["text"]))
                elif executor._checked.get(("manual", t.id)) != bucket:
                    executor._checked[("manual", t.id)] = bucket
                    try:
                        turn = await executor._direction_change(
                            {"symbol": t.symbol, "direction": t.direction, "opened_at": t.opened_at}, cfg.exit_tf)
                    except Exception as exc:
                        log.info("no structure check for manual %s: %s", t.symbol, exc)
                        turn = None
                    if turn:
                        points.append(("choch", f"Structure has turned against it: {turn}."
                                       + (" Auto-trading would close here." if cfg.exit_on_choch else "")))
        with sf() as db:
            sig = db.scalar(select(Signal).where(Signal.symbol == t.symbol, Signal.simulated.is_(False),
                                                 Signal.direction != t.direction, Signal.status.in_(("pending", "triggered")))
                            .order_by(Signal.created_at.desc()))
        if sig is not None:
            points.append((f"signal:{sig.id}", f"The platform's signal #{sig.id} on {t.symbol} points the other way: "
                                               f"{sig.direction}, score {sig.score:g}."))
        told = {a["key"] for a in t.advice or [] if a.get("told")}
        fresh = [p for p in points if p[0] not in told]
        if tell and fresh and (told or now - utc(t.opened_at) < FRESH):
            text = "\n".join([f"🔎 Your {html.escape(t.symbol)} {t.direction} at {t.entry:.6g}:",
                              *(f"• {html.escape(x)}" for _, x in fresh), f"{base_url}/manual"])
            try:
                await notifier.send_telegram(text)
                told |= {k for k, _ in fresh}
            except Exception:
                log.exception("telegram notify failed")
        with sf() as db:
            r = db.get(ManualTrade, t.id)
            if r is not None and r.closed_at is None:
                shown = {k for k, _ in points}
                r.advice = [{"key": k, "text": x, "told": k in told, "now": True} for k, x in points] + \
                    [a | {"now": False} for a in t.advice or [] if a["key"] in told - shown]
                db.commit()


def open_out(sf, account: str | None = None) -> list[dict]:
    login = sync_state(sf).get("login")
    with sf() as db:
        q = select(ManualTrade).where(ManualTrade.closed_at.is_(None)).order_by(ManualTrade.opened_at.desc())
        found = db.scalars(q.where(ManualTrade.account == account) if account else q).all()
    out = []
    for t in found:
        info = t.entry_info or {}
        out.append({"id": t.id, "symbol": t.symbol, "direction": t.direction, "account": t.account, "volume": t.volume,
                    "opened": utc(t.opened_at), "entry": t.entry, "stop": t.current_stop if t.login else t.stop, "tp": t.tp,
                    "price": t.price, "profit": t.profit, "r": result_r(t), "stop_source": t.stop_source,
                    "session": sessions.session_label(utc(t.opened_at)), "condition": info.get("condition"),
                    "trend": info.get("trend"), "setups": info.get("setups") or [], "analysed": bool(info),
                    "stale": bool(t.login) and t.login != login,
                    "advice": [a["text"] for a in t.advice or [] if a.get("now")]})
    return out
