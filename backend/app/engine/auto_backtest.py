"""Backtest of the auto-trading settings as a whole: which signals would have been traded, how big, and how they closed.

Two steps, because the limits are account-wide:
  1. run_symbol() walks one pair hour by hour like the live scanner and simulates every signal it would have published,
     with auto-trading's own exits. Checks that need only the signal are made here: strategy, trading hours, score,
     overbought/oversold, price at the entry.
  2. trade_account() goes through the signals of all pairs in time order, as the executor does (app/execution.py), and
     applies trades per day, open trades, one trade per pair, the daily loss limit, the losing-streak rule and the lot
     size, on a balance that moves with each close.

A signal that is not traded keeps the reason and what it would have made, so the cost of a setting can be seen.
The rules themselves are not repeated here where the live code has them as functions (ExecSettings, engine/exits.py).
"""
from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from ..analysis import structure
from ..data.base import TF_MINUTES, resample
from ..execution import ExecSettings
from ..instruments import Instrument
from ..instruments import get as get_inst
from . import backtest as bt
from . import claude_picks, exits, sessions
from .risk import rr
from .setups import classify, generate, market_condition, stretched_against

BAR = pd.Timedelta(minutes=15)
SLIP_PIPS = 2.0     # entry slippage a market order allows (20 points): room the bridge leaves under max_risk_amount

# Why a signal was not traded, in the order the executor checks.
STRATEGY = "Strategy not chosen for this pair"
HOURS = "Outside your trading hours, or in a no-trade time"
SCORE = "Score below your minimum"
STRETCHED = "Overbought buy or oversold sell"
DAY_TRADES = "Trades per day reached"
OPEN_TRADES = "Open trades limit reached"
SAME_PAIR = "Already in a trade on this pair"
DAY_LOSS = "Daily loss limit reached"
DRIFT = "Price already too far past the entry"
RR_NOW = "R:R too low at the price the order would fill"
STREAK = "Strategy stops for the day after losses in a row"
PASSED = "Limit or stop price already passed"
TOO_SMALL = "Risk too small for the minimum lot"
EMPTY = "Account empty"
SCAN_CAP = "More signals in one scan than are published"


@dataclass
class AutoRun:
    """BTConfig.auto, as a dict (it is sent to the worker process)."""
    settings: dict                      # ExecSettings.model_dump()
    tz: str = "Africa/Lagos"
    publish_min: float = 75
    publish_min_crypto: float = 80
    max_per_scan: int = 5


@dataclass
class Leg:
    """One MT5 position of a trade: the whole of it, or the part closed at TP1 / the rest."""
    gross_r: float
    closed: str | None      # start of the M15 candle it closed in; None = still open when the data ended
    at_open: bool           # closed at that candle's open (change of direction, end of day), not during it
    status: str
    reason: str
    hit: bool               # closed at its take-profit

    @property
    def gone(self) -> pd.Timestamp | None:
        """When the position is certainly closed."""
        return None if self.closed is None else pd.Timestamp(self.closed) + (pd.Timedelta(0) if self.at_open else BAR)


@dataclass
class Candidate:
    trade: bt.BTTrade
    rest: Leg
    part: Leg | None = None             # the TP1 part, when the settings split the position
    entry_block: str | None = None      # price at the entry fails a check the executor makes after the account limits
    order_block: str | None = None      # the bridge would refuse the order
    size_mult: float = 1.0
    loss_streak: dict | None = None
    slip: float = 0.0                   # price distance a market order may slip at the entry; 0 for limit and stop orders


# ------------------------------------------------------------------ step 1: one pair
def _flip_candles(data: dict[str, pd.DataFrame], tf: str) -> dict[str, list[pd.Timestamp]]:
    """Open times of the `tf` candles that printed a CHOCH, by the trade direction they go against. The structure
    engine walks candle by candle, so each event only uses candles up to its own."""
    src = {"M30": "M15", "H4": "H1"}.get(tf, tf)
    df = data[src] if src == tf else resample(data[src], tf, src)
    out: dict[str, list[pd.Timestamp]] = {"BUY": [], "SELL": []}
    for e in structure.analyse(df).events:
        if e.kind == "CHOCH":
            out["BUY" if e.direction == "bearish" else "SELL"].append(pd.Timestamp(e.time))
    return out


