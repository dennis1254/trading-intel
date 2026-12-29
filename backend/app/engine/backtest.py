"""Historical backtesting and walk-forward validation of the live setup engine.

The backtest runs the *same* analysis, setup and scoring code as the live scanner.
At each simulated hour t it only sees candles that had fully closed by t, so there is
no look-ahead. Each candidate is then walked forward on M15 candles with the same
lifecycle rules as the live monitor (entry, TP1-3 with thirds, break-even after TP1,
stop-first on ambiguous candles, expiry, 5-day time exit). Costs (spread, slippage,
commission) are deducted in R.

Limitations (reported with every result):
  * no historical economic calendar: event risk is scored as unknown (half credit);
  * currency-strength differential is not reconstructed historically (neutral credit);
  * instruments are those the data provider lists today (survivorship is not an issue
    for FX/metals/indices but matters for crypto: only currently listed coins are tested).
"""
from __future__ import annotations

import asyncio
import logging
import math
import multiprocessing
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
from sqlalchemy import select

from ..analysis import levels as levels_mod
from ..analysis import structure
from ..analysis.mtf import analyse_frames
from ..data.base import TF_MINUTES, DataUnavailable, resample
from ..db.models import Signal
from ..instruments import Category, Instrument
from . import claude_picks
from . import exits as exits_mod
from . import sessions
from .monitor import MAX_OPEN
from .monitor import step as monitor_step
from .risk import RiskConfig, rr
from .exits import ExitSettings
from .setups import Context, classify, generate, market_condition

# Typical retail costs (round-trip spread in pips, slippage per side in pips, commission per lot
# round trip in USD). Conservative defaults; override per run.
DEFAULT_COSTS = {
    Category.MAJOR: (1.2, 0.2, 7.0), Category.MINOR: (2.5, 0.3, 7.0), Category.EXOTIC: (40.0, 5.0, 7.0),
    Category.METAL: (3.0, 0.5, 0.0), Category.INDEX: (2.0, 0.5, 0.0),
    Category.COMMODITY: (4.0, 1.0, 0.0), Category.CRYPTO: (0.0, 0.0, 0.0),
    Category.BINANCE_FUTURES: (0.0, 0.0, 0.0), Category.GATE_FUTURES: (0.0, 0.0, 0.0),
}
# Commodities whose spread is far from their category's figure, in their own pips (estimates, on the wide side).
SYMBOL_COSTS = {
    "XNGUSD": (8.0, 2.0, 0.0), "XPTUSD": (30.0, 5.0, 0.0), "XPDUSD": (60.0, 10.0, 0.0),
    "XCUUSD": (15.0, 3.0, 0.0), "XALUSD": (6.0, 1.0, 0.0), "XNIUSD": (40.0, 5.0, 0.0),
    "XPBUSD": (6.0, 1.0, 0.0), "XZNUSD": (8.0, 1.0, 0.0),
}
CRYPTO_COST_BPS = 12.0  # spread + taker fees + slippage, round trip, in basis points of price

WINDOWS = {"W1": 150, "D1": 300, "H4": 300, "H1": 400, "M15": 300, "M5": 300}
WARMUP = {"W1": timedelta(weeks=160), "D1": timedelta(days=420), "H1": timedelta(days=45), "M15": timedelta(days=5),
          "M5": timedelta(days=2)}
M5_STRATEGIES = {"session_sweep_wm", "apa_ltf"}     # only these need M5 history (it is large, so it is loaded only for them)


def needs_m5(strategies: dict | None) -> bool:
    if not strategies:
        return False
    if M5_STRATEGIES & set(strategies.get("builtins") or []):
        return True
    edits = strategies.get("builtin_params") or {}
    if any(k in edits and ((edits[k] or {}).get("entry_tf") == "M5"
                           or (k == "mtf_alignment" and (edits[k] or {}).get("preset") == "scalp"))
           for k in strategies.get("builtins") or []):
        return True
    return any((c.get("base") in M5_STRATEGIES) or (c.get("base_params") or {}).get("entry_tf") == "M5"
               or (c.get("base") == "mtf_alignment" and (c.get("base_params") or {}).get("preset") == "scalp")
               for c in strategies.get("custom") or [])


def _needs_m30(active) -> bool:
    """Trend pullback looks for M30 zones and candles; others skip M30, which keeps their backtests fast."""
    return "zone_pullback" in active.builtins or any(c.base == "zone_pullback" for c in active.custom)


def _exit_needs_m5(cfg: "BTConfig") -> bool:
    exits = cfg.auto["settings"] if cfg.auto else cfg.exits
    return bool(exits) and exits["exit_on_choch"] and exits["exit_tf"] == "M5"


@dataclass
class BTConfig:
    symbols: list[str]
    start: datetime
    end: datetime
    step_hours: int = 1
    publish_min_score: float = 75
    record_min_score: float = 55       # also simulate weaker setups, for calibration only
    folds: int = 4
    risk: RiskConfig = field(default_factory=RiskConfig)
    cost_overrides: dict = field(default_factory=dict)  # symbol -> (spread_pips, slip_pips, commission)
    strategies: dict | None = None     # StrategySet.to_config(); None = built-in strategies only
    rules: dict | None = None          # TradeRules.model_dump(); None = no trade-management rules
    exits: dict | None = None          # exits.ExitSettings.model_dump(); None = each strategy's own targets and shares
    capital: float | None = None       # starting balance in USD; None = the account balance in settings
    lot_size: float | None = None      # fixed lots per trade; None = size each trade by risk.risk_per_trade_pct
    auto: dict | None = None           # auto_backtest.AutoRun as a dict: trade as auto-trading would (exits, lot_size,
                                       # publish_min_score and folds are then not used)


