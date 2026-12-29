"""Signal lifecycle monitor and theoretical trade journal.

Runs every few minutes. Walks completed candles forward in time from where it last
stopped (no look-ahead) and records: entry triggered, TP1/TP2/TP3, stop-loss,
invalidation and expiry, plus maximum favourable/adverse excursion in R.

Hypothetical outcome convention (documented in docs/ARCHITECTURE.md):
  * one third of the position closes at each TP;
  * after TP1 the stop on the remainder moves to break-even (or earlier, once price reaches +be_r R,
    when the strategy sets be_r in the payload);
  * if a candle touches both stop and target, the stop is assumed first (conservative);
  * a triggered trade still open after 5 days is closed at the last close ("time exit");
  * with the end-of-day rule on, a currency trade is closed at the open of the first candle at or
    after its close_by time (payload), and an unfilled order is cancelled.
This is theoretical signal performance, not executed trading performance.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import pandas as pd
from sqlalchemy import select

from ..data.base import DataUnavailable
from ..data.service import MarketData
from ..db.models import Signal, SignalEvent
from ..instruments import INSTRUMENTS
from . import claude_picks

log = logging.getLogger(__name__)
MAX_OPEN = timedelta(days=5)


def _r(sig: Signal, price: float) -> float:
    risk = abs(sig.entry - sig.stop)
    sign = 1 if sig.direction == "BUY" else -1
    return (price - sig.entry) * sign / risk if risk else 0.0


def step(sig: Signal, candles: pd.DataFrame, now: datetime) -> list[tuple[str, float | None, str]]:
    """Advance a signal through new candles. Mutates sig; returns emitted events."""
    out: list[tuple[str, float | None, str]] = []
    buy = sig.direction == "BUY"
    targets = [sig.tp1, sig.tp2, sig.tp3]
    be_r = (sig.payload or {}).get("be_r")
    # Backtests with auto-trading's exits (engine/exits.py) or a full auto-trading run (engine/auto_backtest.py) set
    # these; live signals never do.
    be_price = (sig.payload or {}).get("be_price", sig.entry)   # where the stop goes at break-even
    # An order resting at the broker: it fills whenever price reaches it (also in the candle that goes on to the
    # stop), nothing but its expiry cancels it, and the position has no 5-day time exit.
    broker = (sig.payload or {}).get("broker_order", False)
    be_after_tp1 = (sig.payload or {}).get("be_after_tp1", True)
    miss = (sig.payload or {}).get("miss_price", sig.tp1)       # reaching this before the entry = setup missed
    flips = (sig.payload or {}).get("flips") or []              # changes of direction: (candle open, candle close)
    flip_reason = (sig.payload or {}).get("flip_reason") or "Closed early on a change of direction (CHOCH)."
    # A strategy with its own time stop in days (engine/claude_picks.py) is not cut at five.
    no_time_exit = broker or (sig.payload or {}).get("fixed_exits", False)
    be_moved = (be_after_tp1 and sig.max_tp_hit >= 1) or (be_r is not None and sig.status == "triggered" and sig.mfe >= be_r)
    stop_now = be_price if be_moved else sig.stop

    weights = (sig.payload or {}).get("tp_weights") or [1 / 3, 1 / 3, 1 / 3]

    def close(kind: str, price: float, reason: str, ts):
        # Realised R: each TP already hit closes its share (thirds unless the strategy says otherwise),
        # the remainder closes at `price`.
        hit = sig.max_tp_hit
        realised = sum(weights[i] * _r(sig, targets[i]) for i in range(hit))
        remaining = 1 - sum(weights[:hit])
        sig.outcome_r = round(realised + remaining * _r(sig, price), 3)
        sig.closed_at = ts
        sig.outcome_reason = reason
        if kind != "tp3":  # the tp3 event was already emitted by the target loop
            out.append((kind, price, reason))

    cb = (sig.payload or {}).get("close_by")
    close_by = datetime.fromisoformat(cb) if isinstance(cb, str) else cb

    for ts, c in candles.iterrows():
        ts = ts.to_pydatetime()
        hi, lo = float(c["high"]), float(c["low"])
        if close_by is not None and ts >= close_by and sig.status in ("pending", "triggered"):
            if sig.status == "pending":
                sig.status, sig.closed_at = "expired", ts
                sig.outcome_reason = "Entry not filled before the end of the trading day."
                out.append(("expired", float(c["open"]), sig.outcome_reason))
            else:
                sig.status = f"tp{sig.max_tp_hit}" if sig.max_tp_hit else "closed"
                close("expired", float(c["open"]), (sig.payload or {}).get("close_reason")
                      or "Closed before the end of the trading day (17:00 New York).", ts)
            break
        if sig.status == "triggered" and any(seen >= sig.triggered_at and done <= ts for seen, done in flips):
            sig.status = f"tp{sig.max_tp_hit}" if sig.max_tp_hit else "closed"
            close("expired", float(c["open"]), flip_reason, ts)
            break
        if sig.status == "pending":
            if ts >= sig.expires_at:
                sig.status, sig.closed_at = "expired", ts
                sig.outcome_reason = "Entry not reached before expiry."
                out.append(("expired", float(c["close"]), sig.outcome_reason))
                break
            stop_breached = lo <= sig.stop if buy else hi >= sig.stop
            entry_hit = (lo <= sig.entry if sig.order_type == "limit" else hi >= sig.entry) if buy else \
                        (hi >= sig.entry if sig.order_type == "limit" else lo <= sig.entry)
            tp1_first = hi >= miss if buy else lo <= miss
            if entry_hit and (broker or not stop_breached):
                sig.status, sig.triggered_at = "triggered", ts
                out.append(("triggered", sig.entry, "Entry price reached."))
            elif stop_breached and not broker:
                sig.status, sig.closed_at = "invalidated", ts
                sig.outcome_reason = "Price breached the invalidation level before entry."
                out.append(("invalidated", sig.stop, sig.outcome_reason))
                break
            elif tp1_first and not broker:
                sig.status, sig.closed_at = "invalidated", ts
                sig.outcome_reason = "Price reached TP1 without filling the entry: setup missed, do not chase."
                out.append(("invalidated", miss, sig.outcome_reason))
                break
            else:
                continue
        if sig.status == "triggered":
            fav = hi if buy else lo
            adv = lo if buy else hi
            sig.mfe = round(max(sig.mfe, _r(sig, fav)), 3)
            sig.mae = round(min(sig.mae, _r(sig, adv)), 3)
            if (adv <= stop_now) if buy else (adv >= stop_now):
                sig.status = "stopped"
                reason = (("Stopped at break-even" if stop_now == be_price else "Stop-loss hit")
                          + (" after TP1." if sig.max_tp_hit else "."))
                close("stopped", stop_now, reason, ts)
                break
            for i in range(sig.max_tp_hit, 3):
                if (hi >= targets[i]) if buy else (lo <= targets[i]):
                    sig.max_tp_hit = i + 1
                    out.append((f"tp{i + 1}", targets[i], f"TP{i + 1} reached."))
                    if be_after_tp1:
                        stop_now = be_price
                else:
                    break
            if be_r is not None and sig.mfe >= be_r:
                stop_now = be_price           # break-even trigger: applies from the next candle (stop checked first)
            if sig.max_tp_hit == 3:
                sig.status = "tp3"
                close("tp3", sig.tp3, "All targets reached.", ts)
                break
            if sig.triggered_at and not no_time_exit and ts - sig.triggered_at > MAX_OPEN:
                sig.status = f"tp{sig.max_tp_hit}" if sig.max_tp_hit else "closed"
                close("expired", float(c["close"]), "Time exit after 5 days.", ts)
                break
    return out


async def run_monitor(md: MarketData, session_factory, notifier=None, account_risk: float = 50.0) -> list[dict]:
    """Advance every open signal. Each signal is saved on its own, so one that fails cannot undo or stop the others,
    and candles are fetched with no transaction open: SQLite allows one writer at a time, and a lock held while
    waiting for the broker makes the hourly scan fail with "database is locked"."""
    now = datetime.now(timezone.utc)
    results = []
    with session_factory() as db:
        sigs = list(db.scalars(select(Signal).where(Signal.status.in_(["pending", "triggered"])).order_by(Signal.id)))
    for sig in sigs:
        try:
            results += await _advance(md, session_factory, sig, now, notifier, account_risk)
        except DataUnavailable as exc:
            log.warning("monitor: no data for %s: %s", sig.symbol, exc)
        except Exception:
            log.exception("monitor: signal %s (%s) failed", sig.id, sig.symbol)
    if notifier:
        await notifier.flush(session_factory)
    return results


async def _advance(md: MarketData, session_factory, seen: Signal, now: datetime, notifier, account_risk: float) -> list[dict]:
    inst = INSTRUMENTS.get(seen.symbol)
    if inst is None:      # e.g. a futures contract the exchange has delisted
        log.warning("monitor: %s (signal %s) is no longer listed; skipped", seen.symbol, seen.id)
        return []
    age = now - seen.created_at.replace(tzinfo=seen.created_at.tzinfo or timezone.utc)
    hours = int(age.total_seconds() // 3600) + 2
    tf, count = ("M5", 300) if age < timedelta(hours=24) else ("M15", 500) if age < timedelta(days=5) \
        else ("H1", min(max(hours, 200), 1000))
    cs = await md.candles(inst, tf, count)
    exits = {}
    if (seen.payload or {}).get("exit_rule") == claude_picks.EXIT_RULE:
        d1 = await md.candles(inst, "D1", 40)
        created = pd.Timestamp(seen.created_at.replace(tzinfo=seen.created_at.tzinfo or timezone.utc))
        exits = {"flips": [(x, x) for x in claude_picks.rule_exits(d1.df) if x > created],
                 "flip_reason": claude_picks.EXIT_REASON}

    # No await below: the write transaction is as short as it can be.
    with session_factory() as db:
        sig = db.get(Signal, seen.id)
        if sig is None or sig.status not in ("pending", "triggered"):
            return []     # replaced by a confirmed setup while the candles were loading
        last = (sig.payload or {}).get("monitor_last_ts")
        start = pd.Timestamp(last) if last else pd.Timestamp(sig.created_at)
        if start.tzinfo is None:
            start = start.tz_localize("UTC")
        new = cs.df[cs.df.index > start]
        if new.empty:
            return []
        # make stored datetimes tz-aware for comparisons
        for attr in ("expires_at", "triggered_at", "created_at"):
            v = getattr(sig, attr)
            if v is not None and v.tzinfo is None:
                setattr(sig, attr, v.replace(tzinfo=timezone.utc))
        own = sig.payload or {}
        sig.payload = {**own, **exits}
        events = step(sig, new, now)
        sig.payload = {**own, "monitor_last_ts": new.index[-1].isoformat()}
        if sig.outcome_r is not None:
            sig.outcome_pnl = round(sig.outcome_r * account_risk, 2)
        for kind, price, note in events:
            sig.events.append(SignalEvent(kind=kind, price=price, note=note))
        db.commit()
        if notifier and not sig.simulated:
            for kind, _, _ in events:
                notifier.queue(sig.id, kind)
        return [{"signal_id": sig.id, "symbol": sig.symbol, "event": kind, "price": price} for kind, price, _ in events]