def _leg(tr: bt.BTTrade, target: float, order_type: str, after: pd.DataFrame, t: datetime, expiry: datetime,
         close_by: datetime | None, extra: dict) -> tuple[Leg, bt.BTTrade]:
    """Simulate one position with a single take-profit."""
    x = replace(tr, targets=[target] * 3, cost_r=0.0)
    bt.simulate_trade(x, order_type, after, t, expiry, close_by, {**extra, "tp_weights": [1.0, 0.0, 0.0]})
    at_open = x.status in ("expired", "closed")
    return Leg(x.gross_r, x.closed, at_open, x.status, x.reason, x.status == "tp3"), x


def simulate(s, cfg: ExecSettings, rules, inst: Instrument, tr: bt.BTTrade, after: pd.DataFrame, t: pd.Timestamp,
             spread: float, flips: dict[str, list[pd.Timestamp]], own: dict | None = None) -> Candidate:
    """Close setup `s` the way the executor would, as the MT5 positions it would place.
    own: claude_picks.backtest_exits(), for a strategy that closes only by its own rules."""
    now, sign = t.to_pydatetime(), 1 if s.direction == "BUY" else -1
    risk = abs(s.entry - s.stop)
    plan = exits.strategy_exits({"tp_weights": s.tp_weights, "be_r": s.be_r, "close_by": s.close_by,
                                 "close_reason": s.close_reason}, s.entry, s.stop, s.targets) if s.follow_exits else None
    aim = exits.targets(cfg, s.direction, s.entry, s.stop, s.targets, bool(s.tp_capped), plan)
    # The executor closes at the end of the trading day, and at the strategy's own time only when it follows its exits.
    close_by, why = rules.close_by(inst, now) if rules and not s.fixed_exits else None, None
    if plan and plan["close_by"] is not None and (close_by is None or plan["close_by"] < close_by):
        close_by, why = plan["close_by"], plan["close_reason"]
    extra = {"broker_order": True, "be_after_tp1": False, "close_reason": why}
    be = (plan["be_r"] if plan else cfg.breakeven_at_r) or 0
    if be > 0:
        gap = spread + cfg.breakeven_buffer_pips * inst.pip_size
        # MT5 refuses a stop beyond the price, so the move waits until price is past the new stop.
        extra |= {"be_price": s.entry + sign * gap, "be_r": max(be, gap / risk)}
    if s.fixed_exits:
        extra |= own or {}
    elif cfg.exit_on_choch:
        bar = pd.Timedelta(minutes=TF_MINUTES[cfg.exit_tf])
        against = [x for x in flips[s.direction] if x >= t]
        # Any of them can close the trade while the order may still be waiting; after expiry only the next one can.
        n = sum(1 for x in against if x < pd.Timestamp(s.expiry)) + 1
        extra["flips"] = [(x, x + bar) for x in against[:n]]
    rest, whole = _leg(tr, aim.final, s.order_type, after, now, s.expiry, close_by, extra)
    part = _leg(tr, aim.part, s.order_type, after, now, s.expiry, close_by, extra)[0] if aim.part is not None else None
    for k in ("triggered", "filled", "mfe", "mae"):
        setattr(tr, k, getattr(whole, k))
    c = Candidate(tr, rest, part, size_mult=min(max(s.size_mult or 1.0, 0.0), 1.0), loss_streak=s.loss_streak,
                  slip=0.0 if s.order_type in ("limit", "stop") else SLIP_PIPS * inst.pip_size)
    if part is None:
        tr.targets = [aim.final] * 3
    else:
        tr.targets = [aim.part, aim.final, aim.final]
    tr.rr = [rr(s.entry, s.stop, x) for x in tr.targets]
    settle(c, cfg.partial_tp1_pct / 100 if part else 0.0)
    return c