@dataclass
class BTTrade:
    symbol: str
    time: str
    direction: str
    setup_type: str
    entry_tf: str
    session: str
    score: float
    classification: str
    breakdown: dict
    market_condition: str
    entry: float
    stop: float
    targets: list[float]
    rr: list[float]
    status: str = "pending"
    triggered: bool = False
    gross_r: float = 0.0
    cost_r: float = 0.0
    net_r: float = 0.0
    mfe: float = 0.0
    mae: float = 0.0
    closed: str | None = None
    reason: str = ""
    published: bool = False
    filled: str | None = None
    lots: float | None = None          # position size the account simulation used (published trades only)
    pnl: float | None = None           # profit or loss in USD after costs
    balance: float | None = None       # account balance after this trade closed
    tp1_share: float | None = None     # share closed at TP1 when auto-trading's exits split the position
    skip: str | None = None            # auto-trading runs: why this signal was not traded; its result is then hypothetical


def _utc(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)     # SQLite returns naive datetimes


def chart_key(run_id, symbol: str, time: str) -> str:
    return f"backtest.chart.{run_id}.{symbol}.{time}"


# ------------------------------------------------------------------ helpers
def _closed_before(df: pd.DataFrame, tf: str, t: pd.Timestamp, n: int) -> pd.DataFrame:
    """Candles whose close time is <= t (no look-ahead), last n of them."""
    cutoff = t - pd.Timedelta(minutes=TF_MINUTES[tf])
    return df.loc[:cutoff].tail(n)


def _costs(inst: Instrument, cfg: BTConfig) -> tuple[float, float, float]:
    """(spread, slippage per side, commission): your override, else the symbol's default, else its category's."""
    return cfg.cost_overrides.get(inst.symbol) or SYMBOL_COSTS.get(inst.symbol) or DEFAULT_COSTS[inst.category]


def _cost_r(inst: Instrument, entry: float, stop: float, cfg: BTConfig) -> float:
    risk = abs(entry - stop)
    if risk <= 0:
        return math.inf
    if inst.is_crypto and inst.symbol not in cfg.cost_overrides:
        return (entry * CRYPTO_COST_BPS / 10_000) / risk
    spread, slip, comm = _costs(inst, cfg)
    price_cost = (spread + 2 * slip) * inst.pip_size
    # commission per lot in USD vs USD risk per lot
    rate = 1.0 if inst.quote == "USD" else (1.0 / entry if inst.base == "USD" else 1.0)
    risk_per_lot_usd = risk * inst.contract_size * rate
    return price_cost / risk + (comm / risk_per_lot_usd if risk_per_lot_usd else 0)


def auto_exits(s, cfg: ExitSettings, data: dict[str, pd.DataFrame], t: pd.Timestamp) -> tuple[list[float], dict]:
    """(targets, extra for simulate_trade) that close setup `s` the way auto-trading would (engine/exits.py)."""
    plan = exits_mod.strategy_exits({"tp_weights": s.tp_weights, "be_r": s.be_r}, s.entry, s.stop, s.targets) \
        if s.follow_exits else None
    aim = exits_mod.targets(cfg, s.direction, s.entry, s.stop, s.targets, bool(s.tp_capped), plan)
    share = cfg.partial_tp1_pct / 100 if aim.part is not None else None
    extra = {"tp_weights": [share, 1 - share, 0.0] if share else [1.0, 0.0, 0.0], "close_reason": s.close_reason,
             "be_r": (plan["be_r"] if plan else cfg.breakeven_at_r) or None, "be_after_tp1": False,
             "miss_price": s.targets[0]}
    if cfg.exit_on_choch:
        extra["flips"] = _flips(data, cfg.exit_tf, s.direction, t, s.expiry)
    return [aim.part if share else aim.final, aim.final, aim.final], extra


def _flips(data: dict[str, pd.DataFrame], tf: str, direction: str, t: pd.Timestamp,
           expiry: datetime | None) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """(open, close) of every `tf` candle that printed a CHOCH against a trade signalled at t, while it can be open.
    The structure engine walks candle by candle, so each event only uses candles up to its own."""
    src = {"M30": "M15", "H4": "H1"}.get(tf, tf)
    bar = pd.Timedelta(minutes=TF_MINUTES[tf])
    end = max(t, pd.Timestamp(expiry) if expiry else t) + MAX_OPEN + bar
    df = data[src].loc[t - 300 * bar:end]
    if src != tf:
        df = resample(df, tf, src)
    against = "bearish" if direction == "BUY" else "bullish"
    at = [pd.Timestamp(e.time) for e in structure.analyse(df).events if e.kind == "CHOCH" and e.direction == against]
    return [(x, x + bar) for x in at if x >= t]


