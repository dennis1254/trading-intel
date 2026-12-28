"""Top-down multi-timeframe analysis."""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from . import indicators
from .structure import Structure, analyse

HTF = ["MN1", "W1", "D1", "H4"]
LTF = ["H1", "M30", "M15", "M5"]
BIAS_WEIGHTS = {"MN1": 0.5, "W1": 1.0, "D1": 2.0, "H4": 1.5}


@dataclass
class TFView:
    timeframe: str
    trend: str
    strength: float
    ema_stack: str          # bullish | bearish | mixed
    rsi: float | None
    macd_hist: float | None
    atr: float | None
    atr_ratio: float | None
    adx: float | None
    last_event: dict | None

    def to_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class MTFResult:
    views: dict[str, TFView] = field(default_factory=dict)
    structures: dict[str, Structure] = field(default_factory=dict)
    indicators: dict[str, dict] = field(default_factory=dict)
    bias: str = "neutral"
    bias_score: float = 0.0           # -1..1
    conflicts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"bias": self.bias, "bias_score": self.bias_score, "conflicts": self.conflicts,
                "timeframes": {k: v.to_dict() for k, v in self.views.items()}}


def _ema_stack(ind: dict) -> str:
    e = [ind.get(f"ema{n}") for n in (20, 50, 100, 200)]
    if None in e[:3]:
        return "mixed"
    c = ind["close"]
    if c > e[0] > e[1] > e[2] and (e[3] is None or e[2] > e[3]):
        return "bullish"
    if c < e[0] < e[1] < e[2] and (e[3] is None or e[2] < e[3]):
        return "bearish"
    return "mixed"


def analyse_frames(frames: dict[str, pd.DataFrame], memo: dict | None = None) -> MTFResult:
    """memo: kept by a backtest between hours, so W1 and D1 are analysed again only when a new candle closed. It must
    be used with one instrument whose W1 and D1 frames are windows onto the same history."""
    res = MTFResult()
    for tf, df in frames.items():
        if df is None or len(df) < 30:
            continue
        k = 2 if tf in ("MN1", "W1") else 3
        key = (len(df), df.index[0], df.index[-1]) if memo is not None and tf in ("W1", "D1") else None
        if key and memo.get(tf, (None,))[0] == key:
            st, ind = memo[tf][1:]
        else:
            st, ind = analyse(df, k=k), indicators.summary(df)
            if key:
                memo[tf] = (key, st, ind)
        ev = next((e for e in reversed(st.events) if e.kind in ("BOS", "CHOCH")), None)
        res.structures[tf] = st
        res.indicators[tf] = ind
        res.views[tf] = TFView(tf, st.trend, st.strength, _ema_stack(ind), ind["rsi"], ind["macd_hist"],
                               ind["atr"], ind["atr_ratio"], ind["adx"],
                               None if ev is None else {"kind": ev.kind, "direction": ev.direction,
                                                        "level": ev.level, "time": ev.time})

    total = wsum = 0.0
    for tf, w in BIAS_WEIGHTS.items():
        v = res.views.get(tf)
        if not v:
            continue
        # Structure first, EMAs second (price action > indicators).
        s = {"bullish": 1, "bearish": -1}.get(v.trend, 0) * 0.7 + {"bullish": 1, "bearish": -1}.get(v.ema_stack, 0) * 0.3
        total += s * w
        wsum += w
    res.bias_score = round(total / wsum, 2) if wsum else 0.0
    res.bias = "bullish" if res.bias_score >= 0.35 else "bearish" if res.bias_score <= -0.35 else "neutral"

    d1, h4, h1 = (res.views.get(t) for t in ("D1", "H4", "H1"))
    if d1 and h4 and {d1.trend, h4.trend} == {"bullish", "bearish"}:
        res.conflicts.append(f"D1 structure is {d1.trend} while H4 is {h4.trend}.")
    if h4 and h1 and {h4.trend, h1.trend} == {"bullish", "bearish"}:
        res.conflicts.append(f"H1 is counter to H4 ({h1.trend} vs {h4.trend}): pullback or early reversal.")
    w1 = res.views.get("W1")
    if w1 and d1 and {w1.trend, d1.trend} == {"bullish", "bearish"}:
        res.conflicts.append(f"Weekly {w1.trend} vs daily {d1.trend}.")
    return res
