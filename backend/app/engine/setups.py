"""Trade setup generation and quality scoring.

Setups are built only from detected structure and levels in real candles. If a
setup type's preconditions are not present, nothing is produced: the engine never
forces a trade. Targets come from real opposing levels; where fewer than three
exist, the remainder are labelled as R-multiple projections.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from ..analysis.levels import Level
from ..analysis.mtf import MTFResult
from ..data.base import TF_MINUTES
from ..instruments import Instrument
from . import risk as risk_mod
from .trade_rules import TradeRules

SCORE_WEIGHTS = {
    "htf_alignment": 20, "structure": 15, "sr_liquidity": 15, "entry_confirmation": 15,
    "risk_reward": 15, "momentum_volatility": 7, "overbought_oversold": 3, "fundamental_news": 10,
}


def stretched_against(direction: str, state: str | None) -> bool:
    """True for a BUY into an overbought market or a SELL into an oversold one."""
    return (direction, state) in (("BUY", "overbought"), ("SELL", "oversold"))


def _rsi_points(direction: str, rsi: float | None, rules: TradeRules) -> float:
    state = rules.rsi_state(rsi)
    if state is None:
        return 0.0
    if stretched_against(direction, state):
        return 0.0 - rules.stretched_penalty
    if state != "neutral":                   # oversold BUY / overbought SELL: stretched in the trade's favour
        return 3.0
    return 3.0 if (rsi >= 45 if direction == "BUY" else rsi <= 55) else 1.0


def market_condition(indicators: dict) -> str:
    """The market at entry from H1 ADX and ATR: "high volatility", "trending" or "ranging"."""
    h1 = indicators.get("H1", {})
    return ("high volatility" if (h1.get("atr_ratio") or 1) > 1.8 else
            "trending" if (h1.get("adx") or 0) >= 25 else "ranging")


def classify(score: float) -> str:
    if score >= 90:
        return "Excellent"
    if score >= 80:
        return "High quality"
    if score >= 75:
        return "Qualified"
    if score >= 60:
        return "Moderate (not actionable)"
    return "Avoid"


@dataclass
class Setup:
    symbol: str
    direction: str                  # BUY | SELL
    setup_type: str
    order_type: str                 # market | limit | stop
    status: str                     # actionable | pending_confirmation
    entry: float
    entry_zone: tuple[float, float]
    stop: float
    targets: list[float]
    target_sources: list[str]
    entry_timeframe: str
    current_price: float
    technical: list[str] = field(default_factory=list)
    confirmation: str = ""
    invalidation: str = ""
    expiry: datetime | None = None
    rr: list[float] = field(default_factory=list)
    score: float = 0.0
    score_breakdown: dict = field(default_factory=dict)
    classification: str = ""
    warnings: list[str] = field(default_factory=list)
    rejected_reason: str | None = None
    fundamental: list[str] = field(default_factory=list)
    spread: float | None = None
    spread_note: str = ""
    session: str = ""
    htf_bias: str = ""
    simulated: bool = False
    tp_offset: float = 0.0          # price distance to pull every target toward entry (strategy offsets)
    min_rr: float | None = None     # a strategy's own minimum R:R (quick TP); None = the account setting
    tp_capped: str | None = None    # TP1 moved in front of this H4/D1/W1 block (trade rules)
    close_by: datetime | None = None  # close before the end of the trading day (trade rules)
    close_reason: str | None = None   # message when closed at close_by (default: end of trading day)
    tp_weights: list[float] | None = None  # share of the position closed at TP1/TP2/TP3; None = thirds
    be_r: float | None = None       # move the stop to entry once price reaches +be_r R, even before TP1
    zone_tf: str | None = None      # timeframe of the demand/supply zone (trend pullback); higher scores more
    from_sweep: bool = False        # built on a liquidity sweep (kept by copies, which rename setup_type)
    size_mult: float = 1.0          # share of the normal risk per trade (0.5 = half size)
    loss_streak: dict | None = None  # {"after": 2, "action": "half_size"|"stop"}: losses in a row today (auto-trading)
    follow_exits: bool = False      # auto-trading uses this setup's own TP, break-even and time stop
    rsi_h1: float | None = None     # H1 RSI(14) on the last closed candle
    rsi_state: str | None = None    # overbought | oversold | neutral; None = unknown (auto-trading can filter on it)
    max_target_r: float = 0.0       # day trading: its strategy's furthest main take-profit (R); 0 = no limit
    strategy: str = ""              # which strategy made it: built-in key or "custom:<name>" (auto-trading filters on it)

    @property
    def dedupe_key(self) -> str:
        # Same instrument/direction/type with entry within ~half a stop distance = same idea.
        bucket = round(self.entry / max(abs(self.entry - self.stop) * 0.5, 1e-12))
        return f"{self.symbol}:{self.direction}:{self.setup_type}:{bucket}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["expiry"] = self.expiry.isoformat() if self.expiry else None
        d["close_by"] = self.close_by.isoformat() if self.close_by else None
        d["dedupe_key"] = self.dedupe_key
        return d


@dataclass
class Context:
    inst: Instrument
    mtf: MTFResult
    levels: list[Level]
    price: float                    # current mid
    spread: float | None            # None = unknown (provider has no bid/ask)
    now: datetime
    session_label: str
    session_score: float
    strength_diff: float | None     # base - quote, -100..100
    event_risk: list[dict] | None   # high-impact events near now; None = unknown (e.g. backtests)
    cfg: risk_mod.RiskConfig
    simulated: bool = False
    news: dict | None = None        # news_alignment() result; None = no news data
    rules: TradeRules | None = None  # engine.trade_rules.TradeRules; None = no trade-management rules
    calendar: list[dict] | None = None  # high-impact events for the currencies, -2 h to +72 h; None = unknown
    reaction: dict | None = None    # DXY / US10Y / VIX closes from MT5 or Yahoo (data/reaction.py); None = not loaded
    peers: dict | None = None       # related markets' candles {symbol: {"H1": df, "D1": df}} (MMXM continuation)


# ------------------------------------------------------------------ helpers
def _buffer(ctx: Context, tf: str) -> float:
    a = ctx.mtf.indicators.get(tf, {}).get("atr") or 0
    return max(0.1 * a, 2 * (ctx.spread or 0), ctx.inst.pip_size)


def _targets(ctx: Context, direction: str, entry: float, stop: float) -> tuple[list[float], list[str], bool]:
    """Pick TP1-3 from real opposing levels. Returns (targets, sources, path_blocked_by_major)."""
    risk = abs(entry - stop)
    sign = 1 if direction == "BUY" else -1
    kinds = {"resistance", "supply", "liquidity", "session"} if sign > 0 else {"support", "demand", "liquidity", "session"}
    beyond = sorted([lv for lv in ctx.levels if lv.kind in kinds and (lv.price - entry) * sign > 0],
                    key=lambda lv: (lv.price - entry) * sign)
    blocked = any(lv.scope == "major" and (lv.price - entry) * sign < ctx.cfg.min_rr * risk * 0.6 for lv in beyond)
    targets: list[float] = []
    sources: list[str] = []
    for lv in beyond:
        r = (lv.price - entry) * sign / risk
        if r < ctx.cfg.min_rr and not targets:
            continue
        if targets and (lv.price - targets[-1]) * sign < 0.5 * risk:
            continue
        # Aim slightly in front of the level so the order fills before the reaction.
        front = lv.price - sign * min(0.05 * risk, abs(lv.price - entry) * 0.05)
        targets.append(round(front, 10))
        sources.append(lv.source)
        if len(targets) == 3:
            break
    mult = [ctx.cfg.min_rr, ctx.cfg.preferred_rr, ctx.cfg.preferred_rr + 1]
    while len(targets) < 3:
        m = mult[len(targets)]
        candidate = entry + sign * m * risk
        if targets and (candidate - targets[-1]) * sign <= 0:
            candidate = targets[-1] + sign * risk
        targets.append(round(candidate, 10))
        sources.append(f"Projection ({abs(candidate - entry) / risk:.1f}R, no structural level)")
    return targets, sources, blocked


MAJOR_LEVEL_KINDS = {"resistance", "supply", "support", "demand", "liquidity"}   # all built from H1 and above


def pips_or_level_target(ctx: Context, direction: str, entry: float, stop: float, pips: float,
                         min_rr: float = 0.0):
    """Single take-profit: a fixed pip distance or the next major (H1+) opposing level, whichever is
    nearer to the entry, i.e. reached first. Levels giving less than `min_rr` are skipped (they would
    fail the R:R gate anyway). Returns (price, source)."""
    sign = 1 if direction == "BUY" else -1
    risk = abs(entry - stop)
    fixed = entry + sign * pips * ctx.inst.pip_size
    opposing = {"resistance", "supply", "liquidity"} if sign > 0 else {"support", "demand", "liquidity"}
    beyond = []
    for lv in ctx.levels:
        if lv.kind not in opposing or lv.kind not in MAJOR_LEVEL_KINDS or (lv.price - entry) * sign <= 0:
            continue
        front = lv.price - sign * min(0.05 * risk, abs(lv.price - entry) * 0.05)   # fill before the reaction
        if risk and (front - entry) * sign / risk + 1e-9 < min_rr:
            continue
        beyond.append(((front - entry) * sign, front, lv))
    if beyond:
        dist, front, lv = min(beyond, key=lambda x: x[0])
        if dist < (fixed - entry) * sign:
            return round(front, 10), f"Next major level first: {lv.source} at {lv.price:.5g}"
    return round(fixed, 10), f"Fixed {pips:g} pips (no major level at {min_rr:g}R or more before it)"


def _expiry(ctx: Context, tf: str) -> datetime:
    return ctx.now + (timedelta(hours=4) if tf in ("M5", "M15") else timedelta(hours=12))


def _recent(st, kind: str, direction: str, n_bars: int, within: int):
    for e in reversed(st.events):
        if e.idx < n_bars - within:
            return None
        if e.kind == kind and e.direction == direction:
            return e
    return None


# ------------------------------------------------------------- setup types
def _sweep_mss(ctx: Context, direction: str, frames, params: dict | None = None) -> Setup | None:
    """Liquidity sweep followed by a market-structure shift (CHOCH) on M15."""
    p = {"choch_within_bars": 16, "sweep_window_bars": 24, **(params or {})}
    st = ctx.mtf.structures.get("M15")
    df = frames.get("M15")
    if st is None or df is None:
        return None
    d = "bullish" if direction == "BUY" else "bearish"
    n = len(df)
    choch = _recent(st, "CHOCH", d, n, p["choch_within_bars"])
    if not choch:
        return None
    sweep = next((e for e in reversed(st.events) if e.kind == "SWEEP" and e.direction == d
                  and choch.idx - p["sweep_window_bars"] <= e.idx <= choch.idx), None)
    if not sweep:
        return None
    seg = df.iloc[sweep.idx:]
    extreme = float(seg["low"].min()) if direction == "BUY" else float(seg["high"].max())
    stop = extreme - _buffer(ctx, "M15") if direction == "BUY" else extreme + _buffer(ctx, "M15")
    zones = [z for z in st.fvgs + st.order_blocks if not z.mitigated and z.idx >= sweep.idx
             and z.kind.startswith(d)]
    if zones:
        z = zones[-1]
        zone = (z.bottom, z.top)
        zone_src = f"M15 {'FVG' if 'fvg' in z.kind else 'order block'} left by the displacement"
    else:
        zone = (choch.level, choch.level)
        zone_src = "retest of the broken M15 structure level"
    entry = zone[1] if direction == "BUY" else zone[0]
    return Setup(
        ctx.inst.symbol, direction, "Liquidity sweep + market structure shift", "limit", "actionable",
        entry, zone, stop, [], [], "M15", ctx.price,
        technical=[f"M15 {sweep.detail} at {sweep.level:.5g} ({sweep.time[:16]} UTC)",
                   f"M15 {d} CHOCH through {choch.level:.5g} ({choch.time[:16]} UTC)",
                   f"Entry at {zone_src}"],
        confirmation="Confirmed: sweep + CHOCH printed. Enter on the retrace into the zone; do not chase.",
        invalidation=f"M15 close {'below' if direction == 'BUY' else 'above'} {extreme:.5g} (sweep extreme).",
        expiry=_expiry(ctx, "M15"),
        from_sweep=True,
    )


ZONE_TFS = ("H4", "H1", "M30", "M15")           # best first: a higher-timeframe zone always ranks above a lower one
ZONE_TF_POINTS = {"H4": 3.0, "H1": 2.0, "M30": 1.0, "M15": 0.0}      # the same ranking in the score


def candle_pattern(df, i: int, sign: int, atr: float) -> tuple[str, int] | None:
    """(name, number of candles) of the reversal pattern that candle i completes: bullish for sign 1, bearish for -1.
    Candle i must span at least half an ATR, so a tiny candle in a quiet market is not a signal."""
    o, h, l, c = (df[x].to_numpy() for x in ("open", "high", "low", "close"))  # noqa: E741
    rng = h[i] - l[i]
    if rng <= 0 or rng < 0.5 * atr:
        return None
    word = "bullish" if sign > 0 else "bearish"
    if i >= 2:                      # big candle against, small pause, then a close beyond the first one's middle
        b1, b2 = (o[i - 2] - c[i - 2]) * sign, abs(c[i - 1] - o[i - 1])
        if b1 >= 0.5 * atr and b2 <= 0.4 * b1 and (c[i] - o[i]) * sign > 0 \
                and (c[i] - (o[i - 2] + c[i - 2]) / 2) * sign > 0:
            return ("morning star" if sign > 0 else "evening star"), 3
    if _engulfing(df, i, sign):
        return f"{word} engulfing candle", 2
    wick = (min(o[i], c[i]) - l[i]) if sign > 0 else (h[i] - max(o[i], c[i]))
    close_at = (c[i] - l[i]) / rng if sign > 0 else (h[i] - c[i]) / rng
    if wick >= 0.5 * rng and close_at >= 2 / 3:     # at least half the candle is wick, and it closed in the far third
        return f"{word} rejection candle", 1
    return None


def _zone_reaction(ctx: Context, z, ztf: str, sign: int, frames, within: int) -> dict | None:
    """The newest closed candle pattern (M15 or higher) that turned price at zone z, among candles that closed in the
    last `within` M15 candles. Every candle of the pattern opened after the zone was complete, at least one of them
    reached it, and the last one did not close through it."""
    m15, zdf = frames.get("M15"), frames.get(ztf)
    if m15 is None or zdf is None or not len(m15) or z.ready_idx is None or z.ready_idx >= len(zdf):
        return None
    ready = zdf.index[z.ready_idx] + timedelta(minutes=TF_MINUTES[ztf])
    end = m15.index[-1] + timedelta(minutes=15)
    since = end - timedelta(minutes=15 * within)
    best = None
    for tf in ZONE_TFS:                         # highest first, so it wins when two candles close together
        df, atr = frames.get(tf), ctx.mtf.indicators.get(tf, {}).get("atr")
        if df is None or not atr:
            continue
        bar = timedelta(minutes=TF_MINUTES[tf])
        for i in range(len(df) - 1, 1, -1):
            closed = df.index[i] + bar
            if closed <= since or (best is not None and closed <= best["closed"]):
                break
            hit = candle_pattern(df, i, sign, atr)
            if hit is None:
                continue
            name, n = hit
            seg = df.iloc[i - n + 1:i + 1]
            extreme = float(seg["low"].min() if sign > 0 else seg["high"].max())
            close = float(seg["close"].iloc[-1])
            near, far = (z.top, z.bottom) if sign > 0 else (z.bottom, z.top)
            if seg.index[0] < ready or (near - extreme) * sign < 0 or (close - far) * sign <= 0:
                continue
            best = {"tf": tf, "name": name, "closed": closed, "close": close, "extreme": extreme}
            break
    return best


def _zone_pullback(ctx: Context, direction: str, frames, params: dict | None = None) -> Setup | None:
    """Trend pullback: BUY at an H4/H1/M30/M15 demand zone after a closed bullish candle pattern there, SELL at supply
    after a bearish one. The highest-timeframe zone wins; a confirmed zone always beats an unconfirmed one."""
    p = {"zone_tfs": list(ZONE_TFS), "max_atr_distance": 1.0, "confirm_within_bars": 4, "zone": "any", "day_trading": True,
         **(params or {})}
    sign = 1 if direction == "BUY" else -1
    d = "bullish" if sign > 0 else "bearish"
    side = "demand" if sign > 0 else "supply"
    waiting = None
    for tf in [x for x in ZONE_TFS if x in p["zone_tfs"]]:
        st, atr = ctx.mtf.structures.get(tf), ctx.mtf.indicators.get(tf, {}).get("atr") or 0
        if st is None:
            continue
        pool = (st.order_blocks if p["zone"] in ("any", "order_block") else []) \
            + (st.fvgs if p["zone"] in ("any", "fvg") else [])
        zones = []
        for z in pool:
            near, far = (z.top, z.bottom) if sign > 0 else (z.bottom, z.top)
            if not z.mitigated and z.kind.startswith(d) and (ctx.price - far) * sign >= 0 \
                    and (ctx.price - near) * sign <= p["max_atr_distance"] * atr:
                zones.append(((ctx.price - near) * sign, near, far, z))
        zones.sort(key=lambda x: x[0])
        for _, near, far, z in zones:
            r = _zone_reaction(ctx, z, tf, sign, frames, p["confirm_within_bars"])
            if r is None:
                waiting = waiting or (tf, near, far, z)
                continue
            if not p["day_trading"]:         # beyond the zone and the pattern's own extreme, whichever is further
                edge, buf_tf = (min(far, r["extreme"]) if sign > 0 else max(far, r["extreme"])), tf
            else:                           # beyond the candle pattern that turned price: that low (high) must hold
                edge, buf_tf = r["extreme"], r["tf"]
            stop = edge - sign * _buffer(ctx, buf_tf)
            at_market = (ctx.price - r["close"]) * sign <= 0       # price at or better than the pattern's close
            return Setup(
                ctx.inst.symbol, direction, f"Trend pullback to {side}", "market" if at_market else "limit",
                "actionable", ctx.price if at_market else r["close"], (z.bottom, z.top), stop, [], [], tf, ctx.price,
                technical=[_zone_line(z, tf, side),
                           f"{r['tf']} {r['name']} closed at {r['close']:.5g} ({r['closed'].strftime('%Y-%m-%dT%H:%M')} "
                           f"UTC) after reaching {r['extreme']:.5g} in the zone"],
                confirmation=f"Confirmed: a {r['tf']} {r['name']} closed at the {tf} {side} zone. "
                             + ("Enter now." if at_market else "Enter on a return to its close; do not chase."),
                invalidation=f"{buf_tf} close {'below' if sign > 0 else 'above'} {edge:.5g}.",
                expiry=_expiry(ctx, "H1"), zone_tf=tf,
            )
    if waiting is None:
        return None
    tf, near, far, z = waiting
    # Not confirmed: the limit only marks where to look; it is never traded.
    return Setup(
        ctx.inst.symbol, direction, f"Trend pullback to {side}", "limit", "pending_confirmation",
        ctx.price if (ctx.price - near) * sign <= 0 else near, (z.bottom, z.top), far - sign * _buffer(ctx, tf),
        [], [], tf, ctx.price, technical=[_zone_line(z, tf, side)],
        confirmation=f"Wait for price to reach the zone and close a {d} rejection candle or other {d} candle pattern "
                     f"on M15 or higher before entering.",
        invalidation=f"{tf} close {'below' if sign > 0 else 'above'} {far:.5g}.",
        expiry=_expiry(ctx, "H1"), zone_tf=tf,
    )


def _zone_line(z, tf: str, side: str) -> str:
    return (f"{tf} {side} zone: unmitigated {'order block' if 'ob' in z.kind else 'FVG'} {z.bottom:.5g}-{z.top:.5g} "
            f"({z.time[:16]} UTC) in the direction of the higher-timeframe trend")


def _breakout_retest(ctx: Context, direction: str, frames, params: dict | None = None) -> Setup | None:
    """Recent H1 break of structure, price retesting the broken level."""
    p = {"bos_within_bars": 10, "retest_max_atr": 0.6, "confirm_within_bars": 8, "day_trading": True, **(params or {})}
    st = ctx.mtf.structures.get("H1")
    df = frames.get("H1")
    if st is None or df is None:
        return None
    d = "bullish" if direction == "BUY" else "bearish"
    bos = _recent(st, "BOS", d, len(df), p["bos_within_bars"])
    if not bos:
        return None
    atr_h1 = ctx.mtf.indicators.get("H1", {}).get("atr") or 0
    dist = (ctx.price - bos.level) if direction == "BUY" else (bos.level - ctx.price)
    if not (0 <= dist <= p["retest_max_atr"] * atr_h1):
        return None
    prior = [s for s in st.swings if s.idx < bos.idx and s.kind == ("low" if direction == "BUY" else "high")]
    if not prior:
        return None
    ref = prior[-1].price
    stop = ref - _buffer(ctx, "H1") if direction == "BUY" else ref + _buffer(ctx, "H1")
    # Confirmation: an M15 CHOCH in the breakout direction after the breakout, on one of the last
    # `confirm_within_bars` closed M15 candles, while price is back at the level (checked above).
    m15, m15_df = ctx.mtf.structures.get("M15"), frames.get("M15")
    choch = None
    if m15 is not None and m15_df is not None:
        choch = _recent(m15, "CHOCH", d, len(m15_df), p["confirm_within_bars"])
        if choch is not None and pd.Timestamp(choch.time) <= pd.Timestamp(bos.time):
            choch = None
    tech = [f"H1 {d} BOS through {bos.level:.5g} ({bos.time[:16]} UTC); price now retesting it"]
    if choch is not None:
        tech.append(f"M15 {d} CHOCH through {choch.level:.5g} ({choch.time[:16]} UTC) at the retest")
        inval_tf = "H1"
        if p["day_trading"]:                # beyond the retest's own low (high), if nearer than the pre-breakout swing
            seg = m15_df.loc[pd.Timestamp(bos.time) + timedelta(hours=1):]
            sign = 1 if direction == "BUY" else -1
            if len(seg):
                turn = float(seg["low"].min() if sign > 0 else seg["high"].max())
                near = turn - sign * _buffer(ctx, "M15")
                if (near - stop) * sign > 0 and (ctx.price - near) * sign > 0:
                    ref, stop, inval_tf = turn, near, "M15"
        return Setup(
            ctx.inst.symbol, direction, "Breakout and retest", "market", "actionable",
            ctx.price, (min(bos.level, ctx.price), max(bos.level, ctx.price)), stop, [], [], "H1", ctx.price,
            technical=tech,
            confirmation=f"Confirmed: M15 {d} CHOCH at the retest of {bos.level:.5g}. Enter at market.",
            invalidation=f"{inval_tf} close back {'below' if direction == 'BUY' else 'above'} {ref:.5g}.",
            expiry=_expiry(ctx, "H1"),
        )
    return Setup(
        ctx.inst.symbol, direction, "Breakout and retest", "limit", "pending_confirmation",
        bos.level, (min(bos.level, ctx.price), max(bos.level, ctx.price)), stop, [], [], "H1", ctx.price,
        technical=tech,
        confirmation=f"Wait for an M15 {d} CHOCH at {bos.level:.5g}.",
        invalidation=f"H1 close back {'below' if direction == 'BUY' else 'above'} {ref:.5g}.",
        expiry=_expiry(ctx, "H1"),
    )


# ------------------------------------------------------------------ scoring
def score(ctx: Context, s: Setup, path_blocked: bool) -> dict:
    sign = 1 if s.direction == "BUY" else -1
    want = "bullish" if sign > 0 else "bearish"
    v = ctx.mtf.views
    b: dict[str, float] = {}

    htf = 0.0
    for tf, pts in (("D1", 8), ("H4", 7), ("W1", 5)):
        tv = v.get(tf)
        if not tv:
            continue
        if tv.trend == want:
            htf += pts
        elif tv.trend == "ranging" and tv.ema_stack == want:
            htf += pts * 0.5
    b["htf_alignment"] = htf

    st_pts = 0.0
    etf = v.get(s.entry_timeframe)
    if etf and etf.trend == want:
        st_pts += 5
    if etf and etf.last_event and etf.last_event["direction"] == want:
        st_pts += 5
    h1 = v.get("H1")
    if h1 and h1.trend == want:
        st_pts += 5
    b["structure"] = st_pts

    sr = 6.0  # every setup type is anchored on a detected zone/level by construction
    if s.from_sweep:
        sr += 4
    else:
        sweep = ctx.mtf.structures.get("H1")
        if sweep and any(e.kind == "SWEEP" and e.direction == want for e in sweep.events[-6:]):
            sr += 2
    sr += 0 if path_blocked else 5
    sr += ZONE_TF_POINTS.get(s.zone_tf, 0.0)
    b["sr_liquidity"] = min(sr, 15)

    b["entry_confirmation"] = 15.0 if s.status == "actionable" else 6.0

    rr2 = s.rr[1] if len(s.rr) > 1 else 0
    b["risk_reward"] = 15.0 if rr2 >= 4 else 13.0 if rr2 >= 3 else 11.0 if rr2 >= 2.5 else 9.0 if rr2 >= 2 else 6.0 if rr2 >= 1.5 else 0.0

    ind = ctx.mtf.indicators.get("H1", {})
    mv = 0.0
    mh = ind.get("macd_hist")
    if mh is not None and mh * sign > 0:
        mv += 3
    ar = ind.get("atr_ratio")
    if ar is not None:
        mv += 4 if 0.7 <= ar <= 1.8 else 1 if ar <= 2.5 else 0
    b["momentum_volatility"] = mv
    b["overbought_oversold"] = _rsi_points(s.direction, ind.get("rsi"), ctx.rules or TradeRules())

    # Fundamentals & news (10): currency strength 4, scheduled-event risk 3, headline news 3.
    fn = 0.0
    if ctx.strength_diff is not None:
        dd = ctx.strength_diff * sign
        fn += 4 if dd >= 30 else 3 if dd >= 15 else 1 if dd >= 0 else 0
        s.fundamental.append(f"Currency strength differential {ctx.strength_diff:+.0f} "
                             f"({'supports' if dd > 0 else 'opposes'} {s.direction}).")
    else:
        fn += 1.5
        s.fundamental.append("No currency-strength differential available for this instrument.")
    if ctx.event_risk is None:
        fn += 1.5
        s.fundamental.append("Scheduled-event risk unknown (no calendar data): neutral half credit.")
    elif not ctx.event_risk:
        fn += 3
        s.fundamental.append("No high-impact scheduled events for related currencies in the next 2 hours.")
    else:
        names = ", ".join(f"{e['currency']} {e['title']} ({e['time_wat']} WAT)" for e in ctx.event_risk[:3])
        s.fundamental.append(f"High-impact event risk: {names}.")
    if ctx.news is None or not ctx.news.get("items"):
        fn += 1.5
        s.fundamental.append("No recent headline affecting this instrument.")
    else:
        v = ctx.news["verdict"]
        fn += 3 if v == "supports" else 1.5 if v == "neutral" else 0
        top = ctx.news["items"][0]
        s.fundamental.append(f"Recent news {v} {s.direction}: \"{top['title'][:90]}\" ({top['source']})"
                             + (" - likely priced in" if top.get("priced_in") else ""))
        if v == "opposes":
            s.warnings.append("Recent unpriced news points against this direction.")
    b["fundamental_news"] = fn

    for k, mx in SCORE_WEIGHTS.items():
        b[k] = round(min(b.get(k, 0), mx), 1)
    return b


LEVEL_TOL = {"H4": 0.15, "D1": 0.25, "W1": 0.5, "MN1": 0.75}   # cluster width, in D1 ATRs


def tested_levels(ctx: Context, frames, tfs, min_touches: int) -> list[tuple[float, str, int]]:
    """Support/resistance price areas price has turned at least `min_touches` times on each timeframe.

    Returns (price, timeframe, touches). MN1 is built from W1 candles when no monthly frame is present."""
    from ..analysis.levels import _cluster
    from ..analysis.structure import find_swings
    atr_d1 = ctx.mtf.indicators.get("D1", {}).get("atr")
    if not atr_d1:
        d1 = frames.get("D1")
        atr_d1 = float((d1["high"] - d1["low"]).tail(20).mean()) if d1 is not None and len(d1) else None
    if not atr_d1:
        return []
    out = []
    for tf in tfs:
        if tf == "MN1":
            src = frames.get("MN1")
            if src is None and frames.get("W1") is not None and len(frames["W1"]):
                w = frames["W1"]
                src = w.resample("MS").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
            swings = find_swings(src, k=2) if src is not None and len(src) >= 5 else []
        else:
            st = ctx.mtf.structures.get(tf)
            swings = st.swings if st is not None else []
        for price, touches in _cluster([sw.price for sw in swings[-60:]], LEVEL_TOL.get(tf, 0.25) * atr_d1):
            if touches >= min_touches:
                out.append((price, tf, touches))
    return out


def _h4_trend_choch(ctx: Context, direction: str, frames, params: dict | None = None) -> Setup | None:
    """With the H4 trend: enter on the close of an M15 CHOCH candle, unless a tested H4/D1/W1/MN
    support or resistance level sits just ahead of price (likely rejection)."""
    p = {"choch_within_bars": 4, "clearance_atr": 1.0, "min_touches": 2,
         "level_tfs": ["H4", "D1", "W1", "MN1"], **(params or {})}
    d = "bullish" if direction == "BUY" else "bearish"
    h4 = ctx.mtf.structures.get("H4")
    m15 = ctx.mtf.structures.get("M15")
    df = frames.get("M15")
    if h4 is None or m15 is None or df is None or h4.trend != d:
        return None
    choch = _recent(m15, "CHOCH", d, len(df), p["choch_within_bars"])
    if not choch:
        return None
    sign = 1 if direction == "BUY" else -1
    close_px = float(df["close"].iloc[choch.idx])
    atr_h4 = ctx.mtf.indicators.get("H4", {}).get("atr")
    if not atr_h4:
        return None
    # Tested levels ahead of price, within the clearance, block the trade.
    room = p["clearance_atr"] * atr_h4
    ref = max(ctx.price, close_px) if sign > 0 else min(ctx.price, close_px)
    levels = tested_levels(ctx, frames, p["level_tfs"], p["min_touches"])
    ahead = sorted(((lv - ref) * sign, lv, tf, n) for lv, tf, n in levels if 0 <= (lv - ref) * sign <= room)
    if ahead:
        return None
    nxt = min((((lv - ref) * sign, lv, tf, n) for lv, tf, n in levels if (lv - ref) * sign > room), default=None)
    # Stop beyond the M15 swing that the CHOCH reversed from.
    side = "low" if direction == "BUY" else "high"
    prior = [sw for sw in m15.swings if sw.idx <= choch.idx and sw.kind == side]
    if prior:
        extreme = prior[-1].price
    else:
        seg = df.iloc[max(0, choch.idx - 12):choch.idx + 1]
        extreme = float(seg["low"].min() if sign > 0 else seg["high"].max())
    stop = extreme - sign * _buffer(ctx, "M15")
    if (close_px - stop) * sign <= 0:
        return None
    at_market = (ctx.price - close_px) * sign <= 0          # price at or better than the CHOCH close
    entry = ctx.price if at_market else close_px
    lines = [f"H4 structure trend {d}",
             f"M15 {d} CHOCH through {choch.level:.5g}; candle closed at {close_px:.5g} ({choch.time[:16]} UTC)",
             f"No tested {'/'.join(p['level_tfs'])} level (≥{p['min_touches']} touches) within "
             f"{p['clearance_atr']:g}x H4 ATR ahead of price"]
    if nxt:
        lines.append(f"Nearest tested level ahead: {nxt[1]:.5g} ({nxt[2]}, {nxt[3]} touches), "
                     f"{nxt[0] / atr_h4:.1f}x H4 ATR away")
    return Setup(
        ctx.inst.symbol, direction, "H4 trend + M15 CHOCH", "market" if at_market else "limit", "actionable",
        entry, (min(entry, close_px), max(entry, close_px)), stop, [], [], "M15", ctx.price,
        technical=lines,
        confirmation="Confirmed: M15 CHOCH closed in the H4 trend direction with room before the next tested level.",
        invalidation=f"M15 close {'below' if direction == 'BUY' else 'above'} {extreme:.5g} (the swing the CHOCH turned from).",
        expiry=ctx.now + timedelta(hours=2),
    )


# ---------------------------------------------------------------- pipeline
BUILDERS = {"sweep_mss": _sweep_mss, "zone_pullback": _zone_pullback, "breakout_retest": _breakout_retest,
            "h4_trend_choch": _h4_trend_choch}
def _h4_trend_choch_quick_tp(ctx: Context, direction: str, frames, params: dict | None = None) -> Setup | None:
    """H4 trend + M15 CHOCH, with one take-profit: fixed pips or the next major level, whichever comes first."""
    p = {"tp_pips": 30.0, "min_rr": 1.5, **(params or {})}
    s = _h4_trend_choch(ctx, direction, frames, {k: v for k, v in p.items() if k not in ("tp_pips", "min_rr")})
    if s is None:
        return None
    tp, src = pips_or_level_target(ctx, direction, s.entry, s.stop, p["tp_pips"], p["min_rr"])
    s.min_rr = p["min_rr"]
    s.setup_type = "H4 trend + M15 CHOCH (quick TP)"
    s.targets, s.target_sources = [tp, tp, tp], [src, "Same as TP1 (single target)", "Same as TP1 (single target)"]
    return s


BUILDERS["h4_choch_quick_tp"] = _h4_trend_choch_quick_tp


def _trend_momentum(ctx: Context, direction: str, frames, params: dict | None = None) -> Setup | None:
    """Time-series momentum with a pullback entry. Direction from the daily trend (price vs its close
    ~3 months ago and vs the 200-day EMA), confirmed by the H4 EMA trend; enter when an H1 pullback
    into the 20 EMA ends with a bullish (bearish) close beyond the previous candle."""
    from ..analysis.indicators import atr as atr_s, ema, rsi
    p = {"momentum_days": 63, "trend_ema": 200, "pullback_bars": 8, "rsi_pullback": 45.0, "min_stop_atr": 1.0,
         **(params or {})}
    d1, h4, h1 = frames.get("D1"), frames.get("H4"), frames.get("H1")
    if d1 is None or h4 is None or h1 is None or len(d1) < max(p["momentum_days"], p["trend_ema"]) + 1 \
            or len(h4) < 60 or len(h1) < 60:
        return None
    sign = 1 if direction == "BUY" else -1
    dc = d1["close"]
    mom = float(dc.iloc[-1] - dc.iloc[-1 - p["momentum_days"]])
    d_ema = float(ema(dc, p["trend_ema"]).iloc[-1])
    if mom * sign <= 0 or (float(dc.iloc[-1]) - d_ema) * sign <= 0:
        return None
    hc = h4["close"]
    e20, e50 = float(ema(hc, 20).iloc[-1]), float(ema(hc, 50).iloc[-1])
    if (e20 - e50) * sign <= 0 or (float(hc.iloc[-1]) - e50) * sign <= 0:
        return None
    c = h1["close"]
    ema20 = ema(c, 20)
    r = rsi(c)
    win = h1.iloc[-p["pullback_bars"] - 1:-1]          # the pullback, before the trigger candle
    w_ema, w_rsi = ema20.iloc[-p["pullback_bars"] - 1:-1], r.iloc[-p["pullback_bars"] - 1:-1]
    touched = ((win["low"] <= w_ema) if sign > 0 else (win["high"] >= w_ema)).any()
    dipped = ((w_rsi <= p["rsi_pullback"]) if sign > 0 else (w_rsi >= 100 - p["rsi_pullback"])).any()
    last, prev = h1.iloc[-1], h1.iloc[-2]
    resumed = (float(last["close"]) - float(ema20.iloc[-1])) * sign > 0 and \
              (float(last["close"]) - float(prev["high"] if sign > 0 else prev["low"])) * sign > 0
    if not (touched and dipped and resumed):
        return None
    a = float(atr_s(h1).iloc[-1])
    close_px = float(last["close"])
    extreme = float(win["low"].min() if sign > 0 else win["high"].max())
    stop = extreme - sign * _buffer(ctx, "H1")
    if (close_px - stop) * sign < p["min_stop_atr"] * a:     # keep the stop outside normal H1 noise
        stop = close_px - sign * p["min_stop_atr"] * a
    at_market = (ctx.price - close_px) * sign <= 0
    entry = ctx.price if at_market else close_px
    if (entry - stop) * sign <= 0:
        return None
    d = "bullish" if sign > 0 else "bearish"
    return Setup(
        ctx.inst.symbol, direction, "Trend momentum pullback", "market" if at_market else "limit", "actionable",
        entry, (min(entry, close_px), max(entry, close_px)), stop, [], [], "H1", ctx.price,
        technical=[f"Daily momentum {d}: close {'above' if sign > 0 else 'below'} its close {p['momentum_days']} days ago "
                   f"and the {p['trend_ema']}-day EMA ({d_ema:.5g})",
                   f"H4 trend {d}: EMA20 {e20:.5g} {'>' if sign > 0 else '<'} EMA50 {e50:.5g}",
                   f"H1 pullback to the 20 EMA with RSI {'≤' if sign > 0 else '≥'} "
                   f"{p['rsi_pullback'] if sign > 0 else 100 - p['rsi_pullback']:g} in the last {p['pullback_bars']} candles",
                   f"H1 candle closed {'above' if sign > 0 else 'below'} the 20 EMA and the previous candle's "
                   f"{'high' if sign > 0 else 'low'} at {close_px:.5g}"],
        confirmation="Confirmed: the pullback ended with a closed H1 candle back in the trend direction.",
        invalidation=f"H1 close {'below' if sign > 0 else 'above'} {extreme:.5g} (the pullback's extreme).",
        expiry=ctx.now + timedelta(hours=3),
    )


BUILDERS["trend_momentum"] = _trend_momentum


def _macd_trend(ctx: Context, direction: str, frames, params: dict | None = None) -> Setup | None:
    """H1 MACD crossover in the trend direction, in trending markets only. The market must be trending as the rest of
    the app defines it (market_condition: H1 ADX, not highly volatile) and a higher timeframe must agree."""
    from ..analysis.indicators import ema, macd
    p = {"fast": 12, "slow": 26, "signal": 9, "zero_line": True, "cross_within_bars": 1, "adx_min": 25.0,
         "skip_high_volatility": True, "trend_tf": "H4", "min_stop_atr": 1.0, "max_stop_atr": 3.0, **(params or {})}
    h1, ind = frames.get("H1"), ctx.mtf.indicators.get("H1", {})
    adx_h1, a = ind.get("adx"), ind.get("atr")
    if h1 is None or len(h1) < p["slow"] + p["signal"] + 20 or adx_h1 is None or not a:
        return None
    if adx_h1 < p["adx_min"] or (p["skip_high_volatility"] and market_condition({"H1": ind}) == "high volatility"):
        return None
    sign = 1 if direction == "BUY" else -1
    d = "bullish" if sign > 0 else "bearish"
    trend_line = None
    if p["trend_tf"] != "off":
        tdf = frames.get(p["trend_tf"])
        if tdf is None or len(tdf) < 60:
            return None
        e20, e50 = float(ema(tdf["close"], 20).iloc[-1]), float(ema(tdf["close"], 50).iloc[-1])
        if (e20 - e50) * sign <= 0 or (float(tdf["close"].iloc[-1]) - e50) * sign <= 0:
            return None
        trend_line = f"{p['trend_tf']} trend {d}: EMA20 {e20:.5g} {'>' if sign > 0 else '<'} EMA50 {e50:.5g}, close beyond EMA50"
    m = macd(h1["close"], p["fast"], p["slow"], p["signal"])
    side = (m["hist"] * sign).to_numpy()           # above 0 = the MACD line is on the trade's side of its signal line
    n = len(side)
    i = n - 1
    while i >= n - p["cross_within_bars"] and side[i] > 0 and side[i - 1] > 0:
        i -= 1
    if i < n - p["cross_within_bars"] or not (side[i] > 0 and side[i - 1] <= 0):
        return None                                # no crossover on the last candles, or it has already crossed back
    line = float(m["macd"].iloc[i])
    if p["zero_line"] and line * sign <= 0:
        return None
    start = i - 1                                  # the pullback: the candles while MACD was on the wrong side
    while start > 0 and side[start - 1] <= 0:
        start -= 1
    seg = h1.iloc[start:]
    extreme = float(seg["low"].min() if sign > 0 else seg["high"].max())
    close_px = float(h1["close"].iloc[i])
    at_market = (ctx.price - close_px) * sign <= 0
    entry = ctx.price if at_market else close_px
    stop = extreme - sign * _buffer(ctx, "H1")
    if (entry - stop) * sign < p["min_stop_atr"] * a:        # keep the stop outside normal H1 noise
        stop = entry - sign * p["min_stop_atr"] * a
    if (entry - stop) * sign > p["max_stop_atr"] * a:
        return None
    return Setup(
        ctx.inst.symbol, direction, "MACD trend crossover", "market" if at_market else "limit", "actionable",
        entry, (min(entry, close_px), max(entry, close_px)), stop, [], [], "H1", ctx.price,
        technical=[f"Trending market: H1 ADX {adx_h1:.0f} (at least {p['adx_min']:g})",
                   *([trend_line] if trend_line else []),
                   f"H1 MACD ({p['fast']}, {p['slow']}, {p['signal']}) crossed {'above' if sign > 0 else 'below'} its signal "
                   f"line {'above' if line > 0 else 'below'} zero; the candle closed at {close_px:.5g} "
                   f"({h1.index[i].isoformat()[:16]} UTC open)"],
        confirmation="Confirmed: the MACD crossover printed on a closed H1 candle.",
        invalidation=f"Price {'below' if sign > 0 else 'above'} {stop:.5g} (beyond the pullback's extreme).",
        expiry=ctx.now + timedelta(hours=2),
    )


BUILDERS["macd_trend"] = _macd_trend


def previous_session(now: datetime) -> tuple[str, datetime, datetime] | None:
    """The most recently finished trading session (Sydney, Asian, London or New York) before now."""
    from .sessions import SESSIONS, _window
    best = None
    for sd in SESSIONS:
        for back in (0, 1, 2, 3):
            s, e = _window(sd, now - timedelta(days=back))
            if s.weekday() >= 5 or e > now:
                continue
            if best is None or e > best[2]:
                best = (sd.name, s, e)
            break
    return best


HTF_LEVEL_PREFIXES = ("H1 ", "H4 ", "D1 ", "W1 ", "Previous day", "Previous week")


def _double_bottom_top(df, sign: int, atr: float, p: dict, extreme_ref: float):
    """W (sign>0) or M (sign<0) on df: two swing lows (highs), the second not beyond the first by more than
    `equal_tol_atr` ATR, one of them at or beyond extreme_ref (the swept level), then a close through the
    neckline (the swing between them) on one of the last `pattern_within_bars` candles."""
    from ..analysis.structure import find_swings
    tail = df.tail(p["pattern_lookback"])
    sw = find_swings(tail, k=p["swing_k"])
    low_kind, high_kind = ("low", "high") if sign > 0 else ("high", "low")
    bottoms = [x for x in sw if x.kind == low_kind]
    n = len(tail)
    close = tail["close"].to_numpy()
    for j in range(len(bottoms) - 1, 0, -1):
        b2, b1 = bottoms[j], bottoms[j - 1]
        if (b1.price - b2.price) * sign > p["equal_tol_atr"] * atr:     # second bottom clearly beyond the first
            continue
        swept = (min(b1.price, b2.price) <= extreme_ref) if sign > 0 else (max(b1.price, b2.price) >= extreme_ref)
        if not swept:
            continue
        necks = [x for x in sw if x.kind == high_kind and b1.idx < x.idx < b2.idx]
        if not necks:
            continue
        neck = max(necks, key=lambda x: x.price * sign)
        for i in range(b2.idx + 1, n):
            if (close[i] - neck.price) * sign > 0:
                if i >= n - p["pattern_within_bars"]:
                    return {"b1": b1, "b2": b2, "neck": neck, "break_i": i, "break_close": float(close[i]),
                            "break_time": tail.index[i].isoformat()}
                break
        return None
    return None


def _session_sweep_wm(ctx: Context, direction: str, frames, params: dict | None = None) -> Setup | None:
    """Sweep of the previous session's low (high), an M15 close back above (below) it or inside its support
    (resistance) range, and a W (M) formation on M15; one take-profit at 80% of the way to the next
    H1-or-higher level."""
    p = {"sweep_within_bars": 8, "zone_atr": 0.3, "pattern_tfs": ["M15"], "pattern_lookback": 120,
         "pattern_within_bars": 6, "equal_tol_atr": 0.5, "swing_k": 2, "entry": "close", "tp_fraction": 0.8,
         "min_rr": 1.5, "skip_near_levels": False, "trend_tf": "H4", **(params or {})}
    m15 = frames.get("M15")
    if m15 is None or len(m15) < 50:
        return None
    sign = 1 if direction == "BUY" else -1
    if p["trend_tf"] != "off":       # only reversals back in the direction of the higher-timeframe trend
        st = ctx.mtf.structures.get(p["trend_tf"])
        if st is None or st.trend != ("bullish" if sign > 0 else "bearish"):
            return None
    prev = previous_session(ctx.now)
    if prev is None:
        return None
    name, s0, e0 = prev
    import pandas as pd
    sess = m15[(m15.index >= pd.Timestamp(s0)) & (m15.index < pd.Timestamp(e0))]
    if len(sess) < 4:
        return None
    level = float(sess["low"].min() if sign > 0 else sess["high"].max())
    from ..analysis.indicators import atr as atr_s
    a15 = float(atr_s(m15).iloc[-1])
    recent = m15[m15.index >= pd.Timestamp(e0)].tail(p["sweep_within_bars"])
    if recent.empty:
        return None
    swept = (recent["low"] < level).any() if sign > 0 else (recent["high"] > level).any()
    if not swept:
        return None
    sweep_px = float(recent["low"].min() if sign > 0 else recent["high"].max())
    last_close = float(m15["close"].iloc[-1])
    if (last_close - (level - sign * p["zone_atr"] * a15)) * sign < 0:   # still beyond the range: no reclaim yet
        return None
    pattern = None
    for tf in p["pattern_tfs"]:
        df = frames.get(tf)
        if df is None or len(df) < 30:
            continue
        a = float(atr_s(df).iloc[-1])
        pat = _double_bottom_top(df, sign, a, p, level)
        if pat:
            pattern = (tf, pat)
            break
    if pattern is None:
        return None
    tf, pat = pattern
    neck = pat["neck"].price
    extreme = min(pat["b1"].price, pat["b2"].price, sweep_px) if sign > 0 else max(pat["b1"].price, pat["b2"].price, sweep_px)
    stop = extreme - sign * _buffer(ctx, "M15")
    ref = pat["break_close"] if p["entry"] == "close" else neck
    at_market = (ctx.price - ref) * sign <= 0
    entry = ctx.price if at_market else ref
    if (entry - stop) * sign <= 0:
        return None
    kinds = {"resistance", "supply", "liquidity"} if sign > 0 else {"support", "demand", "liquidity"}
    ahead = sorted((lv for lv in ctx.levels if lv.kind in kinds and lv.source.startswith(HTF_LEVEL_PREFIXES)
                    and (lv.price - entry) * sign > 0), key=lambda lv: (lv.price - entry) * sign)
    if p["skip_near_levels"]:    # use the first level far enough that 80% of the way still pays the minimum R:R
        risk = abs(entry - stop)
        ahead = [lv for lv in ahead if p["tp_fraction"] * abs(lv.price - entry) >= p["min_rr"] * risk]
    if not ahead:
        return None
    nxt = ahead[0]
    tp = round(entry + p["tp_fraction"] * (nxt.price - entry), 10)
    shape = "W" if sign > 0 else "M"
    s = Setup(
        ctx.inst.symbol, direction, "Session sweep + W/M reversal", "market" if at_market else "limit", "actionable",
        entry, (min(entry, ref), max(entry, ref)), stop, [tp, tp, tp],
        [f"{p['tp_fraction']:.0%} of the way to {nxt.source} ({nxt.price:.5g})",
         "Same as TP1 (single target)", "Same as TP1 (single target)"], tf, ctx.price,
        technical=[f"Previous session: {name} ({s0.astimezone(timezone.utc).strftime('%H:%M')}–{e0.astimezone(timezone.utc).strftime('%H:%M')} UTC), "
                   f"{'low' if sign > 0 else 'high'} {level:.5g}",
                   f"Swept to {sweep_px:.5g}, then M15 closed back {'above' if sign > 0 else 'below'} or within "
                   f"{p['zone_atr']:g}x ATR of it ({last_close:.5g})",
                   f"{tf} {shape} formation: {'bottoms' if sign > 0 else 'tops'} {pat['b1'].price:.5g} and "
                   f"{pat['b2'].price:.5g}, neckline {neck:.5g} broken at {pat['break_time'][:16]} UTC",
                   f"Entry {'on the breakout candle close' if p['entry'] == 'close' else 'on a retracement to the neckline'}",
                   (f"With the {p['trend_tf']} trend ({'bullish' if sign > 0 else 'bearish'} market structure)"
                    if p["trend_tf"] != "off" else "Trend filter off")],
        confirmation=f"Confirmed: {tf} close through the {shape} neckline after the session sweep.",
        invalidation=f"Price {'below' if sign > 0 else 'above'} {extreme:.5g} (the sweep extreme).",
        expiry=ctx.now + timedelta(hours=2),
    )
    s.min_rr = p["min_rr"]
    return s


BUILDERS["session_sweep_wm"] = _session_sweep_wm


# ------------------------------------------------------------ News Shock Retest v5.2 (port of the Pine script)
NSR_PRESETS = {   # "Asset class auto" mode: the v4.1 preset per asset class
    "FX": dict(shock_mult=2.0, retr=0.5, tp1_r=1.0, tp2_r=2.5, hold_bars=24),
    "GOLD": dict(shock_mult=2.0, retr=0.5, tp1_r=1.0, tp2_r=2.0, hold_bars=24),
    "OIL": dict(shock_mult=2.25, retr=0.5, tp1_r=1.0, tp2_r=2.0, hold_bars=24),
    "CRYPTO": dict(shock_mult=2.5, retr=0.5, tp1_r=1.0, tp2_r=2.5, hold_bars=36),
    "INDEX": dict(shock_mult=2.25, retr=0.4, tp1_r=1.0, tp2_r=2.0, hold_bars=16),
}
# "Per-pair table" mode, copied from the v5 script: shock (x ATR), pullback depth, and optionally an
# alternative preset (alt_shock / alt_retr) and a TP1 override (tp1: 50% off there, the rest at the table TP).
# w: the per-pair "market reaction weight" on the DXY / US10Y / VIX reaction (2.0 where the script gives none).
# days (v5.2): the pair's best entry weekdays as a mask, Mon=1 Tue=2 Wed=4 Thu=8 Fri=16 (missing = all, 31).
NSR_TABLE = {
    "EURCHF": dict(shock=1.25, retr=0.6),
    "EURAUD": dict(shock=1.5, retr=0.2, days=15),
    "NZDUSD": dict(shock=1.0, retr=0.4, w=0.5),
    "USDCHF": dict(shock=1.0, retr=0.1, days=11),
    "EURJPY": dict(shock=1.5, retr=0.15, days=28),
    "GBPAUD": dict(shock=1.25, retr=0.3, tp1=2.25, w=1.0, days=30),
    "GBPCHF": dict(shock=2.0, retr=0.45, days=27),
    "AUDNZD": dict(shock=1.75, retr=0.25),
    "EURNZD": dict(shock=1.25, retr=0.55, days=7),
    "AUDJPY": dict(shock=1.0, retr=0.4, days=24),
    "NZDCHF": dict(shock=1.5, retr=0.6),
    "GBPUSD": dict(shock=1.5, retr=0.8, tp1=1.0, w=0.8, days=30),
    "CHFJPY": dict(shock=1.25, retr=0.45, alt_shock=1.75, alt_retr=0.5, days=9),
    "AUDUSD": dict(shock=2.25, retr=0.25),
    "NZDCAD": dict(shock=1.5, retr=0.4, days=27),
    "AUDCAD": dict(shock=1.0, retr=0.2, days=19),
    "EURUSD": dict(shock=1.75, retr=0.75),
    "USDCAD": dict(shock=1.0, retr=0.3, days=23),
    "GBPCAD": dict(shock=1.75, retr=0.45, days=28),
    "GBPNZD": dict(shock=1.0, retr=0.4, days=27),
    "NZDJPY": dict(shock=1.5, retr=0.25, days=19),
    "USDJPY": dict(shock=1.25, retr=0.9, days=27),
    "GBPJPY": dict(shock=1.5, retr=0.15, days=23),
    "XAUUSD": dict(shock=1.0, retr=0.1, days=10),
    "DE30": dict(shock=1.25, retr=0.35, days=9),
    "NAS100": dict(shock=2.0, retr=0.65, w=10.0, days=30),
    "SPX500": dict(shock=2.0, retr=0.45, days=20),
    "USOIL": dict(shock=1.75, retr=0.35, w=1.4, days=11),
    "JP225": dict(shock=1.0, retr=0.25, tp1=1.0, w=2.1),
}
NSR_DEFAULTS = {"timeframe": "H1", "settings_mode": "per_pair", "use_alt": False, "table_tp_r": 2.5,
                "breakeven": True, "be_at": 0.5, "allow_long": True, "allow_short": True,
                "shock_mult": 2.0, "retr": 0.5, "tp1_r": 1.0, "tp2_r": 2.5,
                "hold_bars": 24, "atr_len": 14, "body_min": 0.5, "ignore_gaps": True, "gap_max": 1.0, "arm_bars": 8,
                "sl_buf": 0.1, "min_risk": 0.5, "max_risk": 3.0, "bias_filter": "not_against", "strength_min": 10.0,
                "backtest_from": "2015-01-01", "use_days": True, "day_tz": "UTC",
                "f_shock_min": 0.0, "f_score_min": 0.0, "f_trend": False, "f_hour_on": False, "f_hour_from": 22,
                "f_hour_to": 6, "skip_mon": False, "skip_tue": False, "skip_wed": False, "skip_thu": False,
                "skip_fri": False, "use_reaction": True, "react_w": 2.0, "z_len": 50, "align_min": 0.5}
NSR_TABLE_W = 2.0    # the script's reaction weight for table pairs that do not set their own


def nsr_key(symbol: str) -> str:
    """The script's f_key: whatever name the broker uses -> the key in the per-pair table."""
    t = symbol.upper()
    for key, prefixes in (("XAUUSD", ("XAUUSD", "GOLD")),
                          ("DE30", ("DE30", "DE40", "GER30", "GER40", "DAX", "GERMANY", "DEU40", "GRXEUR")),
                          ("NAS100", ("NAS100", "US100", "USTEC", "NDX", "NASDAQ")),
                          ("SPX500", ("SPX", "US500", "SP500")),
                          ("USOIL", ("USOIL", "WTI", "XTIUSD", "CL1")),
                          ("JP225", ("JP225", "JPN225", "NIKKEI", "NI225", "NIK225", "N225"))):
        if t.startswith(prefixes):
            return key
    return t[:6] if len(t) >= 6 else t