def _signal_from(tr: BTTrade, t: datetime, expires: datetime, close_by: datetime | None = None,
                 extra: dict | None = None) -> Signal:
    payload = {"close_by": close_by} if close_by else {}
    payload.update({k: v for k, v in (extra or {}).items() if v is not None})
    return Signal(symbol=tr.symbol, direction=tr.direction, order_type="limit", entry=tr.entry, stop=tr.stop,
                  tp1=tr.targets[0], tp2=tr.targets[1], tp3=tr.targets[2], status="pending", created_at=t,
                  expires_at=expires, max_tp_hit=0, mfe=0.0, mae=0.0, payload=payload)


def simulate_trade(tr: BTTrade, order_type: str, m15_after: pd.DataFrame, t: datetime, expires: datetime,
                   close_by: datetime | None = None, extra: dict | None = None) -> None:
    """extra: tp_weights / close_reason from the setup (see monitor.step)."""
    sig = _signal_from(tr, t, expires, close_by, extra)
    sig.order_type = order_type if order_type != "market" else "limit"
    if order_type == "market":
        sig.status, sig.triggered_at = "triggered", t
    monitor_step(sig, m15_after, t)
    tr.status = sig.status
    tr.triggered = sig.triggered_at is not None
    tr.filled = sig.triggered_at.isoformat() if sig.triggered_at else None
    tr.mfe, tr.mae = sig.mfe, sig.mae
    if sig.outcome_r is not None:
        tr.gross_r = sig.outcome_r
    elif sig.status == "triggered" or sig.status.startswith("tp"):
        # still open at the end of data: mark to market on the last close
        last = float(m15_after["close"].iloc[-1]) if len(m15_after) else tr.entry
        sign = 1 if tr.direction == "BUY" else -1
        hit = sig.max_tp_hit
        w = (extra or {}).get("tp_weights") or [1 / 3, 1 / 3, 1 / 3]
        tr.gross_r = round(sum(w[i] * (tr.targets[i] - tr.entry) * sign / abs(tr.entry - tr.stop) for i in range(hit))
                           + (1 - sum(w[:hit])) * (last - tr.entry) * sign / abs(tr.entry - tr.stop), 3)
        tr.status = "open_at_end"
    tr.net_r = round(tr.gross_r - (tr.cost_r if tr.triggered else 0), 3)
    tr.closed = sig.closed_at.isoformat() if sig.closed_at else None
    tr.reason = sig.outcome_reason or tr.status


# ------------------------------------------------------------------ main loop
# ------------------------------------------------------------------ progress
_progress_sf: dict = {}
_progress_last: dict = {}
CANCEL_CHECK_S = 1.0     # how often a simulation looks whether its run was cancelled


class BacktestCancelled(Exception):
    """The run was cancelled or deleted while it was being simulated."""


@dataclass
class Progress:
    """Reports how far a run is, into the cache table (key backtest.progress.<run_id>).

    Plain data, so it can be sent to the worker process, which writes its own updates.
    lo/hi map this stage's 0-1 onto the run's overall 0-1. Writes are throttled.
    started is the run's created_at. With it set, the simulation stops once the run is no longer
    running; SQLite can reuse a deleted run's id, so the id alone does not identify a run."""
    db_url: str | None
    run_id: int
    lo: float = 0.0
    hi: float = 1.0
    stage: str = ""
    started: datetime | None = None

    def _active(self, db) -> bool:
        if self.started is None:
            return True
        from ..db.models import BacktestRun
        row = db.execute(select(BacktestRun.status, BacktestRun.created_at)
                         .where(BacktestRun.id == self.run_id)).first()
        return row is not None and row.status == "running" and _utc(row.created_at) == _utc(self.started)

    def cancelled(self) -> bool:
        if not self.db_url or self.started is None:
            return False
        try:
            from ..db.models import make_session_factory
            sf = _progress_sf.get(self.db_url) or _progress_sf.setdefault(self.db_url, make_session_factory(self.db_url))
            with sf() as db:
                return not self._active(db)
        except Exception:  # a failed check must never stop a run
            log.debug("cancel check failed", exc_info=True)
            return False

    def span(self, lo: float, hi: float, stage: str) -> "Progress":
        return Progress(self.db_url, self.run_id, lo, hi, stage, self.started)

    def __call__(self, frac: float, force: bool = False) -> None:
        if not self.db_url:
            return
        pct = round(100 * (self.lo + (self.hi - self.lo) * max(0.0, min(frac, 1.0))), 1)
        last = _progress_last.get(self.run_id)
        now = time.monotonic()
        if not force and last and pct - last[0] < 1 and now - last[1] < 3:
            return
        _progress_last[self.run_id] = (pct, now)
        try:
            from ..db.models import CacheEntry, make_session_factory
            sf = _progress_sf.get(self.db_url) or _progress_sf.setdefault(self.db_url, make_session_factory(self.db_url))
            with sf() as db:
                if not self._active(db):
                    return
                db.merge(CacheEntry(key=f"backtest.progress.{self.run_id}",
                                    value={"pct": pct, "stage": self.stage},
                                    updated_at=datetime.now(timezone.utc)))
                db.commit()
        except Exception:  # progress is informational: never fail a run because of it
            log.debug("progress write failed", exc_info=True)

    def chart(self, tr: "BTTrade", chart: dict) -> None:
        """Save one trade's chart snapshot (key backtest.chart.<run_id>.<symbol>.<signal time>)."""
        if not self.db_url:
            return
        try:
            from ..db.models import CacheEntry, make_session_factory
            sf = _progress_sf.get(self.db_url) or _progress_sf.setdefault(self.db_url, make_session_factory(self.db_url))
            with sf() as db:
                if not self._active(db):
                    return
                db.merge(CacheEntry(key=chart_key(self.run_id, tr.symbol, tr.time), value=chart,
                                    updated_at=datetime.now(timezone.utc)))
                db.commit()
        except Exception:  # a missing chart must never fail a run
            log.debug("chart write failed", exc_info=True)

    def trade(self, tr: "BTTrade") -> None:
        """Append a finished trade to the run's live list (key backtest.trades.<run_id>)."""
        if not self.db_url:
            return
        try:
            from ..db.models import CacheEntry, make_session_factory
            sf = _progress_sf.get(self.db_url) or _progress_sf.setdefault(self.db_url, make_session_factory(self.db_url))
            key = f"backtest.trades.{self.run_id}"
            with sf() as db:
                if not self._active(db):
                    return
                row = db.get(CacheEntry, key)
                items = list((row.value or {}).get("trades", [])) if row else []
                items.append(asdict(tr))
                db.merge(CacheEntry(key=key, value={"trades": items}, updated_at=datetime.now(timezone.utc)))
                db.commit()
        except Exception:
            log.debug("live trade write failed", exc_info=True)


