"""Claude's strategies and the auto-trading settings that go with them ("Use Claude's strategy and settings").

Two daily-candle strategies, the only ones of about 300 rule and setting combinations that kept making money after costs
on years that were not used to choose them (docs/BACKTEST_RESULTS.md, "Claude's strategy search"):

  * index_dip: an index above its 200-day EMA closes lower three days in a row: buy. Sell on the first daily close above
    the previous day's high, after 10 trading days, or at a stop 2 daily ATRs away.
  * gold_breakout: gold closes above its highest high of 55 days and above its 200-day EMA: buy. Stop 2 daily ATRs, target
    5R, out after 20 trading days.

Nothing tested on currency pairs or oil held up, so the preset does not trade them.

Both keep trades open for days, so a setup carries `fixed_exits`: the take-profit is not moved in front of
higher-timeframe blocks, the end-of-day close does not apply, and a change of direction (CHOCH) does not close it.
Those rules were not part of what was tested.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone

import pandas as pd
from pydantic import BaseModel, Field

from ..analysis.indicators import atr, ema
from ..instruments import INSTRUMENTS, Category

INDEX_DIP, GOLD_BREAKOUT = "index_dip", "gold_breakout"
KEYS = (INDEX_DIP, GOLD_BREAKOUT)
INDICES = tuple(s for s, i in INSTRUMENTS.items() if i.category == Category.INDEX)
SYMBOLS = {INDEX_DIP: INDICES, GOLD_BREAKOUT: ("XAUUSD",)}
ALL_SYMBOLS = ("XAUUSD", *INDICES)

ENTRY_HOURS = 6             # a signal can be entered in the first hours of the next trading day, not later
CLOSE_AT = time(20, 0)      # UTC; the time stop, before the daily 17:00 New York break in summer and winter
EXIT_RULE = "d1_close_above_prev_high"
EXIT_REASON = "Daily close above the previous day's high: the dip is over."


class IndexDipParams(BaseModel):
    down_days: int = Field(3, ge=2, le=6, description="lower daily closes in a row")
    trend_ema: int = Field(200, ge=20, le=220, description="daily EMA the close must be above")
    stop_atr: float = Field(2.0, ge=0.5, le=6, description="stop this many daily ATRs from entry")
    max_days: int = Field(10, ge=1, le=60, description="close after this many trading days")
    model_config = {"extra": "forbid"}


class GoldBreakoutParams(BaseModel):
    breakout_days: int = Field(55, ge=10, le=200, description="close above the highest high of this many days")
    trend_ema: int = Field(200, ge=20, le=220, description="daily EMA the close must be above")
    stop_atr: float = Field(2.0, ge=0.5, le=6, description="stop this many daily ATRs from entry")
    target_r: float = Field(5.0, ge=1, le=20, description="take-profit in R")
    max_days: int = Field(20, ge=1, le=60, description="close after this many trading days")
    model_config = {"extra": "forbid"}


# ------------------------------------------------------------------ daily candles
def trading_days(d1: pd.DataFrame) -> pd.DataFrame:
    """One candle per trading day, Monday to Friday. Brokers open on Sunday evening and MT5 prints that as a short
    Sunday candle, which would count as a day of its own: it is joined to Monday's. Until Monday's candle has closed
    the Sunday one is left out."""
    day = d1.index.normalize()
    d1, day = d1[day.dayofweek != 5], day[day.dayofweek != 5]
    sunday = day.dayofweek == 6
    if len(d1) and sunday[-1]:
        d1, day, sunday = d1.iloc[:-1], day[:-1], sunday[:-1]
    day = day.where(~sunday, day + pd.Timedelta(days=1))
    return d1.groupby(day).agg({"open": "first", "high": "max", "low": "min", "close": "last"})


def add_days(day: pd.Timestamp, n: int) -> pd.Timestamp:
    """The trading day n weekdays after `day`."""
    return day + pd.offsets.BDay(n)


def rule_exits(d1: pd.DataFrame) -> list[pd.Timestamp]:
    """When EXIT_RULE says sell: the close times of the days that closed above the day before's high."""
    d = trading_days(d1)
    hit = d["close"] > d["high"].shift()
    return [t + pd.Timedelta(days=1) for t in d.index[hit]]


def backtest_exits(s, data: dict[str, pd.DataFrame], t: pd.Timestamp) -> dict:
    """What monitor.step needs to close setup `s`, signalled at t, by its own rules ({} for other strategies)."""
    if not s.fixed_exits:
        return {}
    out: dict = {"fixed_exits": True}
    if s.exit_rule == EXIT_RULE:
        end = pd.Timestamp(s.close_by) + pd.Timedelta(days=1)
        at = [x for x in rule_exits(data["D1"].loc[:end]) if x > t]
        out |= {"flips": [(x, x) for x in at], "flip_reason": EXIT_REASON}
    return out


# ------------------------------------------------------------------ setups
def _day_setup(ctx, frames, p: dict) -> tuple[pd.DataFrame, float] | None:
    """(daily candles, ATR) when a daily signal can be entered now and the trend is up, else None."""
    if frames.get("D1") is None:
        return None
    d = trading_days(frames["D1"])
    if len(d) < max(p["trend_ema"], p.get("breakout_days", 0)) + 5:
        return None
    opens = add_days(d.index[-1], 1)
    if not opens <= pd.Timestamp(ctx.now) < opens + pd.Timedelta(hours=ENTRY_HOURS):
        return None         # signals are taken at the start of the next trading day; older candles are stale
    if float(d["close"].iloc[-1]) <= float(ema(d["close"], p["trend_ema"]).iloc[-1]):
        return None
    a = float(atr(d).iloc[-1])
    return (d, a) if a > 0 else None