def nsr_settings(inst, params: dict | None) -> tuple[dict, str]:
    """Merge the defaults, your params and the chosen mode's preset. Returns (settings, description)."""
    p = {**NSR_DEFAULTS, **(params or {})}
    if p.pop("auto_preset", False) and "settings_mode" not in (params or {}):
        p["settings_mode"] = "asset_class"       # saved v4.1 copies
    mode = p["settings_mode"]
    if mode == "asset_class":
        cls = nsr_class(inst)
        p.update(NSR_PRESETS[cls])
        return p, f"asset class preset ({cls})"
    if mode == "per_pair":
        key = nsr_key(inst.symbol)
        edits = p.get("pair_table") or {}
        row = edits.get(key) or NSR_TABLE.get(key)
        if row is None:
            return p, f"{key} is not in the per-pair table, so your manual settings"
        alt = p["use_alt"] and row.get("alt_shock") is not None
        p["shock_mult"] = row["alt_shock"] if alt else row["shock"]
        p["retr"] = row["alt_retr"] if alt else row["retr"]
        p["tp2_r"] = p["table_tp_r"]
        p["tp1_r"] = row["tp1"] if row.get("tp1") is not None else p["table_tp_r"]
        p["react_w"] = row["w"] if row.get("w") is not None else NSR_TABLE_W
        p["day_mask"] = (row.get("days") or 31) if p["use_days"] else 31
        return p, (f"per-pair table {key}" + (" (your edited row)" if key in edits else "")
                   + (" (alternative preset)" if alt else ""))
    return p, "your manual settings"