def scan_at(inst: Instrument, data: dict[str, pd.DataFrame], cfg: BTConfig, active, rules,
            t: pd.Timestamp, memo: dict | None = None) -> tuple[Context, dict[str, pd.DataFrame]] | None:
    """What the scanner would see at t: (context, frames), from candles closed by then. None = nothing to trade on
    (too little history, or a neutral bias no active strategy trades). memo: see analyse_frames."""
    if claude_picks.nothing_today(active, inst, _closed_before(data["D1"], "D1", t, WINDOWS["D1"]), t):
        return None
    frames = {tf: _closed_before(data[tf], tf, t, n) for tf, n in WINDOWS.items() if tf in data and tf != "H4"}
    if len(frames.get("H1", [])) < 200 or len(frames.get("M15", [])) < 100 or len(frames.get("D1", [])) < 60:
        return None
    frames["H4"] = resample(frames["H1"], "H4", "H1").tail(WINDOWS["H4"])
    if _needs_m30(active):
        frames["M30"] = resample(frames["M15"], "M30", "M15")       # like the live scan
    mtf = analyse_frames(frames, memo)
    if mtf.bias == "neutral" and not active.needs_neutral_bias:
        return None
    atr_d1 = mtf.indicators.get("D1", {}).get("atr") or float((frames["D1"]["high"] - frames["D1"]["low"]).mean())
    lvls = levels_mod.detect(inst, frames, mtf.structures, atr_d1, t.to_pydatetime())
    price = float(frames["M15"]["close"].iloc[-1])
    spread_pips = _costs(inst, cfg)[0]
    spread = (price * CRYPTO_COST_BPS / 20_000) if inst.is_crypto else spread_pips * inst.pip_size
    ctx = Context(inst=inst, mtf=mtf, levels=lvls, price=price, spread=spread or None, now=t.to_pydatetime(),
                  session_label=sessions.session_label(t.to_pydatetime()),
                  session_score=sessions.suitability(inst, t.to_pydatetime())["score"],
                  strength_diff=None, event_risk=None, cfg=cfg.risk, rules=rules,
                  reaction=data.get("REACTION") or None,
                  peers={sym: {tf: _closed_before(df, tf, t, WINDOWS[tf]) for tf, df in fr.items()}
                         for sym, fr in (data.get("PEERS") or {}).items()} or None)
    return ctx, frames