def settle(c: Candidate, share: float) -> None:
    """Write the trade's result with `share` of the position closed at TP1 (0 = not split)."""
    tr, rest, part = c.trade, c.rest, c.part
    tr.status, tr.closed, tr.reason, tr.gross_r = rest.status, rest.closed, rest.reason, rest.gross_r
    tr.tp1_share = round(share, 4) if share and part else None
    if part and share:
        tr.gross_r = round(share * part.gross_r + (1 - share) * rest.gross_r, 3)
        if part.hit and rest.status == "stopped":
            tr.reason = rest.reason.rstrip(".") + " after TP1."
    elif part:
        tr.targets = [tr.targets[2]] * 3
        tr.rr = [tr.rr[2]] * 3
    tr.net_r = round(tr.gross_r - (tr.cost_r if tr.triggered else 0), 3)


def _entry_checks(s, cfg: ExecSettings, price: float, spread: float, min_rr: float) -> tuple[str | None, str | None]:
    """(executor's reason, bridge's reason) not to place the order at the price at t, spread included."""
    sign = 1 if s.direction == "BUY" else -1
    risk = abs(s.entry - s.stop)
    px = price + sign * spread / 2
    if s.order_type not in ("limit", "stop"):
        if (px - s.entry) * sign / risk > cfg.max_entry_drift_r or (px - s.stop) * sign <= 0:
            return DRIFT, None
        return (RR_NOW if min_rr and (s.targets[0] - px) * sign / ((px - s.stop) * sign) < min_rr else None), None
    beyond = (px - s.entry) * sign          # > 0: the market is above a buy order's price
    return None, PASSED if (beyond <= 0 if s.order_type == "limit" else beyond >= 0) else None


def run_symbol(inst: Instrument, data: dict[str, pd.DataFrame], cfg: bt.BTConfig,
               progress: bt.Progress | None = None) -> list[Candidate]:
    """Every signal the hourly scan would have published on this pair, with its simulated result."""
    from .strategies import StrategySet
    from .trade_rules import TradeRules
    run = AutoRun(**cfg.auto)
    ex = ExecSettings.model_validate(run.settings)
    tz = ZoneInfo(run.tz)
    active = StrategySet.from_config(cfg.strategies)
    rules = TradeRules.model_validate(cfg.rules) if cfg.rules is not None else None
    floor = run.publish_min_crypto if inst.is_crypto else run.publish_min
    flips = _flip_candles(data, ex.exit_tf) if ex.exit_on_choch else {}
    m15 = data["M15"]
    times = (data["H1"].loc[cfg.start:cfg.end].index + pd.Timedelta(hours=1))[:: cfg.step_hours]
    live: dict[str, pd.Timestamp | None] = {}       # idea -> when its published signal ended (None = still open)
    out: list[Candidate] = []
    next_check = 0.0
    memo: dict = {}
    for k, t in enumerate(times):
        if progress is not None:
            if time.monotonic() >= next_check:
                if progress.cancelled():
                    raise bt.BacktestCancelled(f"run {progress.run_id} was cancelled")
                next_check = time.monotonic() + bt.CANCEL_CHECK_S
            if k % 10 == 0:
                progress(k / len(times))
        now = t.to_pydatetime()
        # Outside every session the hourly job looks for setups on crypto only.
        if not sessions.market_open(inst, now) or not (inst.trades_24_7 or sessions.active_sessions(now)):
            continue
        seen = bt.scan_at(inst, data, cfg, active, rules, t, memo)
        if seen is None:
            continue
        ctx, frames = seen
        # The scanner takes one idea per pair: the best one that may be published, confirmed or not.
        s = next((x for x in generate(ctx, frames, active) if x.rejected_reason is None
                  and x.score >= min(floor, ex.strategy_min_scores.get(x.strategy, floor))), None)
        if s is None or s.status != "actionable":
            continue
        key = s.dedupe_key
        if key in live and (live[key] is None or live[key] > t):
            continue                # the same idea is still live: not published again
        spread = ctx.spread or 0.0
        after = m15.loc[t:]
        tr = bt.BTTrade(inst.symbol, t.isoformat(), s.direction, s.setup_type, s.entry_timeframe, s.session, s.score,
                        classify(s.score), s.score_breakdown, market_condition(ctx.mtf.indicators), s.entry, s.stop,
                        s.targets, s.rr)
        # How long the published signal itself stays open, by its own targets.
        sig = replace(tr)
        own = claude_picks.backtest_exits(s, data, t)
        bt.simulate_trade(sig, s.order_type, after, now, s.expiry, s.close_by,
                          {"tp_weights": s.tp_weights, "close_reason": s.close_reason, "be_r": s.be_r, **own})
        live[key] = pd.Timestamp(sig.closed) + BAR if sig.closed else None

        tr.cost_r = round(bt._cost_r(inst, s.entry, s.stop, cfg), 3)
        c = simulate(s, ex, rules, inst, tr, after, t, spread, flips, own)
        if ex.strategy_block(inst.symbol, s.strategy):
            tr.skip = STRATEGY
        elif ex.time_block(now + timedelta(minutes=1), tz):         # the scan runs a minute past the hour
            tr.skip = HOURS
        elif s.score < ex.min_score_for(s.strategy):
            tr.skip = SCORE
        elif ex.skip_stretched and (s.rsi_state is None or stretched_against(s.direction, s.rsi_state)):
            tr.skip = STRETCHED
        c.entry_block, c.order_block = _entry_checks(s, ex, ctx.price, spread,
                                                     s.min_rr if s.min_rr is not None else cfg.risk.min_rr)
        out.append(c)
        if progress is not None:
            if tr.skip is None:
                progress.trade(tr)
            progress.chart(tr, bt.chart_snapshot(m15, ctx.mtf, ctx.levels, t, tr))
    return out