def _setup(ctx, d: pd.DataFrame, name: str, stop_dist: float, target_r: float, max_days: int, **kw):
    from .setups import Setup
    entry = ctx.price
    stop, tp = round(entry - stop_dist, 10), round(entry + target_r * stop_dist, 10)
    day = add_days(d.index[-1], max_days)
    s = Setup(ctx.inst.symbol, "BUY", name, "market", "actionable", entry, (entry, entry), stop, [tp, tp, tp],
              [kw.pop("target_text")] + ["Same as TP1 (single target)"] * 2, "D1", ctx.price, **kw)
    s.expiry = ctx.now + timedelta(hours=1)
    s.close_by = datetime.combine(day.date(), CLOSE_AT, timezone.utc)
    s.close_reason = f"Time stop: {max_days} trading days."
    s.tp_weights = [1.0, 0.0, 0.0]
    s.min_rr = min(2.0, target_r) * 0.99        # the target is a fixed multiple of the risk; allow for rounding
    s.fixed_exits = True
    return s


def index_dip(ctx, direction: str, frames, params: dict | None = None):
    p = IndexDipParams(**(params or {})).model_dump()
    if direction != "BUY" or ctx.inst.symbol not in INDICES:
        return None
    got = _day_setup(ctx, frames, p)
    if got is None:
        return None
    d, a = got
    n = p["down_days"]
    if not (d["close"].diff().iloc[-n:] < 0).all():
        return None
    s = _setup(ctx, d, "Index dip", p["stop_atr"] * a, 3.0, p["max_days"],
               target_text="Safety target at 3R; the trade normally closes on the daily exit rule first",
               technical=[f"Daily uptrend: close {d['close'].iloc[-1]:.6g} above the {p['trend_ema']}-day EMA",
                          f"{n} lower daily closes in a row",
                          f"Stop {p['stop_atr']:g} daily ATRs away (ATR {a:.5g})",
                          "Exit: first daily close above the previous day's high"],
               confirmation=f"Confirmed: the {n}th lower daily close.",
               invalidation="The stop, or the time stop if the exit rule has not fired.")
    s.exit_rule = EXIT_RULE
    return s


def gold_breakout(ctx, direction: str, frames, params: dict | None = None):
    p = GoldBreakoutParams(**(params or {})).model_dump()
    if direction != "BUY" or ctx.inst.symbol not in SYMBOLS[GOLD_BREAKOUT]:
        return None
    got = _day_setup(ctx, frames, p)
    if got is None:
        return None
    d, a = got
    n = p["breakout_days"]
    top = float(d["high"].iloc[-n - 1:-1].max())
    if float(d["close"].iloc[-1]) <= top:
        return None
    return _setup(ctx, d, "Gold breakout", p["stop_atr"] * a, p["target_r"], p["max_days"],
                  target_text=f"Fixed {p['target_r']:g}R",
                  technical=[f"Daily close {d['close'].iloc[-1]:.6g} above the highest high of the last {n} days ({top:.6g})",
                             f"Daily uptrend: above the {p['trend_ema']}-day EMA",
                             f"Stop {p['stop_atr']:g} daily ATRs away (ATR {a:.5g})"],
                  confirmation="Confirmed: the daily candle closed above the range.",
                  invalidation="The stop, or the time stop.")


BUILDERS = {INDEX_DIP: index_dip, GOLD_BREAKOUT: gold_breakout}


@dataclass
class _Glance:
    """The part of setups.Context the builders above read."""
    inst: object
    now: datetime
    price: float


def nothing_today(active, inst, d1: pd.DataFrame, t: pd.Timestamp) -> bool:
    """True when only these strategies are being tested and none has a signal at t, so a backtest can skip the full
    analysis of that hour. d1: candles closed by t."""
    if active.custom or not active.builtins or not set(active.builtins) <= set(KEYS) or not len(d1):
        return False
    ctx = _Glance(inst, t.to_pydatetime(), float(d1["close"].iloc[-1]))
    return all(BUILDERS[k](ctx, "BUY", {"D1": d1}, active.builtin_params.get(k)) is None for k in active.builtins)


# ------------------------------------------------------------------ the preset
def preset(risk_pct: float) -> dict:
    """Auto-trading settings (ExecSettings fields) used while the preset is on. What is not listed stays yours: the
    maximum risk amount, no-trade times and dates, breakeven buffer and signal age."""
    return {
        "risk_pct": risk_pct, "min_score": 0, "strategy_min_scores": {k: 0 for k in KEYS},
        "max_trades_per_day": 3, "max_open_trades": 3, "daily_loss_pct": max(4.0, 4 * risk_pct),
        "all_symbols": False, "symbols": list(ALL_SYMBOLS), "commodities": False,
        "all_strategies": False, "strategies": [], "pair_strategies": {sym: [k] for k in KEYS for sym in SYMBOLS[k]},
        "session_filter": False, "skip_stretched": False, "exit_on_choch": False, "breakeven_at_r": 0.0,
        "partial_tp1": False, "take_profit": "tp1",
    }


# Results of the search, in R after costs, from the research run described in docs/BACKTEST_RESULTS.md.
RESULTS = [
    {"strategy": "Index dip", "chosen_on": {"trades": 915, "win_rate": 0.71, "avg_r": 0.10, "profit_factor": 1.48},
     "unseen": {"trades": 366, "win_rate": 0.67, "avg_r": 0.07, "profit_factor": 1.28}},
    {"strategy": "Gold breakout", "chosen_on": {"trades": 84, "win_rate": 0.42, "avg_r": 0.38, "profit_factor": 1.60},
     "unseen": {"trades": 24, "win_rate": 0.54, "avg_r": 0.60, "profit_factor": 2.67}},
]