def run_symbol(inst: Instrument, data: dict[str, pd.DataFrame], cfg: BTConfig,
               progress: Progress | None = None) -> list[BTTrade]:
    trades: list[BTTrade] = []
    h1 = data["H1"]
    m15 = data["M15"]
    times = h1.loc[cfg.start:cfg.end].index + pd.Timedelta(hours=1)  # close time of each H1 bar
    times = times[:: cfg.step_hours]
    busy_until: pd.Timestamp | None = None      # published-trade lock (one live idea per instrument)
    cand_busy: pd.Timestamp | None = None       # candidate lock, so recorded trades never overlap
    from .strategies import StrategySet
    active = StrategySet.from_config(cfg.strategies)
    from .trade_rules import TradeRules
    rules = TradeRules.model_validate(cfg.rules) if cfg.rules is not None else None
    exit_cfg = ExitSettings.model_validate(cfg.exits) if cfg.exits is not None else None
    n_times = max(len(times), 1)
    next_check = 0.0
    memo: dict = {}
    for k, t in enumerate(times):
        if progress is not None and time.monotonic() >= next_check:
            if progress.cancelled():
                raise BacktestCancelled(f"run {progress.run_id} was cancelled")
            next_check = time.monotonic() + CANCEL_CHECK_S
        if progress is not None and k % 10 == 0:
            progress(k / n_times)
        if not sessions.market_open(inst, t.to_pydatetime()):
            continue
        if cand_busy is not None and t < cand_busy:
            continue
        seen = scan_at(inst, data, cfg, active, rules, t, memo)
        if seen is None:
            continue
        ctx, frames = seen
        mtf, lvls = ctx.mtf, ctx.levels
        # Only confirmed (actionable) setups are traded. A setup that still needs confirmation is
        # re-evaluated next hour; if confirmation prints, the engine emits it as actionable then.
        setups = [s for s in generate(ctx, frames, active) if s.rejected_reason is None and s.status == "actionable"]
        if not setups:
            continue
        s = setups[0]
        if s.score < cfg.record_min_score:
            continue
        cond = market_condition(mtf.indicators)
        tr = BTTrade(inst.symbol, t.isoformat(), s.direction, s.setup_type, s.entry_timeframe, s.session, s.score,
                     classify(s.score), s.score_breakdown, cond, s.entry, s.stop, s.targets, s.rr)
        tr.cost_r = round(_cost_r(inst, s.entry, s.stop, cfg), 3)
        extra = {"tp_weights": s.tp_weights, "close_reason": s.close_reason, "be_r": s.be_r,
                 **claude_picks.backtest_exits(s, data, t)}
        if exit_cfg is not None and not s.fixed_exits:
            tr.targets, extra = auto_exits(s, exit_cfg, data, t)
            tr.rr = [rr(s.entry, s.stop, x) for x in tr.targets]
            tr.tp1_share = extra["tp_weights"][0] if extra["tp_weights"][1] else None
        published = s.score >= cfg.publish_min_score and (busy_until is None or t >= busy_until)
        tr.published = published
        after = m15.loc[t:]
        after = after[after.index >= t]
        simulate_trade(tr, s.order_type, after, t.to_pydatetime(), s.expiry, s.close_by, extra)
        end_ts = pd.Timestamp(tr.closed) if tr.closed else pd.Timestamp(cfg.end)
        cand_busy = end_ts
        if published:
            busy_until = end_ts
        trades.append(tr)
        if progress is not None:
            progress.trade(tr)
            progress.chart(tr, chart_snapshot(m15, mtf, lvls, t, tr))
    return trades


CHART_BEFORE = 80        # M15 candles shown before the signal
CHART_AFTER_MAX = 320    # most candles shown after it (about 3 days)


def _iso(ts) -> str:
    return pd.Timestamp(ts).isoformat()


def chart_snapshot(m15: pd.DataFrame, mtf, lvls, t: pd.Timestamp, tr: BTTrade) -> dict:
    """What to draw for one trade: M15 candles around it, and the key levels and BOS/CHOCH the engine
    saw at the signal time (computed from candles closed before it, so nothing is drawn from hindsight)."""
    before = m15.loc[:t - pd.Timedelta(minutes=15)].tail(CHART_BEFORE)
    end = pd.Timestamp(tr.closed) if tr.closed else t + pd.Timedelta(hours=24)
    after = m15.loc[t:end + pd.Timedelta(hours=2)]
    after = after[after.index >= t]
    note = ""
    if len(after) > CHART_AFTER_MAX:
        after = after.head(CHART_AFTER_MAX)
        note = "The trade ran longer than the chart: it shows the first 80 hours after the signal."
    df = pd.concat([before, after])
    first = df.index[0] if len(df) else t
    candles = [[_iso(ix), float(r.open), float(r.high), float(r.low), float(r.close)] for ix, r in df.iterrows()]
    events = []
    for tf, keep in (("M15", 6), ("H1", 2)):
        st = mtf.structures.get(tf)
        if not st:
            continue
        evs = [e for e in st.events if e.kind in ("BOS", "CHOCH") and pd.Timestamp(e.time) >= first][-keep:]
        for e in evs:
            src = [sw for sw in st.swings if sw.idx < e.idx and abs(sw.price - e.level) < 1e-12]
            events.append({"tf": tf, "kind": e.kind, "direction": e.direction, "time": e.time, "level": e.level,
                           "from_time": src[-1].time if src else None})
    near = sorted(lvls, key=lambda lv: (lv.scope != "major", abs(lv.price - tr.entry)))[:12]
    levels = [{"price": lv.price, "kind": lv.kind, "scope": lv.scope, "source": lv.source} for lv in near]
    return {"tf": "M15", "candles": candles, "levels": levels, "events": events, "signal_time": t.isoformat(),
            "filled": tr.filled, "closed": tr.closed, "note": note}


# ------------------------------------------------------------------ metrics
def metrics(trades: list[BTTrade]) -> dict:
    done = [t for t in trades if t.triggered]
    n = len(done)
    if not n:
        return {"signals": len(trades), "triggered": 0}
    r = np.array([t.net_r for t in done])
    wins, losses = r[r > 0], r[r < 0]
    eq = np.cumsum(r)
    peak = np.maximum.accumulate(np.r_[0, eq])[1:]
    return {
        "signals": len(trades), "triggered": n, "fill_rate": round(n / len(trades), 3),
        "win_rate": round(len(wins) / n, 3),
        "profit_factor": round(wins.sum() / -losses.sum(), 2) if len(losses) else None,
        "expectancy_r": round(float(r.mean()), 3), "total_r": round(float(r.sum()), 2),
        "avg_win_r": round(float(wins.mean()), 3) if len(wins) else None,
        "avg_loss_r": round(float(losses.mean()), 3) if len(losses) else None,
        "max_drawdown_r": round(float((peak - eq).max()), 2),
        "avg_planned_rr_tp2": round(float(np.mean([t.rr[1] for t in done])), 2),
        "avg_cost_r": round(float(np.mean([t.cost_r for t in done])), 3),
    }