# ------------------------------------------------------------------ step 2: the account
@dataclass
class _Position:
    c: Candidate
    lots: float
    usd_per_r: float            # what 1R on the whole position is worth
    share: float                # closed at TP1
    opened: pd.Timestamp        # when the order was placed
    banked_at: pd.Timestamp | None = None
    banked: float = 0.0         # profit already taken at TP1
    profit: float = 0.0         # whole trade, once closed
    closed_at: pd.Timestamp | None = None


@dataclass
class Account:
    balance: float
    peak: float = 0.0
    max_dd: float = 0.0
    max_dd_pct: float = 0.0
    working: list[_Position] = field(default_factory=list)
    done: list[_Position] = field(default_factory=list)

    def __post_init__(self):
        self.peak = self.balance

    def _book(self, amount: float) -> None:
        self.balance += amount
        self.peak = max(self.peak, self.balance)
        self.max_dd = max(self.max_dd, self.peak - self.balance)
        if self.peak > 0:
            self.max_dd_pct = max(self.max_dd_pct, (self.peak - self.balance) / self.peak * 100)

    def settle(self, until: pd.Timestamp | None) -> None:
        """Book everything that closed by `until`, in time order. None = the end of the data, open trades included."""
        end = pd.Timestamp.max.tz_localize("UTC")
        events = []
        for p in self.working:
            gone = p.c.rest.gone or end
            if p.share and p.banked_at is None and p.c.part.gone is not None and p.c.part.gone < gone:
                events.append((p.c.part.gone, 0, id(p), p))
            events.append((gone, 1, id(p), p))
        for at, last, _, p in sorted(e for e in events if until is None or e[0] <= until):
            tr = p.c.trade
            cost = tr.cost_r if tr.triggered else 0.0
            if not last:
                p.banked = p.share * (p.c.part.gross_r - cost) * p.usd_per_r
                p.banked_at = at
                self._book(p.banked)
                continue
            p.profit = (tr.gross_r - cost) * p.usd_per_r if tr.triggered else 0.0
            self._book(p.profit - p.banked)
            p.closed_at = at
            tr.pnl = round(p.profit, 2) if tr.triggered else None
            tr.balance = round(self.balance, 2) if tr.triggered else None
            self.working.remove(p)
            self.done.append(p)

    def floating(self, t: pd.Timestamp, closes: dict[str, pd.Series]) -> float:
        """Open profit or loss at t, from the last closed M15 candle."""
        total = 0.0
        for p in self.working:
            tr = p.c.trade
            if not tr.filled or pd.Timestamp(tr.filled) >= t:
                continue
            px = closes[tr.symbol].loc[:t - BAR]
            if len(px):
                r = (float(px.iloc[-1]) - tr.entry) * (1 if tr.direction == "BUY" else -1) / abs(tr.entry - tr.stop)
                total += (r - tr.cost_r) * p.usd_per_r * (1 - p.share if p.banked_at is not None else 1)
        return total


