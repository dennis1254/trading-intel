"""Price-action market structure: swings, trend, BOS/CHOCH, sweeps, FVGs, order blocks.

All detections use only candles that are already closed. A swing point at bar i is
confirmed only once `k` further bars have closed, so nothing here looks ahead.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from .indicators import atr


@dataclass
class Swing:
    idx: int
    time: str
    price: float
    kind: str           # "high" | "low"
    label: str = ""     # HH, LH, HL, LL


@dataclass
class Event:
    kind: str           # BOS | CHOCH | SWEEP
    direction: str      # bullish | bearish
    idx: int
    time: str
    level: float
    detail: str = ""


@dataclass
class Zone:
    kind: str           # demand | supply | bullish_fvg | bearish_fvg | bullish_ob | bearish_ob
    top: float
    bottom: float
    idx: int
    time: str
    mitigated: bool = False
    ready_idx: int | None = None    # candle whose close completed the zone; it cannot be traded before that

    @property
    def mid(self) -> float:
        return (self.top + self.bottom) / 2


@dataclass
class Structure:
    trend: str                      # bullish | bearish | ranging
    strength: float                 # 0..1
    swings: list[Swing] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    fvgs: list[Zone] = field(default_factory=list)
    order_blocks: list[Zone] = field(default_factory=list)
    equal_highs: list[float] = field(default_factory=list)
    equal_lows: list[float] = field(default_factory=list)

    def last_event(self, kind: str | None = None, within: int | None = None, n_bars: int | None = None) -> Event | None:
        evs = [e for e in self.events if kind is None or e.kind == kind]
        if within is not None and n_bars is not None:
            evs = [e for e in evs if e.idx >= n_bars - within]
        return evs[-1] if evs else None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["swings"] = d["swings"][-12:]
        d["events"] = d["events"][-10:]
        return d


def find_swings(df: pd.DataFrame, k: int = 3) -> list[Swing]:
    h, l = df["high"].to_numpy(), df["low"].to_numpy()
    n = len(df)
    out: list[Swing] = []
    for i in range(k, n - k):
        if h[i] == h[i - k:i + k + 1].max() and (h[i] > h[i - k:i]).all():
            out.append(Swing(i, df.index[i].isoformat(), float(h[i]), "high"))
        if l[i] == l[i - k:i + k + 1].min() and (l[i] < l[i - k:i]).all():
            out.append(Swing(i, df.index[i].isoformat(), float(l[i]), "low"))
    out.sort(key=lambda s: s.idx)
    last_h = last_l = None
    for s in out:
        if s.kind == "high":
            s.label = "" if last_h is None else ("HH" if s.price > last_h else "LH")
            last_h = s.price
        else:
            s.label = "" if last_l is None else ("HL" if s.price > last_l else "LL")
            last_l = s.price
    return out


def _events(df: pd.DataFrame, swings: list[Swing], k: int) -> list[Event]:
    """Walk forward bar by bar; a level is breakable only after its swing is confirmed."""
    close, high, low = df["close"].to_numpy(), df["high"].to_numpy(), df["low"].to_numpy()
    events: list[Event] = []
    trend = "ranging"
    active_high: Swing | None = None
    active_low: Swing | None = None
    pending = sorted(swings, key=lambda s: s.idx + k)
    p = 0
    for i in range(len(df)):
        while p < len(pending) and pending[p].idx + k <= i:
            s = pending[p]
            if s.kind == "high":
                active_high = s
            else:
                active_low = s
            p += 1
        t = df.index[i].isoformat()
        if active_high is not None:
            if close[i] > active_high.price:
                kind = "BOS" if trend == "bullish" else "CHOCH"
                events.append(Event(kind, "bullish", i, t, active_high.price))
                trend, active_high = "bullish", None
            elif high[i] > active_high.price and close[i] < active_high.price:
                events.append(Event("SWEEP", "bearish", i, t, active_high.price, "buy-side liquidity swept"))
        if active_low is not None:
            if close[i] < active_low.price:
                kind = "BOS" if trend == "bearish" else "CHOCH"
                events.append(Event(kind, "bearish", i, t, active_low.price))
                trend, active_low = "bearish", None
            elif low[i] < active_low.price and close[i] > active_low.price:
                events.append(Event("SWEEP", "bullish", i, t, active_low.price, "sell-side liquidity swept"))
    return events


def _fvgs(df: pd.DataFrame, lookback: int = 120) -> list[Zone]:
    h, l = df["high"].to_numpy(), df["low"].to_numpy()
    n = len(df)
    out: list[Zone] = []
    for i in range(max(2, n - lookback), n):
        if l[i] > h[i - 2]:
            z = Zone("bullish_fvg", float(l[i]), float(h[i - 2]), i - 1, df.index[i - 1].isoformat(), ready_idx=i)
            z.mitigated = bool((l[i + 1:] <= z.bottom).any()) if i + 1 < n else False
            out.append(z)
        elif h[i] < l[i - 2]:
            z = Zone("bearish_fvg", float(l[i - 2]), float(h[i]), i - 1, df.index[i - 1].isoformat(), ready_idx=i)
            z.mitigated = bool((h[i + 1:] >= z.top).any()) if i + 1 < n else False
            out.append(z)
    return out


def _order_blocks(df: pd.DataFrame, events: list[Event]) -> list[Zone]:
    """Last opposite-colour candle before the impulse that produced each BOS/CHOCH."""
    o, c, h, l = (df[x].to_numpy() for x in ("open", "close", "high", "low"))  # noqa: E741
    out: list[Zone] = []
    for ev in events:
        if ev.kind not in ("BOS", "CHOCH"):
            continue
        rng = range(ev.idx - 1, max(ev.idx - 15, 0), -1)
        for j in rng:
            if ev.direction == "bullish" and c[j] < o[j]:
                z = Zone("bullish_ob", float(h[j]), float(l[j]), j, df.index[j].isoformat(), ready_idx=ev.idx)
                z.mitigated = bool((l[ev.idx + 1:] <= z.bottom).any())
                out.append(z)
                break
            if ev.direction == "bearish" and c[j] > o[j]:
                z = Zone("bearish_ob", float(h[j]), float(l[j]), j, df.index[j].isoformat(), ready_idx=ev.idx)
                z.mitigated = bool((h[ev.idx + 1:] >= z.top).any())
                out.append(z)
                break
    return out


def _equal_levels(swings: list[Swing], kind: str, tol: float) -> list[float]:
    prices = [s.price for s in swings[-20:] if s.kind == kind]
    out = []
    for i in range(len(prices)):
        for j in range(i + 1, len(prices)):
            if abs(prices[i] - prices[j]) <= tol:
                out.append(round((prices[i] + prices[j]) / 2, 10))
    return sorted(set(out))


def analyse(df: pd.DataFrame, k: int = 3) -> Structure:
    if len(df) < 30:
        return Structure("ranging", 0.0)
    swings = find_swings(df, k)
    events = _events(df, swings, k)
    a = atr(df).iloc[-1]
    tol = 0.1 * (a if not np.isnan(a) else (df["high"] - df["low"]).mean())

    highs = [s for s in swings if s.kind == "high"][-3:]
    lows = [s for s in swings if s.kind == "low"][-3:]
    votes = 0
    for s in highs[1:] + lows[1:]:
        votes += 1 if s.label in ("HH", "HL") else -1 if s.label in ("LH", "LL") else 0
    last_bos = next((e for e in reversed(events) if e.kind in ("BOS", "CHOCH")), None)
    if last_bos:
        votes += 2 if last_bos.direction == "bullish" else -2
    max_votes = max(len(highs[1:]) + len(lows[1:]) + 2, 1)
    strength = abs(votes) / max_votes
    trend = "bullish" if votes >= 2 else "bearish" if votes <= -2 else "ranging"

    return Structure(
        trend=trend, strength=round(strength, 2), swings=swings, events=events,
        fvgs=_fvgs(df), order_blocks=_order_blocks(df, events),
        equal_highs=_equal_levels(swings, "high", tol), equal_lows=_equal_levels(swings, "low", tol),
    )