# Rough USD value of one unit of each quote currency. Historical cross rates are not loaded, so profit in
# a non-USD quote currency is converted at these fixed rates (disclosed in the report's limitations).
USD_PER_UNIT = {"USD": 1.0, "USDT": 1.0, "USDC": 1.0, "EUR": 1.08, "GBP": 1.27, "JPY": 0.0067, "CHF": 1.12,
                "CAD": 0.73, "AUD": 0.65, "NZD": 0.59, "ZAR": 0.055, "MXN": 0.055, "TRY": 0.029, "NOK": 0.093,
                "SEK": 0.095, "SGD": 0.74, "HKD": 0.128, "PLN": 0.25, "HUF": 0.0027, "CNH": 0.138,
                "THB": 0.029, "INR": 0.012, "ILS": 0.27}
LOT_STEP = 0.01


def usd_per_price_unit(inst: Instrument, price: float) -> float:
    """USD gained or lost per 1.0 move in price, per lot."""
    if inst.quote in ("USD", "USDT", "USDC"):
        rate = 1.0
    elif inst.base == "USD" and price:
        rate = 1.0 / price                    # e.g. USDJPY: profit in JPY, converted at the trade's own price
    else:
        rate = USD_PER_UNIT.get(inst.quote, 1.0)
    return inst.contract_size * rate


def simulate_account(trades: list[BTTrade], capital: float, lot_size: float | None, risk_pct: float) -> dict:
    """Turn the published trades' R results into money on an account that starts at `capital` (USD).

    Fixed lots (lot_size set) or, when lot_size is None, lots = balance * risk_pct / stop risk, rounded down
    to 0.01 like the live position sizer. A trade is sized on the balance when it fills (only trades already
    closed count) and its P&L is booked when it closes. Costs are already in net_r. Fills the trades'
    lots / pnl / balance fields."""
    from ..instruments import get as get_inst
    done = sorted((t for t in trades if t.published and t.triggered), key=lambda t: t.filled or t.time)
    pending: list[tuple[str, float]] = []      # (close time, pnl) of open positions
    bal, peak, max_dd, max_dd_pct = capital, capital, 0.0, 0.0
    curve, skipped, blown = [], 0, False

    def book(until: str | None) -> None:
        nonlocal bal, peak, max_dd, max_dd_pct
        pending.sort()
        while pending and (until is None or pending[0][0] <= until):
            _, pnl = pending.pop(0)
            bal += pnl
            peak = max(peak, bal)
            max_dd = max(max_dd, peak - bal)
            max_dd_pct = max(max_dd_pct, (peak - bal) / peak * 100 if peak > 0 else 0)

    for t in done:
        opened = t.filled or t.time
        book(opened)
        if bal <= 0:
            blown = True
            break
        try:
            per_unit = usd_per_price_unit(get_inst(t.symbol), t.entry)
        except KeyError:
            per_unit = 1.0
        risk_per_lot = abs(t.entry - t.stop) * per_unit
        if lot_size is not None:
            lots = lot_size
        else:
            raw = bal * risk_pct / 100 / risk_per_lot if risk_per_lot else 0
            lots = int(raw / LOT_STEP + 1e-6) * LOT_STEP
        if lots <= 0:
            skipped += 1
            continue
        pnl = round(t.net_r * risk_per_lot * lots, 2)
        t.lots, t.pnl = round(lots, 2), pnl
        pending.append((t.closed or "9999", pnl))
        curve.append(t)
    # Book the rest in close order, recording each trade's balance after it closes.
    pending.clear()
    bal, peak, max_dd, max_dd_pct = capital, capital, 0.0, 0.0
    for t in sorted(curve, key=lambda t: t.closed or "9999"):
        pending.append((t.closed or "9999", t.pnl))
        book(None)
        t.balance = round(bal, 2)
    pnls = [t.pnl for t in curve]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    return {
        "starting_capital": round(capital, 2), "currency": "USD",
        "sizing": f"{lot_size} lots per trade" if lot_size is not None else f"{risk_pct}% of balance per trade",
        "lot_size": lot_size, "risk_per_trade_pct": None if lot_size is not None else risk_pct,
        "trades": len(curve), "skipped_too_small": skipped, "blown": blown or bal <= 0,
        "final_balance": round(bal, 2), "net_profit": round(bal - capital, 2),
        "return_pct": round((bal - capital) / capital * 100, 2) if capital else None,
        "max_drawdown": round(max_dd, 2), "max_drawdown_pct": round(max_dd_pct, 2),
        "largest_win": round(max(wins), 2) if wins else None, "largest_loss": round(min(losses), 2) if losses else None,
        "avg_lots": round(sum(t.lots for t in curve) / len(curve), 2) if curve else None,
    }


def breakdown(trades: list[BTTrade], key) -> dict:
    groups: dict[str, list[BTTrade]] = {}
    for t in trades:
        groups.setdefault(str(key(t)), []).append(t)
    return {k: metrics(v) for k, v in sorted(groups.items())}


def score_band(t: BTTrade) -> str:
    return "90+" if t.score >= 90 else "80-89" if t.score >= 80 else "75-79" if t.score >= 75 \
        else "65-74" if t.score >= 65 else "55-64"