def _split_lots(lots: float, share: float) -> float:
    """Lots of the TP1 part, as the bridge rounds them; 0 when the position is too small to split."""
    if not share or lots < 2 * bt.LOT_STEP - 1e-9:
        return 0.0
    part = math.floor(lots * share / bt.LOT_STEP + 0.5 + 1e-9) * bt.LOT_STEP
    return min(max(part, bt.LOT_STEP), lots - bt.LOT_STEP)


def trade_account(cands: list[Candidate], ex: ExecSettings, capital: float, closes: dict[str, pd.Series],
                  tz: str = "Africa/Lagos", max_per_scan: int = 5) -> dict:
    """Trade the signals of all pairs in time order on one account. Marks each trade published or skipped and fills
    its lots, pnl and balance. Returns the account summary (same shape as backtest.simulate_account)."""
    acc, zone = Account(capital), ZoneInfo(tz)
    unsplit = 0
    at, taken = None, 0
    for c in sorted(cands, key=lambda c: (c.trade.time, -c.trade.score)):
        tr = c.trade
        t = pd.Timestamp(tr.time)
        at, taken = tr.time, (taken + 1 if tr.time == at else 1)
        acc.settle(t)
        if taken > max_per_scan:
            tr.skip = SCAN_CAP
            continue
        if tr.skip:
            continue
        day = t.tz_convert(zone).normalize()
        today = sum(1 for p in acc.working + acc.done if p.opened >= day)
        closed = sorted((p for p in acc.done if p.closed_at >= day), key=lambda p: p.closed_at, reverse=True)
        realised = sum(p.profit for p in closed) + sum(p.banked for p in acc.working if p.banked_at and p.banked_at >= day)
        streak = next((i for i, p in enumerate(closed) if p.profit >= 0), len(closed))
        rule = c.loss_streak or {}
        on_streak = bool(rule.get("after")) and streak >= rule["after"]
        if today >= ex.max_trades_per_day:
            tr.skip = DAY_TRADES
        elif len(acc.working) >= ex.max_open_trades:
            tr.skip = OPEN_TRADES
        elif any(p.c.trade.symbol == tr.symbol for p in acc.working):
            tr.skip = SAME_PAIR
        elif acc.balance <= 0:
            tr.skip = EMPTY
        elif realised + acc.floating(t, closes) <= -acc.balance * ex.daily_loss_pct / 100:
            tr.skip = DAY_LOSS
        elif c.entry_block:
            tr.skip = c.entry_block
        elif on_streak and rule.get("action") == "stop":
            tr.skip = STREAK
        elif c.order_block:
            tr.skip = c.order_block
        if tr.skip:
            continue
        size = c.size_mult * (0.5 if on_streak and rule.get("action") == "half_size" else 1.0)
        unit = bt.usd_per_price_unit(get_inst(tr.symbol), tr.entry)
        dist = abs(tr.entry - tr.stop)
        per_lot = dist * unit
        raw = ex.risk_money(acc.balance, size) / per_lot
        if ex.max_risk_amount:
            raw = min(raw, ex.max_risk_amount / ((dist + c.slip) * unit))
        lots = math.floor(raw / bt.LOT_STEP + 1e-6) * bt.LOT_STEP
        if lots <= 0:
            tr.skip = TOO_SMALL
            continue
        share = 0.0
        if c.part is not None:
            share = _split_lots(lots, ex.partial_tp1_pct / 100) / lots
            unsplit += not share
            settle(c, share)
        tr.published, tr.lots = True, round(lots, 2)
        acc.working.append(_Position(c, lots, per_lot * lots, share, t))
    acc.settle(None)
    filled = [p for p in acc.done if p.c.trade.triggered]
    pnls = [p.profit for p in filled]
    return {
        "starting_capital": round(capital, 2), "currency": "USD", "sizing": f"{ex.risk_pct:g}% of balance per trade"
        + (f", at most {ex.max_risk_amount:g}" if ex.max_risk_amount else ""),
        "lot_size": None, "risk_per_trade_pct": ex.risk_pct, "trades": len(filled),
        "skipped_too_small": sum(1 for c in cands if c.trade.skip == TOO_SMALL), "unsplit": unsplit,
        "blown": acc.balance <= 0, "final_balance": round(acc.balance, 2),
        "net_profit": round(acc.balance - capital, 2),
        "return_pct": round((acc.balance - capital) / capital * 100, 2) if capital else None,
        "max_drawdown": round(acc.max_dd, 2), "max_drawdown_pct": round(acc.max_dd_pct, 2),
        "largest_win": round(max(pnls), 2) if pnls and max(pnls) > 0 else None,
        "largest_loss": round(min(pnls), 2) if pnls and min(pnls) < 0 else None,
        "avg_lots": round(float(np.mean([p.lots for p in filled])), 2) if filled else None,
    }