NSR_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri")


def nsr_days_text(mask: int) -> str:
    """The script's f_days: 31 -> "ALL", else the listed weekdays."""
    return "ALL" if mask == 31 else " ".join(d for i, d in enumerate(NSR_DAYS) if mask >> i & 1)


def nsr_day_ok(mask: int, t, tz: str) -> bool:
    """v5.2 best days: is the entry candle's weekday (in tz) one of the pair's days? 31 = every day."""
    if mask == 31:
        return True
    wd = pd.Timestamp(t).tz_convert(ZoneInfo(tz)).weekday()      # Mon = 0
    return wd < 5 and bool(mask >> wd & 1)


def _ema_pine(close, n: int):
    """Pine's ta.ema: na for the first n-1 bars, seeded with the SMA of the first n, then alpha 2/(n+1)."""
    import numpy as np
    c = close.to_numpy(float)
    out = np.full(len(c), np.nan)
    if len(c) >= n:
        out[n - 1] = c[:n].mean()
        a = 2 / (n + 1)
        for i in range(n, len(c)):
            out[i] = a * c[i] + (1 - a) * out[i - 1]
    return out


def nsr_filters(ctx: Context, df, p: dict, hit: dict, sign: int) -> str | None:
    """v5.2 'Optional filters' (all off by default), on the entry candle. Returns why it is blocked, or None."""
    import math
    t = pd.Timestamp(df.index[-1])
    if p["f_shock_min"] > 0 and (hit.get("shock_raw") or 0) / p["shock_mult"] < p["f_shock_min"]:
        return "shock smaller than the minimum"
    if p["f_score_min"] > 0:
        score, _ = nsr_reaction(ctx, p, df.index, df.index[-1])
        if (score or 0.0) * sign < p["f_score_min"]:
            return "fundamental score below the minimum"
    if p["f_trend"]:
        ema = _ema_pine(df["close"], 200)[-1]
        if math.isnan(ema) or not (df["close"].iloc[-1] - ema) * sign > 0:
            return "against the 200-EMA trend"
    if p["f_hour_on"]:
        hr, a, b = t.tz_convert("UTC").hour, p["f_hour_from"], p["f_hour_to"]
        if (a <= hr < b) if a <= b else (hr >= a or hr < b):
            return "inside the skipped UTC hours"
    wd = t.tz_convert(ZoneInfo(p["day_tz"])).weekday()
    if wd < 5 and p[("skip_mon", "skip_tue", "skip_wed", "skip_thu", "skip_fri")[wd]]:
        return "a skipped weekday"
    return None