def walk_forward(trades: list[BTTrade], folds: int, grid=(60, 65, 70, 75, 80, 85), min_trades: int = 10) -> dict:
    """Anchored walk-forward: pick the score threshold on past folds, test it on the next fold."""
    ordered = sorted(trades, key=lambda t: t.time)
    if len(ordered) < folds * 2:
        return {"folds": [], "note": "Not enough trades for walk-forward validation."}
    edges = np.linspace(0, len(ordered), folds + 1).astype(int)
    out, oos_all = [], []
    for i in range(1, folds):
        ins, oos = ordered[: edges[i]], ordered[edges[i]: edges[i + 1]]
        best, best_e = 75, -math.inf
        for th in grid:
            sel = [t for t in ins if t.score >= th and t.triggered]
            if len(sel) >= min_trades:
                e = float(np.mean([t.net_r for t in sel]))
                if e > best_e:
                    best, best_e = th, e
        test = [t for t in oos if t.score >= best]
        oos_all += test
        out.append({"fold": i, "in_sample": {"from": ins[0].time, "to": ins[-1].time,
                                             "chosen_threshold": best,
                                             "expectancy_r": None if best_e == -math.inf else round(best_e, 3)},
                    "out_of_sample": {"from": oos[0].time, "to": oos[-1].time, **metrics(test)}})
    return {"folds": out, "combined_out_of_sample": metrics(oos_all)}


def _strategy_names(conf: dict | None) -> list[str]:
    from .strategies import BUILTIN
    if not conf:
        return [b["name"] for b in BUILTIN.values()]
    return [BUILTIN[k]["name"] for k in conf.get("builtins", []) if k in BUILTIN] + \
        [f"Custom: {c['name']}" for c in conf.get("custom", [])]


def report(trades: list[BTTrade], cfg: BTConfig, data_info: dict) -> dict:
    pub = [t for t in trades if t.published]
    capital = cfg.capital if cfg.capital is not None else cfg.risk.account_balance
    account = simulate_account(trades, capital, cfg.lot_size, cfg.risk.risk_per_trade_pct)
    unsplit = sum(1 for t in pub if t.tp1_share and t.lots is not None and t.lots < 2 * LOT_STEP - 1e-9)
    return {
        "config": {"symbols": cfg.symbols, "start": cfg.start.isoformat(), "end": cfg.end.isoformat(),
                   "publish_min_score": cfg.publish_min_score, "record_min_score": cfg.record_min_score,
                   "min_rr": cfg.risk.min_rr, "step_hours": cfg.step_hours,
                   "strategies": _strategy_names(cfg.strategies), "trade_rules": cfg.rules,
                   "exits": cfg.exits, "capital": capital, "lot_size": cfg.lot_size, "risk_per_trade_pct": cfg.risk.risk_per_trade_pct},
        "data": data_info,
        "limitations": [
            "No historical economic calendar: event risk scored as unknown (1.5 of 3 points).",
            "Currency-strength differential not reconstructed historically (1.5 of 4 points).",
            "No historical news archive: news alignment scored neutral (1.5 of 3 points).",
            "Costs are deducted in R using typical retail spreads/commissions, not tick-level fills.",
            "Crypto universe is today's listed coins (survivorship bias possible).",
            "Account P&L converts non-USD quote currencies at fixed approximate rates, books each trade when it "
            "closes, and does not model margin, leverage limits or swap.",
            *(["Auto-trading's exits: the break-even stop is the entry price, without your buffer; a change of direction "
               "closes at the next M15 candle's open."] if cfg.exits else []),
            *([f"{unsplit} published trades were under {2 * LOT_STEP:g} lots. MT5 cannot split those, so live they would "
               "close whole at the second target; here they are still counted as split."] if unsplit else []),
        ],
        "account": account,
        "published": metrics(pub),
        "all_candidates": metrics(trades),
        "by_score_band": breakdown(trades, score_band),
        "by_instrument": breakdown(pub, lambda t: t.symbol),
        "by_session": breakdown(pub, lambda t: t.session),
        "by_setup": breakdown(pub, lambda t: t.setup_type),
        "by_market_condition": breakdown(pub, lambda t: t.market_condition),
        "by_direction": breakdown(pub, lambda t: t.direction),
        "walk_forward": walk_forward(trades, cfg.folds),
        "trades": [asdict(t) for t in trades],
    }


# ------------------------------------------------------------------ background execution
# The simulation is CPU-bound. Run inside the API's event loop it would stop every other
# request until it finished, so it runs in a separate process (one at a time). "spawn"
# is used on every OS so behaviour matches Windows, where it is the only option.
log = logging.getLogger(__name__)
_pool: ProcessPoolExecutor | None = None


def _executor() -> ProcessPoolExecutor:
    global _pool
    if _pool is None:
        _pool = ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"))
    return _pool


def shutdown_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.shutdown(wait=False, cancel_futures=True)
        _pool = None


async def _run_symbol_offloaded(inst: Instrument, data: dict[str, pd.DataFrame], cfg: BTConfig,
                                progress: Progress | None = None, fn=run_symbol) -> list:
    global _pool
    loop = asyncio.get_running_loop()
    try:
        return await loop.run_in_executor(_executor(), fn, inst, data, cfg, progress)
    except BrokenProcessPool:
        # The worker process died (e.g. killed by antivirus or out of memory): fall back to a
        # thread, which keeps the API responsive though slower than a separate process.
        log.warning("backtest process pool broke; running %s in a thread", inst.symbol)
        _pool = None
        return await asyncio.to_thread(fn, inst, data, cfg, progress)