# ------------------------------------------------------------------ report
def eligible_pairs(ex: ExecSettings, symbols: list[str], strategy_keys: list[str]) -> list[str]:
    """The pairs auto-trading may trade: allowed by the pair choice, with at least one usable strategy."""
    return [s for s in symbols if ex.symbol_allowed(s) and any(ex.strategy_block(s, k) is None for k in strategy_keys)]


def report(cands: list[Candidate], cfg: bt.BTConfig, data_info: dict, closes: dict[str, pd.Series],
           missing: dict[str, str]) -> dict:
    run = AutoRun(**cfg.auto)
    ex = ExecSettings.model_validate(run.settings)
    capital = cfg.capital if cfg.capital is not None else cfg.risk.account_balance
    account = trade_account(cands, ex, capital, closes, run.tz, run.max_per_scan)
    trades = [c.trade for c in sorted(cands, key=lambda c: c.trade.time)]
    pub = [t for t in trades if t.published]
    return {
        "config": {"symbols": cfg.symbols, "start": cfg.start.isoformat(), "end": cfg.end.isoformat(),
                   "min_rr": cfg.risk.min_rr, "step_hours": cfg.step_hours,
                   "strategies": bt._strategy_names(cfg.strategies), "trade_rules": cfg.rules, "auto": run.settings,
                   "capital": capital, "lot_size": None, "risk_per_trade_pct": ex.risk_pct},
        "data": data_info,
        "missing": missing,
        "limitations": [
            "No historical economic calendar. Live, a setup with high-impact news due within two hours waits and is not "
            "traded; here it is. News also counts as neutral in the score (event risk 1.5 of 3 points, news 1.5 of 3).",
            "Currency strength is not reconstructed (1.5 of 4 points), so scores differ a little from live ones.",
            "Live, each hourly scan looks for setups on the 15 strongest instruments and a few currency pairs. Here every "
            "pair is checked every hour, so a run over many pairs finds more signals.",
            "Spreads, slippage and commission are typical figures, not your broker's at that moment. Swap and margin are "
            "not included. Profit in other currencies is converted to USD at fixed approximate rates.",
            "Max signal age, the kill switch and live arming have no effect: every signal is handled in the hour it "
            "appears.",
            "Your settings, strategies and pairs as they are now are applied to the whole period.",
            *([f"{account['unsplit']} trades were under {2 * bt.LOT_STEP:g} lots and closed whole at the second target, "
               "because MT5 cannot split them."] if account["unsplit"] else []),
            *([f"Left out, no price history: {', '.join(sorted(missing))}."] if missing else []),
        ],
        "account": account,
        "published": bt.metrics(pub),
        "all_candidates": bt.metrics(trades),
        "not_traded": bt.breakdown([t for t in trades if t.skip], lambda t: t.skip),
        "by_score_band": bt.breakdown(pub, bt.score_band),
        "by_instrument": bt.breakdown(pub, lambda t: t.symbol),
        "by_session": bt.breakdown(pub, lambda t: t.session),
        "by_setup": bt.breakdown(pub, lambda t: t.setup_type),
        "by_market_condition": bt.breakdown(pub, lambda t: t.market_condition),
        "by_direction": bt.breakdown(pub, lambda t: t.direction),
        "by_month": bt.breakdown(pub, lambda t: t.time[:7]),
        "walk_forward": {"folds": []},
        "trades": [asdict(t) for t in trades],
    }