def nsr_class(inst) -> str:
    from ..instruments import Category
    sym = inst.symbol.upper()
    if inst.category in (Category.MAJOR, Category.MINOR, Category.EXOTIC):
        return "FX"
    if sym.startswith(("XAU", "GOLD")):
        return "GOLD"
    if sym.startswith(("USOIL", "UKOIL", "WTI", "BRENT", "CL")):
        return "OIL"
    if inst.is_crypto:
        return "CRYPTO"
    return "INDEX"


def _rma_atr(df, n: int):
    import numpy as np
    h, l, c = (df[k].to_numpy(float) for k in ("high", "low", "close"))
    pc = np.r_[np.nan, c[:-1]]
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    tr[0] = h[0] - l[0]
    out = np.full(len(tr), np.nan)
    if len(tr) >= n:
        out[n - 1] = tr[:n].mean()
        for i in range(n, len(tr)):
            out[i] = (out[i - 1] * (n - 1) + tr[i]) / n
    return out


def nsr_replay(df, p: dict) -> dict | None:
    """Run the indicator's arm/cancel/entry rules over the closed candles in df. Returns the entry if the
    LAST candle is a pullback entry (wick into the level, rejection close), else None."""
    import math
    o, h, l, c = (df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    atr = _rma_atr(df, p["atr_len"])
    n = len(df)
    start = max(1, n - (p["arm_bars"] + 3) * 4)
    pdir, phi, plo, plvl, pbar = 0, math.nan, math.nan, math.nan, 0
    shock, shock_raw = None, None
    for i in range(start, n):
        a, a1 = atr[i], atr[i - 1]
        if math.isnan(a) or math.isnan(a1) or a1 <= 0:
            continue
        # 1) cancel
        if pdir != 0 and i > pbar and ((c[i] < plo if pdir == 1 else c[i] > phi) or i - pbar > p["arm_bars"]):
            pdir = 0
        # 2) entry
        entered = False
        if pdir != 0 and i > pbar:
            sl = plo - p["sl_buf"] * a if pdir == 1 else phi + p["sl_buf"] * a
            risk = (c[i] - sl) * pdir
            touch = (l[i] <= plvl < c[i]) if pdir == 1 else (h[i] >= plvl > c[i])
            if touch and p["min_risk"] * a <= risk <= p["max_risk"] * a:
                if i == n - 1:
                    return {"dir": pdir, "entry": float(c[i]), "stop": float(sl), "atr": float(a), "level": float(plvl),
                            "shock_hi": float(phi), "shock_lo": float(plo), "shock_x": shock, "shock_raw": shock_raw, "shock_time": df.index[pbar],
                            "bars_since": i - pbar}
                pdir, entered = 0, True     # an earlier entry used this shock
        # 4) arm (only when no trade was opened on this bar)
        rng = h[i] - l[i]
        sx = rng / a1
        body_ok = rng > 0 and abs(c[i] - o[i]) / rng >= p["body_min"]
        gap = abs(o[i] - c[i - 1]) > p["gap_max"] * a1
        if not entered and sx >= p["shock_mult"] and body_ok and not (p["ignore_gaps"] and gap) and c[i] != o[i]:
            pdir = 1 if c[i] > o[i] else -1
            phi, plo, pbar, shock, shock_raw = h[i], l[i], i, round(float(sx), 2), float(sx)
            plvl = h[i] - p["retr"] * rng if pdir == 1 else l[i] + p["retr"] * rng
    return None


def nsr_reaction(ctx: Context, p: dict, index, at) -> tuple[float | None, str]:
    """The v5 market reaction score at the shock candle: react x the pair's reaction weight. None when the
    instrument's reaction feeds are not available from MT5 or Yahoo (or the reaction is switched off)."""
    from ..data import reaction as rx
    if not p.get("use_reaction", True):
        return None, "market reaction off"
    feeds = ctx.reaction or {}
    cls = nsr_class(ctx.inst)
    if cls == "FX" and "USD" not in (ctx.inst.base, ctx.inst.quote):
        return None, "no USD in the pair, so no DXY reaction (as in the script)"
    need = rx.USED[cls]
    have = [f for f in need if f in feeds]
    if not have:
        return None, f"no {'/'.join(need)} from MT5 or Yahoo"
    z = {}
    for f in have:
        zs = rx.z_sum(feeds[f], index, int(p.get("z_len", 50)))
        z[f] = float(zs.asof(at)) if len(zs) else 0.0
    score = rx.react(ctx.inst, cls, z) * float(p.get("react_w", 2.0))
    missing = [f for f in need if f not in feeds]
    desc = (f"market reaction {score:+.2f} (weight {p.get('react_w', 2.0):g}; "
            + ", ".join(f"z{f} {v:+.2f}" for f, v in z.items())
            + (f"; {'/'.join(missing)} not available from MT5 or Yahoo, counted as 0" if missing else "") + ")")
    return score, desc


def nsr_bias(ctx: Context, direction: str, p: dict, reaction: tuple[float | None, str] | None = None) -> tuple[bool, str]:
    """The indicator's fundamental filter, rebuilt from what the app has: the official-news verdict for this
    instrument, for currencies the currency-strength difference, and the v5 market reaction (DXY / US10Y / VIX
    from MT5, x the pair's weight). Returns (allowed, explanation)."""
    if p["bias_filter"] == "off":
        return True, "Fundamental filter off."
    sign = 1 if direction == "BUY" else -1
    score, rdesc = reaction or (None, "market reaction not computed")
    if p["bias_filter"] == "reaction":
        # v5's own rule (without TradingView's economic data): the score must reach the minimum agreement.
        if score is None:
            return False, f"Market reaction must agree, but {rdesc}."
        return score * sign >= p["align_min"], f"Market reaction must reach {p['align_min']:g}: {rdesc}."
    votes = []
    if score is not None and abs(score) >= p["align_min"]:
        votes.append(("market reaction", 1 if score * sign > 0 else -1))
    if ctx.news and ctx.news.get("verdict") in ("supports", "opposes"):
        votes.append(("news", 1 if ctx.news["verdict"] == "supports" else -1))
    if ctx.strength_diff is not None and abs(ctx.strength_diff) >= p["strength_min"]:
        votes.append(("currency strength", 1 if ctx.strength_diff * sign > 0 else -1))
    net = sum(v for _, v in votes)
    desc = ", ".join(f"{k} {'agrees' if v > 0 else 'disagrees'}" for k, v in votes) or "no news, strength or reaction reading"
    desc += f"; {rdesc}"
    if p["bias_filter"] == "must_agree":
        return net > 0, f"Fundamentals must agree: {desc}."
    return net >= 0, f"Fundamentals must not disagree: {desc}."


def _news_shock_retest(ctx: Context, direction: str, frames, params: dict | None = None) -> Setup | None:
    """News Shock Retest v5.2: a big shock candle arms a setup; enter on the pullback into it with a rejection
    close. Settings come from the per-pair table (default), the asset-class preset or your own numbers. With
    TP1 below TP2, 50% closes at TP1 and the stop goes to break-even; with TP1 = TP2 the whole position closes
    there. Optionally the stop goes to break-even part-way to TP2. Time stop after N candles."""
    p, src = nsr_settings(ctx.inst, params)
    sign = 1 if direction == "BUY" else -1
    if not (p["allow_long"] if sign > 0 else p["allow_short"]):
        return None
    start = None
    if p["backtest_from"]:
        start = datetime.fromisoformat(p["backtest_from"]).replace(tzinfo=timezone.utc)
        if ctx.now < start:
            return None
    df = frames.get(p["timeframe"])
    if df is None or len(df) < p["atr_len"] + 10:
        return None
    hit = nsr_replay(df, p)
    if hit is None or hit["dir"] != sign:
        return None
    st = hit["shock_time"]
    st = st.to_pydatetime() if hasattr(st, "to_pydatetime") else st
    if start is not None and st < start:
        return None                           # the script only arms on shocks after "backtest from"
    mask = p.get("day_mask", 31)
    if not nsr_day_ok(mask, df.index[-1], p["day_tz"]):
        return None                           # v5.2: not one of this pair's best days
    if nsr_filters(ctx, df, p, hit, sign) is not None:
        return None                           # v5.2 optional filters
    ok, why = nsr_bias(ctx, direction, p, nsr_reaction(ctx, p, df.index, hit["shock_time"]))
    if not ok:
        return None
    entry, stop = hit["entry"], hit["stop"]
    risk = abs(entry - stop)
    tp1, tp2 = entry + sign * risk * p["tp1_r"], entry + sign * risk * p["tp2_r"]
    full = p["tp1_r"] >= p["tp2_r"]
    be_r = round(p["tp2_r"] * p["be_at"], 4) if p["breakeven"] else None
    if be_r is not None and not full and be_r >= p["tp1_r"]:
        be_r = None                           # TP1 already moves the stop to break-even first
    tf_min = {"M15": 15, "M30": 30, "H1": 60, "H4": 240}[p["timeframe"]]
    hold_until = ctx.now + timedelta(minutes=tf_min * p["hold_bars"])
    if full:
        tps, srcs, weights = [tp2, tp2, tp2], [f"{p['tp2_r']:g}R: closes the whole position",
                                               "Same as TP1 (single target)", "Same as TP1 (single target)"], [1.0, 0.0, 0.0]
    else:
        tps, srcs, weights = [tp1, tp2, tp2], [f"{p['tp1_r']:g}R: closes 50%, stop to break-even",
                                               f"{p['tp2_r']:g}R: closes the rest", "Same as TP2"], [0.5, 0.0, 0.5]
    s = Setup(
        ctx.inst.symbol, direction, "News shock retest", "market", "actionable",
        entry, (entry, entry), stop, tps, srcs, p["timeframe"], ctx.price,
        technical=[f"Shock candle {st.astimezone(timezone.utc).strftime('%d %b %H:%M')} UTC: range "
                   f"{hit['shock_x']:g}x ATR (needs {p['shock_mult']:g}x), {'bullish' if sign > 0 else 'bearish'}",
                   f"Pullback level {hit['level']:.5g} ({p['retr']:.0%} of the candle), touched and rejected "
                   f"{hit['bars_since']} candle(s) later",
                   f"Stop beyond the shock candle {'low' if sign > 0 else 'high'} + {p['sl_buf']:g}x ATR",
                   f"Settings: {src}; time stop {p['hold_bars']} {p['timeframe']} candles"
                   + (f"; best days {nsr_days_text(mask)} ({p['day_tz']})" if mask != 31 else "")
                   + (f"; stop to break-even at +{be_r:g}R" if be_r is not None else ""), why],
        confirmation=f"Confirmed: {p['timeframe']} candle wicked into {hit['level']:.5g} and closed back "
                     f"{'above' if sign > 0 else 'below'} it.",
        invalidation=f"Price {'below' if sign > 0 else 'above'} {stop:.5g} (shock candle extreme plus buffer).",
        expiry=ctx.now + timedelta(hours=1),
    )
    s.min_rr = min(p["tp1_r"], p["tp2_r"])   # the indicator's own TP1; the account minimum does not apply
    s.tp_weights = weights
    s.be_r = be_r
    s.close_by = hold_until
    s.close_reason = f"Time stop: {p['hold_bars']} {p['timeframe']} candles after entry."
    return s


BUILDERS["news_shock_retest"] = _news_shock_retest


# ------------------------------------------------- A.P.A (Advanced Price Action)
_TF_DELTA = {"M5": timedelta(minutes=5), "M15": timedelta(minutes=15), "M30": timedelta(minutes=30),
             "H1": timedelta(hours=1), "H4": timedelta(hours=4), "D1": timedelta(days=1)}


def _apa(ctx: Context, direction: str, frames, params: dict | None = None) -> Setup | None:
    """A.P.A, Advanced Price Action: Analysis -> Point of interest -> Action.

    Analysis: trade only with the higher-timeframe bias, and buy only in the discount half (sell only in
    the premium half) of the POI timeframe's current dealing range (last swing high to last swing low).
    Point of interest: an unmitigated order block or FVG on the POI timeframe (H4 by default) in the bias
    direction, which price left and has now come back into.
    Action: after the tap, a lower-timeframe (M15) change of character in the trade direction. Enter on the
    M15 FVG / order block left by that move (or the broken M15 level), stop beyond the tap extreme."""
    p = {"poi_tf": "H4", "entry_tf": "M15", "zone": "any", "discount_only": True, "max_atr_distance": 1.0,
         "tap_within_bars": 24, "choch_within_bars": 12, "require_sweep": False, "stop_at": "tap", **(params or {})}
    return _apa_core(ctx, direction, frames, p, "A.P.A (Advanced Price Action)", 6)


def _apa_ltf(ctx: Context, direction: str, frames, params: dict | None = None) -> Setup | None:
    """The quick A.P.A: an H1 point of interest and an M15 entry like A.P.A MTF, with a more recent tap and change of
    character and a shorter expiry."""
    p = {"poi_tf": "H1", "entry_tf": "M15", "zone": "any", "discount_only": True, "max_atr_distance": 1.0,
         "tap_within_bars": 12, "choch_within_bars": 4, "require_sweep": False, "stop_at": "tap", **(params or {})}
    return _apa_core(ctx, direction, frames, p, "A.P.A LTF (H1 POI, M15 entry)", 2)


def _apa_mtf(ctx: Context, direction: str, frames, params: dict | None = None) -> Setup | None:
    """A.P.A with an H1 point of interest and an M15 entry."""
    p = {"poi_tf": "H1", "entry_tf": "M15", "zone": "any", "discount_only": True, "max_atr_distance": 1.0,
         "tap_within_bars": 16, "choch_within_bars": 8, "require_sweep": False, "stop_at": "tap", **(params or {})}
    return _apa_core(ctx, direction, frames, p, "A.P.A MTF (H1 POI, M15 entry)", 3)


def _apa_core(ctx: Context, direction: str, frames, p: dict, label: str, expiry_h: float) -> Setup | None:
    import pandas as pd
    tf, etf = p["poi_tf"], p["entry_tf"]
    htf = ctx.mtf.structures.get(tf)
    m15 = ctx.mtf.structures.get(etf)
    df = frames.get(etf)
    atr = ctx.mtf.indicators.get(tf, {}).get("atr")
    if htf is None or m15 is None or df is None or not len(df) or not atr:
        return None
    d = "bullish" if direction == "BUY" else "bearish"
    sign = 1 if direction == "BUY" else -1
    pool = ((htf.order_blocks if p["zone"] in ("any", "order_block") else [])
            + (htf.fvgs if p["zone"] in ("any", "fvg") else []))
    zones = [z for z in pool if not z.mitigated and z.kind.startswith(d)]
    # Near enough to matter: price inside the zone or within max_atr_distance of its near edge.
    if sign > 0:
        zones = [z for z in zones if z.bottom <= ctx.price and ctx.price - z.top <= p["max_atr_distance"] * atr]
    else:
        zones = [z for z in zones if z.top >= ctx.price and z.bottom - ctx.price <= p["max_atr_distance"] * atr]
    range_note = None
    if p["discount_only"]:
        highs = [s for s in htf.swings if s.kind == "high"]
        lows = [s for s in htf.swings if s.kind == "low"]
        if not highs or not lows or highs[-1].price <= lows[-1].price:
            return None
        hi, lo = highs[-1].price, lows[-1].price
        eq = (hi + lo) / 2
        zones = [z for z in zones if (z.mid <= eq if sign > 0 else z.mid >= eq)]
        range_note = (f"{tf} dealing range {lo:.5g}-{hi:.5g}: POI in the "
                      f"{'discount' if sign > 0 else 'premium'} half (equilibrium {eq:.5g})")
    if not zones:
        return None
    zones.sort(key=lambda z: abs(ctx.price - (z.top if sign > 0 else z.bottom)))

    lows, highs = df["low"].to_numpy(), df["high"].to_numpy()
    n = len(df)
    buf = _buffer(ctx, etf)
    pending = None
    for z in zones:
        edge, far = (z.top, z.bottom) if sign > 0 else (z.bottom, z.top)
        zone_txt = f"{tf} {'order block' if 'ob' in z.kind else 'FVG'} {z.bottom:.5g}-{z.top:.5g} ({z.time[:16]} UTC)"
        # The tap (on the entry timeframe) must come after price has left the zone (the move that created it is not a tap).
        start = pd.Timestamp(z.time) + 2 * _TF_DELTA.get(tf, timedelta(hours=4))
        pos0 = int(df.index.searchsorted(start))
        left, tap = False, None
        for i in range(pos0, n):
            away = lows[i] > edge if sign > 0 else highs[i] < edge
            if away:
                left = True
            elif left and i >= n - p["tap_within_bars"]:
                tap = i
                break
        lines = [f"Analysis: higher-timeframe bias {ctx.mtf.bias}"] + ([range_note] if range_note else [])
        lines.append(f"POI: unmitigated {zone_txt} in the bias direction")
        choch = sweep = None
        if tap is not None:
            choch = next((e for e in reversed(m15.events) if e.kind == "CHOCH" and e.direction == d
                          and e.idx >= tap and e.idx >= n - p["choch_within_bars"]), None)
        if choch is not None and p["require_sweep"]:
            sweep = next((e for e in reversed(m15.events) if e.kind == "SWEEP" and e.direction == d
                          and tap - 4 <= e.idx <= choch.idx), None)
            if sweep is None:
                choch = None
        if choch is None:
            if pending is None:
                lines.append("Action: " + (f"POI tapped at {df.index[tap].isoformat()[:16]} UTC; waiting for an "
                                           f"{etf} {d} CHOCH" if tap is not None else "waiting for price to tap the POI"))
                pending = Setup(
                    ctx.inst.symbol, direction, label, "limit", "pending_confirmation",
                    edge, (z.bottom, z.top), far - sign * buf, [], [], etf, ctx.price,
                    technical=lines,
                    confirmation=f"Wait for price to tap the {tf} POI and print an {etf} {d} CHOCH"
                                 + (" after a liquidity sweep" if p["require_sweep"] else "") + " before entering.",
                    invalidation=f"{tf} close {'below' if sign > 0 else 'above'} {far:.5g} (POI fails).",
                    expiry=ctx.now + timedelta(hours=expiry_h),
                )
            continue
        extreme = float(lows[tap:].min()) if sign > 0 else float(highs[tap:].max())
        ref = extreme if p["stop_at"] == "tap" else far
        stop = ref - sign * buf
        ezones = [x for x in m15.fvgs + m15.order_blocks if not x.mitigated and x.idx >= tap and x.kind.startswith(d)]
        if ezones:
            ez = max(ezones, key=lambda x: x.idx)
            ezone = (ez.bottom, ez.top)
            src = f"{etf} {'FVG' if 'fvg' in ez.kind else 'order block'} left by the CHOCH move"
        else:
            ezone = (choch.level, choch.level)
            src = f"retest of the broken {etf} structure level"
        entry = ezone[1] if sign > 0 else ezone[0]
        order = "limit"
        if (ctx.price - entry) * sign <= 0:          # price already back at (or better than) the entry
            entry, order = ctx.price, "market"
        if (entry - stop) * sign <= 0:
            continue
        lines.append(f"Action: POI tapped at {df.index[tap].isoformat()[:16]} UTC, then {etf} {d} CHOCH through "
                     f"{choch.level:.5g} ({choch.time[:16]} UTC)")
        if sweep is not None:
            lines.append(f"{etf} {sweep.detail} at {sweep.level:.5g} before the CHOCH")
        lines.append(f"Entry at {src}")
        return Setup(
            ctx.inst.symbol, direction, label, order, "actionable",
            entry, ezone, stop, [], [], etf, ctx.price,
            technical=lines,
            confirmation=f"Confirmed: price reacted from the POI with an {etf} CHOCH. Enter on the retrace; do not chase.",
            invalidation=f"{etf} close {'below' if sign > 0 else 'above'} {ref:.5g} "
                         f"({'the tap extreme' if p['stop_at'] == 'tap' else 'the far side of the POI'}).",
            expiry=ctx.now + timedelta(hours=expiry_h),
        )
    return pending


BUILDERS["apa"] = _apa
BUILDERS["apa_ltf"] = _apa_ltf
BUILDERS["apa_mtf"] = _apa_mtf


# ------------------------------------------------------- timeframe alignment
MTF_PRESETS = {"intraday": ("H4", "H1", "M15"), "swing": ("W1", "D1", "H4")}
MTF_EXPIRY_H = {"M15": 2, "H1": 4, "H4": 8}
_TF_RANK = {"M5": 0, "M15": 1, "M30": 2, "H1": 3, "H4": 4, "D1": 5, "W1": 6, "MN1": 7}
_TF_MINUTES = {"M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440, "W1": 10080}


def _level_tf(source: str) -> str | None:
    """Timeframe a level was built on, read from its label ('H4 swing cluster', 'Previous week high')."""
    head = source.split(" ", 1)[0]
    if head in _TF_RANK:
        return head
    if source.startswith("Previous day"):
        return "D1"
    if source.startswith("Previous week"):
        return "W1"
    return None


def htf_targets(ctx: Context, frames, direction: str, entry: float, stop: float, htf: str):
    """TP1-TP3 at opposing levels built on `htf` or higher (the 'next HTF level'). Returns ([], []) when
    none gives the minimum R:R, so the setup falls back to the standard targets."""
    sign = 1 if direction == "BUY" else -1
    risk = abs(entry - stop)
    if not risk:
        return [], []
    opposing = {"resistance", "supply", "liquidity"} if sign > 0 else {"support", "demand", "liquidity"}
    cands = [(lv.price, lv.source) for lv in ctx.levels
             if lv.kind in opposing and _TF_RANK.get(_level_tf(lv.source) or "", -1) >= _TF_RANK[htf]]
    tfs = [t for t in ("H4", "D1", "W1", "MN1") if _TF_RANK[t] >= _TF_RANK[htf]]
    cands += [(px, f"{tf} swing level ({n} touch{'es' if n > 1 else ''})")
              for px, tf, n in tested_levels(ctx, frames, tfs, 1)]
    beyond = sorted([c for c in cands if (c[0] - entry) * sign > 0], key=lambda c: (c[0] - entry) * sign)
    targets, sources = [], []
    for px, src in beyond:
        front = px - sign * min(0.05 * risk, abs(px - entry) * 0.05)     # fill before the reaction
        if not targets and (front - entry) * sign < ctx.cfg.min_rr * risk:
            continue
        if targets and (front - targets[-1]) * sign < 0.5 * risk:
            continue
        targets.append(round(front, 10))
        sources.append(f"{src} (HTF level)")
        if len(targets) == 3:
            break
    if not targets:
        return [], []
    while len(targets) < 3:
        nxt = targets[-1] + sign * risk
        targets.append(round(nxt, 10))
        sources.append(f"Projection ({abs(nxt - entry) / risk:.1f}R, no further HTF level)")
    return targets, sources


def _engulfing(df, i: int, sign: int) -> bool:
    o, c = df["open"].to_numpy(), df["close"].to_numpy()
    if i < 1:
        return False
    if sign > 0:
        return c[i - 1] < o[i - 1] and c[i] > o[i] and c[i] >= o[i - 1] and o[i] <= c[i - 1] \
            and (c[i] - o[i]) > (o[i - 1] - c[i - 1])
    return c[i - 1] > o[i - 1] and c[i] < o[i] and c[i] <= o[i - 1] and o[i] >= c[i - 1] \
        and (o[i] - c[i]) > (c[i - 1] - o[i - 1])


def _mtf_alignment(ctx: Context, direction: str, frames, params: dict | None = None) -> Setup | None:
    """Top-down timeframe alignment. The higher timeframe sets the direction (structure + EMA), the
    middle timeframe must have pulled back to value in that direction, and the lower timeframe times the
    entry with a CHOCH or an engulfing candle at the pullback. Stop beyond the lower-timeframe swing,
    targets at the next higher-timeframe level."""
    from ..analysis.indicators import ema
    p = {"preset": "intraday", "htf_ema": 50, "require_ema": True, "require_pullback": True,
         "pullback_within_bars": 12, "min_pullback_atr": 0.5, "value_ema": 50, "value_atr": 0.5,
         "trigger": "either", "trigger_within_bars": None, "max_extension_atr": 1.5,
         "targets": "htf_levels", "news_blackout": True, **(params or {})}
    htf, mid, ltf = MTF_PRESETS[p["preset"]]
    sign = 1 if direction == "BUY" else -1
    d = "bullish" if sign > 0 else "bearish"
    if p["news_blackout"] and ctx.event_risk:
        return None                                      # stand aside around high-impact releases
    h_st, m_st, l_st = (ctx.mtf.structures.get(t) for t in (htf, mid, ltf))
    h_df, m_df, l_df = (frames.get(t) for t in (htf, mid, ltf))
    if None in (h_st, m_st, l_st) or h_df is None or m_df is None or l_df is None:
        return None
    m_atr = ctx.mtf.indicators.get(mid, {}).get("atr")
    if not m_atr:
        return None

    # 1. Higher timeframe: structure trend (HH/HL or LH/LL) and price on the right side of its EMA.
    if h_st.trend != d:
        return None
    h_close = float(h_df["close"].iloc[-1])
    h_ema = None
    if p["require_ema"]:
        if len(h_df) < p["htf_ema"]:
            return None
        h_ema = float(ema(h_df["close"], p["htf_ema"]).iloc[-1])
        if (h_close - h_ema) * sign <= 0:
            return None
    side = "low" if sign > 0 else "high"
    h_swing = next((sw for sw in reversed(h_st.swings) if sw.kind == side), None)
    lines = [f"{htf} bias {d}: market structure {'higher highs and higher lows' if sign > 0 else 'lower highs and lower lows'}"
             + (f", close {'above' if sign > 0 else 'below'} the {p['htf_ema']} EMA ({h_ema:.5g})" if h_ema else "")]

    # 2. Middle timeframe: a pullback against the bias that reached value.
    if p["require_pullback"]:
        win = m_df.iloc[-p["pullback_within_bars"]:]
        ext_i = int(win["high"].to_numpy().argmax() if sign > 0 else win["low"].to_numpy().argmin())
        after = win.iloc[ext_i:]
        if len(after) < 2:
            return None
        anchor_i = int(after["low"].to_numpy().argmin() if sign > 0 else after["high"].to_numpy().argmax())
        anchor = float(after["low"].iloc[anchor_i] if sign > 0 else after["high"].iloc[anchor_i])
        anchor_t = after.index[anchor_i]
        top = float(win["high"].iloc[ext_i] if sign > 0 else win["low"].iloc[ext_i])
        if (top - anchor) * sign < p["min_pullback_atr"] * m_atr:
            return None
        tol = p["value_atr"] * m_atr
        values = []
        if len(m_df) >= p["value_ema"]:
            v_ema = ema(m_df["close"], p["value_ema"]).loc[anchor_t]
            if (anchor - float(v_ema)) * sign <= tol:
                values.append(f"{mid} {p['value_ema']} EMA ({float(v_ema):.5g})")
        for z in m_st.order_blocks + m_st.fvgs:
            if z.kind.startswith(d) and not z.mitigated and z.bottom - tol <= anchor <= z.top + tol:
                values.append(f"{mid} {'order block' if z.kind.endswith('_ob') else 'FVG'} {z.bottom:.5g}-{z.top:.5g}")
                break
        sr = {"support", "demand"} if sign > 0 else {"resistance", "supply"}
        lvl = next((lv for lv in sorted(ctx.levels, key=lambda lv: abs(lv.price - anchor))
                    if lv.kind in sr and abs(lv.price - anchor) <= tol), None)
        if lvl:
            values.append(f"{lvl.source} at {lvl.price:.5g}")
        bos = next((e for e in reversed(m_st.events) if e.kind == "BOS" and e.direction == d), None)
        if bos and abs(bos.level - anchor) <= tol:
            values.append(f"previous {mid} breakout level {bos.level:.5g}")
        if not values:
            return None
        lines.append(f"{mid} pullback of {abs(top - anchor) / m_atr:.1f}x ATR to {anchor:.5g} "
                     f"({anchor_t.isoformat()[:16]} UTC) reached value: {'; '.join(values)}")
    else:
        seg = l_df.iloc[-12:]
        j = int(seg["low"].to_numpy().argmin() if sign > 0 else seg["high"].to_numpy().argmax())
        anchor = float(seg["low"].iloc[j] if sign > 0 else seg["high"].iloc[j])
        anchor_t = seg.index[j]
        lines.append(f"{mid} pullback not required (HTF bias + LTF trigger)")
    if h_swing is not None and (anchor - h_swing.price) * sign <= 0:
        return None                                      # the pullback broke the HTF structure: not a dip
    # 3. Lower timeframe: the pullback ends (CHOCH or engulfing candle), after the pullback extreme.
    n = len(l_df)
    within = p["trigger_within_bars"] or max(1, 60 // _TF_MINUTES[ltf])     # default: one hourly scan
    l_atr = ctx.mtf.indicators.get(ltf, {}).get("atr") or 0
    trig_i, trig_txt = None, ""
    if p["trigger"] in ("choch", "either"):
        e = _recent(l_st, "CHOCH", d, n, within)
        if e and l_df.index[e.idx] >= anchor_t:
            trig_i, trig_txt = e.idx, f"{ltf} {d} CHOCH through {e.level:.5g}"
    if trig_i is None and p["trigger"] in ("engulfing", "either"):
        zone_tol = max(p["value_atr"] * m_atr, l_atr)
        for i in range(n - 1, max(n - within, 1) - 1, -1):
            if l_df.index[i - 1] < anchor_t or not _engulfing(l_df, i, sign):
                continue
            ext = min(l_df["low"].iloc[i - 1], l_df["low"].iloc[i]) if sign > 0 else \
                max(l_df["high"].iloc[i - 1], l_df["high"].iloc[i])
            if abs(float(ext) - anchor) <= zone_tol:
                trig_i, trig_txt = i, f"{ltf} {d} engulfing candle at the pullback"
                break
    if trig_i is None:
        return None
    close_px = float(l_df["close"].iloc[trig_i])
    trig_t = l_df.index[trig_i].isoformat()[:16]
    lines.append(f"{trig_txt}, closed at {close_px:.5g} ({trig_t} UTC)")

    # 4. Stop beyond the LTF swing; no chasing an extended move.
    prior = [sw for sw in l_st.swings if sw.idx <= trig_i and sw.kind == side
             and l_df.index[sw.idx] >= anchor_t - pd.Timedelta(minutes=_TF_MINUTES[mid])]
    seg = l_df.iloc[max(0, trig_i - 12):trig_i + 1]
    extreme = prior[-1].price if prior else float(seg["low"].min() if sign > 0 else seg["high"].max())
    stop = extreme - sign * _buffer(ctx, ltf)
    at_market = (ctx.price - close_px) * sign <= 0
    entry = ctx.price if at_market else close_px
    if (entry - stop) * sign <= 0:
        return None
    if (entry - anchor) * sign > p["max_extension_atr"] * m_atr:
        return None
    targets, sources = ([], [])
    if p["targets"] == "htf_levels":
        targets, sources = htf_targets(ctx, frames, direction, entry, stop, htf)
        lines.append(f"Targets at the next {htf}-or-higher levels" if targets
                     else f"No {htf}-or-higher level at {ctx.cfg.min_rr:g}R or more: standard targets used")
    return Setup(
        ctx.inst.symbol, direction, "Timeframe alignment", "market" if at_market else "limit", "actionable",
        entry, (min(entry, close_px), max(entry, close_px)), stop, targets, sources, ltf, ctx.price,
        technical=lines,
        confirmation=f"Confirmed: {htf}, {mid} and {ltf} aligned {d} on closed candles.",
        invalidation=f"{ltf} close {'below' if sign > 0 else 'above'} {extreme:.5g} (the {ltf} swing); "
                     + (f"{htf} close {'below' if sign > 0 else 'above'} {h_swing.price:.5g} breaks the bias."
                        if h_swing is not None else "an HTF structure break cancels the bias."),
        expiry=ctx.now + timedelta(hours=MTF_EXPIRY_H[ltf]),
    )


BUILDERS["mtf_alignment"] = _mtf_alignment



# ------------------------------------------- MTF trend pullback & breakdown
PBD_DEFAULTS = {"setups": "both", "require_d1": True, "counter_trend": True, "zone_atr": 0.15,
                "round_step_pips": 50.0, "trigger_within_bars": 4, "break_within_bars": 12, "max_stop_atr": 2.5,
                "tp1_min_rr": 1.3, "tp2_min_rr": 2.5, "tp1_close": 0.5, "require_fib": False,
                "skip_london_open": True, "asian_hours": "half_size", "news_minutes": 60, "cb_flat": True,
                "friday_cutoff": True, "holiday": "half_size", "loss_streak": "half_size", "loss_streak_n": 2}
CB_WORDS = ("rate decision", "rate statement", "monetary policy", "policy rate", "cash rate", "bank rate",
            "fomc", "funds rate", "main refinancing", "interest rate", "overnight rate", "official bank rate")
_TOKYO = ZoneInfo("Asia/Tokyo")
_LONDON = ZoneInfo("Europe/London")
_NY = ZoneInfo("America/New_York")
_WAT = ZoneInfo("Africa/Lagos")


def _utc_wat(t) -> str:
    """'13:15 UTC (14:15 Lagos)': chart times are UTC, the user reads Lagos time."""
    t = pd.Timestamp(t)
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    return f"{t.strftime('%a %H:%M')} UTC ({t.tz_convert(_WAT).strftime('%H:%M')} Lagos)"


def london_open_window(now: datetime) -> bool:
    """The first 30 minutes of the London open (08:00-08:30 London time; 09:00-09:30 Lagos in winter)."""
    lt = now.astimezone(_LONDON)
    return lt.weekday() < 5 and lt.hour == 8 and lt.minute < 30


def holiday_week(now: datetime) -> bool:
    """Christmas and New Year: thin liquidity from 24 December to 1 January."""
    d = now.astimezone(_WAT)
    return (d.month == 12 and d.day >= 24) or (d.month == 1 and d.day == 1)


def is_cb_decision(title: str) -> bool:
    t = title.lower()
    return any(w in t for w in CB_WORDS)


def friday_flat_time(now: datetime) -> datetime:
    """Friday 20:00 Lagos of the current week: no weekend holds."""
    loc = now.astimezone(_WAT)
    days = (4 - loc.weekday()) % 7
    f = (loc + timedelta(days=days)).replace(hour=20, minute=0, second=0, microsecond=0)
    if f <= loc:
        f += timedelta(days=7)
    return f.astimezone(timezone.utc)


@dataclass
class PbdZone:
    bottom: float
    top: float
    sources: list[str]

    @property
    def mid(self) -> float:
        return (self.top + self.bottom) / 2


def _session_extremes(h1, now: datetime) -> list[tuple[float, str]]:
    """Highs and lows of the last finished Tokyo, London and New York sessions (closed H1 candles)."""
    out = []
    for name, tz, start, end in (("Tokyo", _TOKYO, 9, 18), ("London", _LONDON, 8, 17), ("New York", _NY, 8, 17)):
        loc = now.astimezone(tz)
        for back in range(0, 4):
            day = (loc - timedelta(days=back)).date()
            if day.weekday() >= 5:
                continue
            s = datetime(day.year, day.month, day.day, start, tzinfo=tz)
            e = datetime(day.year, day.month, day.day, end, tzinfo=tz)
            if e > now:
                continue
            seg = h1[(h1.index >= pd.Timestamp(s)) & (h1.index < pd.Timestamp(e))]
            if len(seg) >= 3:
                out += [(float(seg["high"].max()), f"{name} session high"), (float(seg["low"].min()), f"{name} session low")]
            break
    return out


def pbd_zones(ctx: Context, frames, p: dict) -> list[PbdZone]:
    """Key zones (Section 3): broken levels, recent swing highs/lows, session highs/lows, round numbers,
    plus every level the engine already detected. Levels closer than the zone width are merged into one zone,
    which keeps all their reasons (the confluence)."""
    atr = ctx.mtf.indicators.get("H1", {}).get("atr")
    h1 = frames.get("H1")
    if not atr or h1 is None or not len(h1):
        return []
    w = p["zone_atr"] * atr
    raw: list[tuple[float, float, str]] = []           # (bottom, top, source)
    for lv in ctx.levels:
        if lv.top is not None and lv.bottom is not None:
            raw.append((lv.bottom, lv.top, lv.source))
        else:
            raw.append((lv.price - w, lv.price + w, lv.source))
    for tf in ("H1", "H4"):
        st = ctx.mtf.structures.get(tf)
        if st is None:
            continue
        for sw in [x for x in st.swings if x.kind == "high"][-4:] + [x for x in st.swings if x.kind == "low"][-4:]:
            raw.append((sw.price - w, sw.price + w, f"{tf} swing {sw.kind} {sw.price:.5g}"))
        for ev in [e for e in st.events if e.kind in ("BOS", "CHOCH")][-4:]:
            was = "support" if ev.direction == "bearish" else "resistance"
            now_is = "resistance" if ev.direction == "bearish" else "support"
            raw.append((ev.level - w, ev.level + w, f"Broken {tf} {was} {ev.level:.5g} (now {now_is})"))
    for px, src in _session_extremes(h1, ctx.now):
        raw.append((px - w, px + w, f"{src} {px:.5g}"))
    step = p["round_step_pips"] * ctx.inst.pip_size
    if step > 0:
        base = int(ctx.price / step) * step
        for k in range(-3, 4):
            px = round(base + k * step, 10)
            raw.append((px - w, px + w, f"Round number {px:.5g}"))
    raw.sort(key=lambda r: r[0])
    zones: list[PbdZone] = []
    for b, t, src in raw:
        if zones and b <= zones[-1].top:
            z = zones[-1]
            z.top = max(z.top, t)
            if src not in z.sources:
                z.sources.append(src)
        else:
            zones.append(PbdZone(b, t, [src]))
    # A merged chain must stay a zone, not a band: split anything wider than 4x the zone width.
    return [z for z in zones if z.top - z.bottom <= max(8 * w, 0.75 * atr)]


def _fib_618(ctx: Context, sign: int) -> float | None:
    """61.8% retracement of the last H1 impulse leg in the trend direction."""
    st = ctx.mtf.structures.get("H1")
    if st is None:
        return None
    highs = [s for s in st.swings if s.kind == "high"]
    lows = [s for s in st.swings if s.kind == "low"]
    if not highs or not lows:
        return None
    if sign < 0:        # down leg: last swing high, then a lower swing low after it
        hi = highs[-1]
        lo = next((s for s in lows if s.idx > hi.idx), None) or lows[-1]
        return lo.price + 0.618 * (hi.price - lo.price) if hi.price > lo.price else None
    lo = lows[-1]
    hi = next((s for s in highs if s.idx > lo.idx), None) or highs[-1]
    return hi.price - 0.618 * (hi.price - lo.price) if hi.price > lo.price else None


def _pbd_targets(zones: list[PbdZone], sign: int, entry: float, stop: float, skip: PbdZone, p: dict):
    """TP1 at the next level at least tp1_min_rr away, TP2 at the next level at tp2_min_rr or more (a projection
    to tp2_min_rr only when there is none). Targets sit at the near edge of the opposing zone."""
    risk = abs(entry - stop)
    cands = []
    for z in zones:
        if z is skip:
            continue
        front = z.top if sign < 0 else z.bottom
        if (front - entry) * sign > 0:
            cands.append(((front - entry) * sign / risk, front, z))
    cands.sort(key=lambda c: c[0])
    tp1 = next((c for c in cands if c[0] >= p["tp1_min_rr"]), None)
    if tp1 is None:
        return None
    tp2 = next((c for c in cands if c[0] >= max(p["tp2_min_rr"], tp1[0] + 0.5)), None)
    nearer = [c for c in cands if c[0] < tp1[0]]
    t1 = (round(tp1[1], 10), f"{tp1[2].sources[0]} ({tp1[0]:.1f}R): closes {p['tp1_close']:.0%}, stop to break-even")
    if tp2 is not None:
        t2 = (round(tp2[1], 10), f"{tp2[2].sources[0]} ({tp2[0]:.1f}R): closes the rest")
    else:
        r = max(p["tp2_min_rr"], tp1[0] + 0.5)
        t2 = (round(entry + sign * r * risk, 10), f"Projection {r:.1f}R (no level beyond TP1): closes the rest")
    return t1, t2, nearer


def _pbd_bias(ctx: Context, d: str, p: dict) -> str | None:
    """Section 2. Returns 'trend', 'counter' or None. The H4 bias is the direction of the last H4 structure
    break, which needs a candle close beyond the swing (a wick does not count). D1 is the structure trend:
    agreeing = trend trade; opposite = the H4 flipped against it (counter-trend, if allowed); ranging = no daily
    trend, so stand aside unless require_d1 is off."""
    h4, d1 = ctx.mtf.structures.get("H4"), ctx.mtf.structures.get("D1")
    if h4 is None:
        return None
    last = next((e for e in reversed(h4.events) if e.kind in ("BOS", "CHOCH")), None)
    if last is None or last.direction != d:
        return None
    d1_trend = d1.trend if d1 is not None else "ranging"
    if d1_trend == d:
        return "trend"
    if d1_trend == "ranging":
        return None if p["require_d1"] else "trend"
    return "counter" if p["counter_trend"] else None


def _mtf_pullback_breakdown(ctx: Context, direction: str, frames, params: dict | None = None) -> Setup | None:
    """MTF Trend Pullback & Breakdown (price action, no indicators). Bias from D1 + H4 structure; trade a 15m
    rejection candle out of a key zone (pullback) or the retest of a level broken by a 1H close (breakdown).
    Counter-trend only after an H4 structure break, at half size. Stands aside at the London open, around
    high-impact news, late on Friday and before central-bank decisions."""
    p = {**PBD_DEFAULTS, **(params or {})}
    sign = 1 if direction == "BUY" else -1
    d = "bullish" if sign > 0 else "bearish"
    now = ctx.now
    wat = now.astimezone(_WAT)
    notes: list[str] = []
    size = 1.0

    # ---- Section 6 filters that stand aside for the whole scan
    if wat.weekday() >= 5:
        return None
    if p["friday_cutoff"] and wat.weekday() == 4 and wat.hour >= 17:
        return None                                       # no new entries after the London close on Friday
    if p["skip_london_open"] and london_open_window(now):
        return None
    events = getattr(ctx, "calendar", None)
    if events is None:
        events = ctx.event_risk
    for e in events or []:
        try:
            et = pd.Timestamp(e["time"]).to_pydatetime()
        except (KeyError, ValueError, TypeError):
            continue
        before = p["news_minutes"] and et - timedelta(minutes=p["news_minutes"]) <= now < et
        h1_after = pd.Timestamp(et).floor("1h").to_pydatetime() + timedelta(hours=1)
        reacting = p["news_minutes"] and et <= now < h1_after     # trade the reaction only after a 1H close
        if before or reacting:
            return None
    holiday = holiday_week(now)
    if holiday and p["holiday"] == "skip":
        return None
    if holiday and p["holiday"] == "half_size":
        size, notes = 0.5, notes + ["Holiday week (thin liquidity): half size."]
    lab = ctx.session_label
    asian = not any(s in lab for s in ("London", "New York")) and not ctx.inst.trades_24_7
    if asian and p["asian_hours"] == "skip":
        return None

    mode = _pbd_bias(ctx, d, p)
    if mode is None:
        return None
    if mode == "counter":
        size = 0.5
        notes.append("Counter-trend: H4 broke structure against the daily trend, so half size and a 1H close trigger.")
    h1 = frames.get("H1")
    atr = ctx.mtf.indicators.get("H1", {}).get("atr")
    if h1 is None or len(h1) < 30 or not atr:
        return None
    zones = pbd_zones(ctx, frames, p)
    if not zones:
        return None
    h4 = ctx.mtf.structures["H4"]
    d1 = ctx.mtf.structures.get("D1")
    swing_kind = "high" if sign < 0 else "low"
    h4_swing = next((sw for sw in reversed(h4.swings) if sw.kind == swing_kind), None)
    bias_line = (f"Bias {d}: D1 structure {d1.trend if d1 else 'n/a'}, last H4 structure break {d} (on a close)"
                 + (f"; invalidated by an H4 close {'above' if sign < 0 else 'below'} {h4_swing.price:.5g}"
                    if h4_swing else ""))

    cands: list[Setup] = []
    # ---- A) Pullback: a rejection candle out of a key zone (15m; 1H when counter-trend).
    if p["setups"] in ("both", "pullback"):
        tf = "H1" if mode == "counter" else "M15"
        df = frames.get(tf)
        if df is not None and len(df) > p["trigger_within_bars"] + 2:
            hi, lo, cl = (df[c].to_numpy() for c in ("high", "low", "close"))
            n = len(df)
            fib = _fib_618(ctx, sign)
            found = None
            for i in range(n - 1, max(n - 1 - p["trigger_within_bars"], 1), -1):
                t_i = df.index[i].to_pydatetime()
                if p["skip_london_open"] and london_open_window(t_i):
                    continue
                hits = []
                for z in zones:
                    if sign < 0:   # rally into resistance: wick into the zone, close back below it
                        ok = hi[i] >= z.bottom and cl[i] < z.bottom and cl[i - 1] <= z.top
                    else:          # dip into support: wick into the zone, close back above it
                        ok = lo[i] <= z.top and cl[i] > z.top and cl[i - 1] >= z.bottom
                    if ok:
                        hits.append(z)
                if hits:
                    found = (i, max(hits, key=lambda z: (len(z.sources), -abs(z.mid - cl[i]))))
                    break
            if found:
                i, z = found
                fib_ok = fib is not None and z.bottom - 0.1 * atr <= fib <= z.top + 0.1 * atr
                if not (p["require_fib"] and not fib_ok):
                    edge = z.bottom if sign < 0 else z.top
                    ez = (min(cl[i], edge), max(cl[i], edge))
                    mid_px = (ez[0] + ez[1]) / 2
                    wick = hi[i] if sign < 0 else lo[i]
                    far = max(z.top, wick) if sign < 0 else min(z.bottom, wick)
                    stop = far - sign * _buffer(ctx, tf)
                    at_market = (ctx.price - mid_px) * sign <= 0 and (ctx.price - stop) * sign > 0
                    entry = ctx.price if at_market else mid_px
                    lines = [bias_line,
                             f"Zone {z.bottom:.5g}-{z.top:.5g}: {'; '.join(z.sources[:4])}"
                             + (f"; 61.8% retracement {fib:.5g}" if fib_ok else ""),
                             f"{tf} rejection candle {_utc_wat(df.index[i])}: wick to {wick:.5g} into the zone, "
                             f"closed back {'below' if sign < 0 else 'above'} it at {cl[i]:.5g}",
                             f"Entry zone {ez[0]:.5g}-{ez[1]:.5g}; entry and R:R from its middle {mid_px:.5g}"]
                    s = _pbd_finish(ctx, frames, zones, z, direction, "pullback", tf, entry, ez, stop, at_market,
                                    lines + notes, p, size, atr,
                                    confirmation=f"Confirmed: {tf} candle wicked into the zone and closed back outside it.",
                                    invalidation=f"{tf} close {'above' if sign < 0 else 'below'} {far:.5g} "
                                                 f"(beyond the zone and the rejection wick).",
                                    expiry_h=2)
                    if s is not None:
                        cands.append(s)

    # ---- B) Breakdown: a 1H close beyond a level, then enter on the retest from the other side.
    if p["setups"] in ("both", "breakdown") and not (asian and p["asian_hours"] == "half_size"):
        hi, lo, cl = (h1[c].to_numpy() for c in ("high", "low", "close"))
        n = len(h1)
        best = None
        for z in zones:
            for j in range(n - 1, max(n - 1 - p["break_within_bars"], 1), -1):
                broke = (cl[j] < z.bottom and cl[j - 1] >= z.bottom) if sign < 0 else \
                    (cl[j] > z.top and cl[j - 1] <= z.top)
                if not broke:
                    continue
                after = cl[j + 1:]
                reclaimed = (after >= z.top).any() if sign < 0 else (after <= z.bottom).any()
                if not reclaimed and (best is None or (j, len(z.sources)) > (best[0], len(best[1].sources))):
                    best = (j, z)
                break
        if best is not None:
            j, z = best
            inside = z.bottom <= ctx.price <= z.top
            beyond_far = ctx.price > z.top if sign < 0 else ctx.price < z.bottom
            if not beyond_far:
                ez = (z.bottom, z.top)
                mid_px = z.mid
                far = max(z.top, hi[j]) if sign < 0 else min(z.bottom, lo[j])
                stop = far - sign * _buffer(ctx, "H1")
                entry = ctx.price if inside else mid_px
                # Never chase: if price ran to TP1 after the break without a retest, skip.
                since = h1.iloc[j + 1:]
                retested = bool(len(since)) and ((since["high"].max() >= z.bottom) if sign < 0
                                                 else (since["low"].min() <= z.top))
                ext = (since["low"].min() if sign < 0 else since["high"].max()) if len(since) else None
                lines = [bias_line,
                         f"Level {z.bottom:.5g}-{z.top:.5g} ({'; '.join(z.sources[:4])}) broken by the H1 close "
                         f"{_utc_wat(h1.index[j])} at {cl[j]:.5g}, not reclaimed since",
                         "Retest " + ("in progress: price is back at the level" if inside
                                      else "pending: limit order at the middle of the level"),
                         f"Entry zone {ez[0]:.5g}-{ez[1]:.5g}; entry and R:R from its middle {mid_px:.5g}"]
                s = _pbd_finish(ctx, frames, zones, z, direction, "breakdown", "H1", entry, ez, stop, inside,
                                lines + notes, p, size, atr,
                                confirmation="Confirmed: H1 closed beyond the level; the entry is the retest, never "
                                             "the breakout candle.",
                                invalidation=f"H1 close back {'above' if sign < 0 else 'below'} "
                                             f"{(z.top if sign < 0 else z.bottom):.5g} (level reclaimed) or price "
                                             f"beyond {far:.5g}.",
                                expiry_h=6)
                if s is not None and ext is not None and not retested and (ext - s.targets[0]) * sign >= 0:
                    s = None                                    # went straight to target without a retest
                if s is not None:
                    cands.append(s)

    if not cands:
        return None
    if asian and p["asian_hours"] == "half_size":
        for s in cands:
            s.size_mult = min(s.size_mult, 0.5)
            s.technical.append("Thin Asian hours: only fading a clear range edge, at half size.")
    best_s = max(cands, key=lambda s: s.rr[0] if s.rr else 0)
    return best_s


def _pbd_finish(ctx: Context, frames, zones, z: PbdZone, direction: str, kind: str, tf: str, entry: float,
                ez: tuple[float, float], stop: float, at_market: bool, lines: list[str], p: dict, size: float,
                atr: float, confirmation: str, invalidation: str, expiry_h: float) -> Setup | None:
    sign = 1 if direction == "BUY" else -1
    risk = (entry - stop) * sign
    if risk <= 0 or risk > p["max_stop_atr"] * atr:
        return None
    mid_px = (ez[0] + ez[1]) / 2
    tps = _pbd_targets(zones, sign, mid_px, stop, z, p)
    if tps is None:
        return None
    (tp1, src1), (tp2, src2), nearer = tps
    if (tp1 - entry) * sign <= 0:
        return None
    if nearer:
        lines.append(f"Nearer level before TP1 ({nearer[0][2].sources[0]}): expect a reaction there.")
    lines.append(f"Size: {'half' if size < 1 else 'full'} (risk 1-2% of the account; "
                 f"{'half size' if p['loss_streak'] == 'half_size' else 'stop for the day'} after "
                 f"{p['loss_streak_n']} losses in a row today)" if p["loss_streak"] != "off" else
                 f"Size: {'half' if size < 1 else 'full'} (risk 1-2% of the account)")
    label = "MTF trend pullback" if kind == "pullback" else "MTF breakdown retest"
    s = Setup(
        ctx.inst.symbol, direction, label, "market" if at_market else "limit", "actionable",
        entry, ez, stop, [tp1, tp2, tp2], [src1, src2, "Same as TP2"], tf, ctx.price,
        technical=lines, confirmation=confirmation, invalidation=invalidation,
        expiry=ctx.now + timedelta(hours=expiry_h),
    )
    s.min_rr = p["tp1_min_rr"]
    s.tp_weights = [p["tp1_close"], 0.0, round(1 - p["tp1_close"], 4)]
    s.size_mult = size
    if p["loss_streak"] != "off":
        s.loss_streak = {"after": p["loss_streak_n"], "action": p["loss_streak"]}
    s.rr = [risk_mod.rr(mid_px, stop, t) for t in s.targets]
    # Be flat by Friday 20:00 Lagos and before a central-bank decision for either currency.
    flat, why = None, None
    if p["friday_cutoff"]:
        flat, why = friday_flat_time(ctx.now), "Friday 20:00 Lagos: no weekend holds."
    for e in (getattr(ctx, "calendar", None) or []):
        if not (p["cb_flat"] and is_cb_decision(e.get("title", ""))):
            continue
        try:
            et = pd.Timestamp(e["time"]).to_pydatetime() - timedelta(hours=1)
        except (KeyError, ValueError, TypeError):
            continue
        if et > ctx.now and (flat is None or et < flat):
            flat, why = et, f"Flat before the {e.get('currency', '')} {e['title']} ({_utc_wat(e['time'])})."
    if flat is not None:
        if flat - ctx.now < timedelta(hours=1):
            return None                                   # not enough time before we must be flat
        s.close_by, s.close_reason = flat, why
        if s.expiry > flat:
            s.expiry = flat
    return s


BUILDERS["mtf_pullback_breakdown"] = _mtf_pullback_breakdown
from .mmxm import build as _mmxm_continuation  # noqa: E402  (its own module; it imports Setup lazily)

BUILDERS["mmxm_continuation"] = _mmxm_continuation
# Built-ins that choose their own direction instead of following the overall bias.
SELF_DIRECTED = {"h4_trend_choch", "h4_choch_quick_tp", "trend_momentum", "session_sweep_wm", "news_shock_retest",
                 "mtf_alignment", "mtf_pullback_breakdown", "mmxm_continuation", "macd_trend"}


def _candidates(ctx: Context, frames, strategies) -> list[Setup]:
    from . import strategies as strat_mod
    active = strategies or strat_mod.StrategySet()
    out = []
    for key in active.builtins:
        if key in SELF_DIRECTED:
            dirs = ["BUY", "SELL"]
        elif ctx.mtf.bias != "neutral":
            dirs = ["BUY" if ctx.mtf.bias == "bullish" else "SELL"]
        else:
            dirs = []
        for direction in dirs:
            s = BUILDERS[key](ctx, direction, frames, active.builtin_params.get(key))
            if s is not None:
                s.strategy = key
                s.follow_exits = key in active.follow_exits
                widest, s.max_target_r = strat_mod.day_limits(key, active.builtin_params.get(key))
                limit_stop(ctx, s, widest)
                out.append(s)
    for cs in active.custom:
        for direction in strat_mod.directions(cs, ctx.mtf.bias):
            s = strat_mod.build(cs, ctx, direction, frames, active.best_for(ctx.inst))
            if s is not None:
                s.strategy = strat_mod.CUSTOM_PREFIX + cs.name
                s.follow_exits = cs.follow_exits
                if cs.targets.type == "levels":         # a fixed target you chose yourself stays
                    s.max_target_r = strat_mod.custom_day_limits(cs)[1]
                out.append(s)
    return out


def limit_stop(ctx: Context, s: Setup, max_atr: float) -> None:
    """Day trading: bring a stop that is wider than its strategy's limit (max_atr, 0 = none) in to that limit."""
    # Swing presets (H4 entries) are measured in their own timeframe's ATR, everything else in H1 ATR. A zone's
    # timeframe is not the entry's: trend pullback enters on M15 or higher candles whatever the zone.
    tf = s.entry_timeframe if s.zone_tf is None and TF_MINUTES.get(s.entry_timeframe, 0) > 60 else "H1"
    atr = ctx.mtf.indicators.get(tf, {}).get("atr")
    if not max_atr or not atr:
        return
    sign, widest = (1 if s.direction == "BUY" else -1), max_atr * atr
    if (s.entry - s.stop) * sign <= widest * (1 + 1e-9):
        return
    if s.be_r:
        s.be_r = round(s.be_r * abs(s.entry - s.stop) / widest, 4)      # break-even stays at the same price
    old, s.stop = s.stop, round(s.entry - sign * widest, 10)
    s.technical.append(f"Day-trading stop: moved in from {old:.5g} to {s.stop:.5g} ({max_atr:g}x {tf} ATR, this "
                       f"strategy's widest stop).")
    s.invalidation = f"Price beyond the stop at {s.stop:.5g}."


def _limit_targets(ctx: Context, s: Setup) -> None:
    """Day trading: bring take-profits further than the strategy's limit in to it, never under the minimum R:R."""
    risk = abs(s.entry - s.stop)
    if not s.max_target_r or not risk:
        return
    sign = 1 if s.direction == "BUY" else -1
    floor = s.min_rr if s.min_rr is not None else ctx.cfg.min_rr
    main = max(s.max_target_r, floor)
    # One target: the limit itself. Three: the limit is TP2's, with TP1 at most 1R nearer and TP3 1R further.
    caps = [main] * 3 if len(set(s.targets)) == 1 else [max(main - 1, floor), main, main + 1]
    targets, sources = list(s.targets), list(s.target_sources)
    for i, cap in enumerate(caps[:len(targets)]):
        if (targets[i] - s.entry) * sign > cap * risk * (1 + 1e-9):
            targets[i] = round(s.entry + sign * cap * risk, 10)
            sources[i] = f"Day-trading limit, {cap:g}R (the next level is further away)"
            if i == 0 and s.tp_offset and cap == floor:
                # A take-profit pip offset deliberately trims the target; it must not then fail the minimum R:R.
                s.min_rr = round(max(0.0, floor - s.tp_offset / risk), 2)
    if s.be_r and targets[-1] != s.targets[-1]:                 # break-even keeps its share of the way to the last target
        s.be_r = round(s.be_r * (targets[-1] - s.entry) / (s.targets[-1] - s.entry), 4)
    s.targets, s.target_sources = targets, sources


def generate(ctx: Context, frames, strategies=None) -> list[Setup]:
    """strategies: engine.strategies.StrategySet; None = all built-in strategies only."""
    out: list[Setup] = []
    for s in _candidates(ctx, frames, strategies):
        direction = s.direction
        sign = 1 if direction == "BUY" else -1
        s.simulated, s.session, s.htf_bias = ctx.simulated, ctx.session_label, ctx.mtf.bias
        risk = abs(s.entry - s.stop)
        if risk <= 0 or (s.entry - s.stop) * sign <= 0:
            continue
        level_targets, level_sources, blocked = _targets(ctx, direction, s.entry, s.stop)
        if not s.targets:            # strategies with fixed R targets set their own
            s.targets, s.target_sources = level_targets, level_sources
        _limit_targets(ctx, s)
        if s.tp_offset:
            s.targets = [round(t - sign * s.tp_offset, 10) for t in s.targets]
        rules = ctx.rules
        block_too_close = False
        if rules is not None and rules.block_tp:
            from .trade_rules import block_cap
            cap = block_cap(ctx.mtf.structures, direction, s.entry, s.stop, s.targets[0], rules)
            if cap is not None:
                tp, src = cap
                if (tp - s.entry) * sign <= 0:
                    block_too_close = True
                elif len(set(s.targets)) == 1:      # a single take-profit: the whole position
                    s.targets = [tp, tp, tp]
                    s.target_sources = [src, "Same as TP1 (single target)", "Same as TP1 (single target)"]
                else:
                    s.targets = [tp] + list(s.targets[1:])
                    s.target_sources = [src] + list(s.target_sources[1:])
                if not block_too_close:
                    s.tp_capped = src
                    s.min_rr = rules.block_min_rr
                    s.technical.append(f"TP1 moved {src[0].lower() + src[1:]}: price often reverses there, so a "
                                       f"lower R:R is accepted (at least 1:{rules.block_min_rr:g}).")
        s.rr = [risk_mod.rr(s.entry, s.stop, t) for t in s.targets]
        s.spread = ctx.spread
        s.warnings += ctx.mtf.conflicts

        # --- hard gates (a failed gate rejects; it is never scored around) ---
        min_rr = s.min_rr if s.min_rr is not None else ctx.cfg.min_rr
        if s.rr[0] < min_rr:
            s.rejected_reason = f"TP1 R:R {s.rr[0]} below minimum {min_rr}"
        if block_too_close:
            s.rejected_reason = "An H4/daily/weekly block sits right at the entry: no room for a take-profit before it."
        if rules is not None:
            cb = rules.close_by(ctx.inst, ctx.now)
            if cb is not None and (s.close_by is None or cb < s.close_by):
                s.close_by, s.close_reason = cb, None
                if s.expiry is None or s.expiry > cb:
                    s.expiry = cb
                if rules.too_late_to_open(ctx.inst, ctx.now):
                    s.rejected_reason = ("Too close to the end of the trading day (17:00 New York): currency "
                                         "trades are closed before it.")
        moved = (ctx.price - s.entry) * sign
        if s.order_type != "market" and moved > 0.5 * risk:
            s.rejected_reason = "Price already moved more than 0.5R beyond entry: do not chase."
        if ctx.spread is None:
            s.spread_note = "Spread unknown (provider has no bid/ask). Check broker spread before entry."
            s.warnings.append(s.spread_note)
        else:
            ratio = ctx.spread / risk
            s.spread_note = f"Spread {ctx.spread / ctx.inst.pip_size:.1f} pips = {ratio:.0%} of stop distance."
            if ratio > ctx.cfg.max_spread_to_stop_ratio:
                s.rejected_reason = f"Spread too large relative to stop ({ratio:.0%})."
            if ctx.spread / ctx.inst.pip_size > ctx.inst.max_spread_pips:
                s.rejected_reason = f"Spread {ctx.spread / ctx.inst.pip_size:.1f} pips exceeds instrument limit."
        if ctx.event_risk:
            s.warnings.append("High-impact news inside the next 2 hours: wait until after the release.")
            if s.status == "actionable":
                s.status = "pending_confirmation"
        if rules is not None and rules.confirmed_only and s.status != "actionable" and s.rejected_reason is None:
            s.rejected_reason = ("Still waiting for its entry confirmation or for high-impact news to pass: your trade "
                                 "rules publish confirmed setups only.")
        if ctx.session_score < 0.5 and not ctx.inst.trades_24_7:
            s.warnings.append("Current session is not this instrument's most liquid window.")

        s.rsi_h1 = ctx.mtf.indicators.get("H1", {}).get("rsi")
        rsi_rules = rules or TradeRules()
        s.rsi_state = rsi_rules.rsi_state(s.rsi_h1)
        if stretched_against(direction, s.rsi_state):
            s.warnings.append(f"H1 RSI {s.rsi_h1:.0f} is {s.rsi_state}: a {direction} here is late in the move"
                              + (f" (-{rsi_rules.stretched_penalty:g} points)." if rsi_rules.stretched_penalty else "."))

        s.score_breakdown = score(ctx, s, blocked)
        if blocked:
            s.warnings.append("A major opposing level sits before TP1; expect a reaction there.")
        s.score = round(sum(s.score_breakdown.values()), 1)
        s.classification = classify(s.score)
        out.append(s)
    # One idea per instrument: keep the best-scoring non-rejected setup first.
    out.sort(key=lambda x: (x.rejected_reason is not None, -x.score))
    return out