async def _peer_history(sym: str, conf: dict, cfg: BTConfig, loader, cache: dict) -> dict[str, dict]:
    """H1 and D1 candles of the related markets MMXM continuation compares `sym` with. One that cannot be
    loaded is left out: the strategy then has fewer signals, never invented ones."""
    from ..instruments import get as get_inst
    from .mmxm import peer_symbols
    out = {}
    for p in peer_symbols(conf, sym):
        if p not in cache:
            frames, simulated = {}, False
            try:
                for tf in ("H1", "D1"):
                    frames[tf], _, sim = await loader(get_inst(p), tf, cfg.start - WARMUP[tf],
                                                      cfg.end + timedelta(days=6))
                    simulated = simulated or sim
            except Exception as exc:
                log.warning("related market %s unavailable for %s: %s", p, sym, exc)
                frames = {}
            cache[p] = {"frames": frames, "simulated": simulated}
        if cache[p]["frames"]:
            out[p] = cache[p]["frames"]
    return out


async def run(md, session_factory, cfg: BTConfig, history_loader=None, offload: bool = False,
              progress: Progress | None = None) -> dict:
    from ..data import history as hist
    from ..instruments import get as get_inst
    loader = history_loader or (lambda inst, tf, s, e: hist.load(md, session_factory, inst, tf, s, e))
    from . import auto_backtest
    simulate = auto_backtest.run_symbol if cfg.auto else run_symbol
    all_trades: list = []              # BTTrade, or auto_backtest.Candidate in an auto-trading run
    closes: dict[str, pd.Series] = {}  # M15 closes by symbol, to value open trades (auto-trading runs)
    missing: dict[str, str] = {}       # pairs left out because their history could not be loaded (auto-trading runs)
    info = {}
    n = max(len(cfg.symbols), 1)
    feeds = {}
    conf = cfg.strategies or {}
    if (cfg.strategies is None or "news_shock_retest" in (conf.get("builtins") or [])
            or any(c.get("base") == "news_shock_retest" for c in conf.get("custom") or [])) and history_loader is None:
        from ..data import reaction as reaction_mod
        try:
            feeds = await reaction_mod.history(md, session_factory, cfg.start - WARMUP["H1"], cfg.end + timedelta(days=6))
        except Exception:
            log.exception("market reaction history failed")
    peer_cache: dict[str, dict] = {}
    for i, sym in enumerate(cfg.symbols):
        inst = get_inst(sym)
        lo, hi = 0.98 * i / n, 0.98 * (i + 1) / n         # last 2% = report
        load_p = progress.span(lo, lo + 0.1 * (hi - lo), f"Loading {sym} history ({i + 1}/{n})") if progress else None
        sim_p = progress.span(lo + 0.1 * (hi - lo), hi, f"Simulating {sym} ({i + 1}/{n})") if progress else None
        data, prov, sim = {}, set(), False
        tfs = ("W1", "D1", "H1", "M15") + (("M5",) if needs_m5(cfg.strategies) or _exit_needs_m5(cfg) else ())
        for j, tf in enumerate(tfs):
            if load_p:
                load_p(j / len(tfs), force=True)
            try:
                df, provider, simulated = await loader(inst, tf, cfg.start - WARMUP[tf], cfg.end + timedelta(days=6))
            except DataUnavailable as exc:
                if not cfg.auto:
                    raise
                log.warning("%s left out of the backtest: %s", sym, exc)
                missing[sym] = str(exc)
                break
            data[tf] = df
            prov.add(provider)
            sim = sim or simulated
        if sym in missing:
            continue
        info[sym] = {"providers": sorted(prov), "simulated": sim,
                     "candles": {tf: len(df) for tf, df in data.items()}}
        if feeds:
            data["REACTION"] = feeds
            info[sym]["reaction_feeds"] = sorted(feeds)
        related = await _peer_history(sym, conf, cfg, loader, peer_cache)
        if related:
            data["PEERS"] = related
            info[sym]["related_markets"] = sorted(related)
            info[sym]["simulated"] = sim or any(peer_cache[p]["simulated"] for p in related)
        if sim_p:
            sim_p(0, force=True)
        if offload:
            all_trades += await _run_symbol_offloaded(inst, data, cfg, sim_p, simulate)
        else:
            all_trades += simulate(inst, data, cfg, sim_p)
        if cfg.auto:
            closes[sym] = data["M15"]["close"]
    if missing and not info:
        raise DataUnavailable("no history for any of the pairs: " + "; ".join(missing.values())[:800])
    if progress:
        progress.span(0.98, 1.0, "Building report")(0, force=True)
    if cfg.auto:
        rep = await asyncio.to_thread(auto_backtest.report, all_trades, cfg, info, closes, missing)
    else:
        all_trades.sort(key=lambda t: t.time)
        rep = await asyncio.to_thread(report, all_trades, cfg, info) if offload else report(all_trades, cfg, info)
    rep["simulated"] = any(v["simulated"] for v in info.values())
    rep["generated_at"] = datetime.now(timezone.utc).isoformat()
    return rep
