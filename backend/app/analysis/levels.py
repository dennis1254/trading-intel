"""Key level detection. Every level is derived from real candles and carries its reason."""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import datetime

import pandas as pd

from ..engine.sessions import asian_range_window
from ..instruments import Category, Instrument
from .structure import Structure, Zone


@dataclass
class Level:
    price: float
    kind: str            # support | resistance | supply | demand | liquidity | psychological | session
    scope: str           # major | intraday
    source: str          # e.g. "D1 swing cluster (3 touches)", "Previous day high"
    why: str
    confirm: str
    invalidate: str
    top: float | None = None
    bottom: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _cluster(prices: list[float], tol: float) -> list[tuple[float, int]]:
    out: list[list[float]] = []
    for p in sorted(prices):
        if out and abs(p - sum(out[-1]) / len(out[-1])) <= tol:
            out[-1].append(p)
        else:
            out.append([p])
    return [(sum(c) / len(c), len(c)) for c in out]


def _psych_step(inst: Instrument, price: float) -> float:
    if inst.is_fx:
        return inst.pip_size * 100
    if inst.category == Category.METAL:
        return 50.0 if price > 500 else 1.0 if price > 10 else 0.5
    mag = 10 ** math.floor(math.log10(price))
    if inst.category == Category.COMMODITY:     # e.g. oil at 65: 5, gas at 3.5: 0.5, platinum at 1600: 100, copper at 12000: 1000
        return mag / 10 if price / mag < 3 else mag / 2
    return mag / 2 if price / mag < 3 else mag


def _swing_levels(st: Structure, close: float, tol: float, scope: str, tf: str) -> list[Level]:
    out = []
    for price, touches in _cluster([s.price for s in st.swings[-40:]], tol):
        is_res = price > close
        kind = "resistance" if is_res else "support"
        side = "above" if is_res else "below"
        out.append(Level(
            round(price, 10), kind, scope, f"{tf} swing cluster ({touches} touch{'es' if touches > 1 else ''})",
            why=f"Price has turned at this area {touches} time(s) on {tf}; resting orders likely sit {side} it.",
            confirm=("Rejection wicks / bearish close below on approach" if is_res
                     else "Rejection wicks / bullish close above on approach"),
            invalidate=f"Decisive {tf} close {'above' if is_res else 'below'} the level (then it flips role).",
        ))
    return out


def _zone_levels(zones: list[Zone], tf: str) -> list[Level]:
    out = []
    for z in zones:
        if z.mitigated:
            continue
        bull = z.kind.startswith("bullish")
        is_ob = z.kind.endswith("_ob")
        out.append(Level(
            round(z.mid, 10), "demand" if bull else "supply", "major" if tf in ("D1", "H4") else "intraday",
            f"{tf} {'order block' if is_ob else 'fair value gap'} ({z.time[:16]})",
            why=("Origin of an impulsive move that broke structure; unfilled orders may remain." if is_ob
                 else "Imbalance left by a one-sided move; price often rebalances into it."),
            confirm=f"Price taps the zone and prints a {'bullish' if bull else 'bearish'} CHOCH on a lower timeframe.",
            invalidate=f"{tf} close {'below' if bull else 'above'} {z.bottom if bull else z.top:.5g}.",
            top=z.top, bottom=z.bottom,
        ))
    return out[-6:]


def detect(inst: Instrument, frames: dict[str, pd.DataFrame], structures: dict[str, Structure],
           atr_d1: float, now: datetime) -> list[Level]:
    h1 = frames["H1"]
    close = float(h1["close"].iloc[-1])
    levels: list[Level] = []

    if "D1" in structures:
        levels += _swing_levels(structures["D1"], close, 0.25 * atr_d1, "major", "D1")
    if "H4" in structures:
        levels += _swing_levels(structures["H4"], close, 0.15 * atr_d1, "major", "H4")
    if "H1" in structures:
        levels += _swing_levels(structures["H1"], close, 0.08 * atr_d1, "intraday", "H1")
        levels += _zone_levels(structures["H1"].order_blocks + structures["H1"].fvgs, "H1")
    if "H4" in structures:
        levels += _zone_levels(structures["H4"].order_blocks, "H4")

    for tf, label in (("D1", "day"), ("W1", "week")):
        df = frames.get(tf)
        if df is not None and len(df) >= 1:
            prev = df.iloc[-1]
            for px, side in ((float(prev["high"]), "high"), (float(prev["low"]), "low")):
                levels.append(Level(
                    px, "liquidity", "major" if tf == "W1" else "intraday", f"Previous {label} {side}",
                    why=f"Stops of traders positioned on the previous {label} cluster beyond its {side}.",
                    confirm="Sweep and reclaim (reversal) or acceptance beyond with retest (continuation).",
                    invalidate="Not applicable: reference liquidity level.",
                ))

    s, e = asian_range_window(now)
    asian = h1[(h1.index >= pd.Timestamp(s)) & (h1.index < pd.Timestamp(e))]
    if len(asian) >= 3:
        for px, side in ((float(asian["high"].max()), "high"), (float(asian["low"].min()), "low")):
            levels.append(Level(px, "session", "intraday", f"Asian session {side}",
                                why="Asian range extremes are common London/NY liquidity targets.",
                                confirm="London sweep then reversal back inside the range, or breakout + retest.",
                                invalidate="Not applicable: reference session level."))

    if "H1" in structures:
        for px in structures["H1"].equal_highs[-2:]:
            levels.append(Level(px, "liquidity", "intraday", "H1 equal highs",
                                why="Equal highs leave a visible pool of buy stops.",
                                confirm="Wick through and close back below = sweep.",
                                invalidate="Acceptance above with follow-through."))
        for px in structures["H1"].equal_lows[-2:]:
            levels.append(Level(px, "liquidity", "intraday", "H1 equal lows",
                                why="Equal lows leave a visible pool of sell stops.",
                                confirm="Wick through and close back above = sweep.",
                                invalidate="Acceptance below with follow-through."))

    step = _psych_step(inst, close)
    base = math.floor(close / step) * step
    for px in (base, base + step):
        levels.append(Level(round(px, 10), "psychological", "intraday", f"Round number ({step:g} step)",
                            why="Round numbers attract resting orders and option interest.",
                            confirm="Reaction (rejection or acceptance) on first touch.",
                            invalidate="Clean pass-through with no reaction."))

    # Sort by distance from current price, keep the most relevant.
    levels.sort(key=lambda lv: abs(lv.price - close))
    return levels[:30]
