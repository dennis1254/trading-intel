"""Market reaction feeds for News Shock Retest v5: DXY, US10Y and VIX from the MT5 broker.

The v5 script reads TVC:DXY, TVC:US10Y and TVC:VIX on TradingView. Here they come from the MT5 bridge, so
they exist only if your broker offers them (Exness has DXY; check yours for US10Y and VIX). The bridge
finds the broker's own name with the usual suffix rules ("DXYm"), and MT5_SYMBOL_MAP on the bridge can
point a feed at any symbol, e.g. {"VIX": "VIX.f"}. A feed the broker lacks counts as no reaction (zero),
exactly as the script does when a symbol is invalid.
"""
from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime

import pandas as pd

from ..instruments import Category, Instrument
from .base import DataUnavailable

log = logging.getLogger(__name__)

FEEDS = ("DXY", "US10Y", "VIX")


def _inst(name: str) -> Instrument:
    return Instrument(name, Category.INDEX, "USD", "USD", 0.01, 1.0, 1e9, {"mt5": name})


def _mt5(md):
    return getattr(md, "providers", {}).get("mt5")


async def live(md, tf: str = "H1", count: int = 600) -> dict[str, pd.Series]:
    """Latest closed candles' closes per feed. Missing feeds are left out."""
    p = _mt5(md)
    if p is None:
        return {}

    async def one(name):
        try:
            return name, (await p.candles(_inst(name), tf, count)).df["close"]
        except DataUnavailable as exc:
            log.info("reaction feed %s unavailable: %s", name, exc)
            return name, None
    got = await asyncio.gather(*(one(n) for n in FEEDS))
    return {n: s for n, s in got if s is not None and len(s)}


async def history(md, session_factory, start: datetime, end: datetime, tf: str = "H1") -> dict[str, pd.Series]:
    """Closes per feed for a backtest window, from the candle store or the MT5 bridge (then stored)."""
    from . import history as hist
    p = _mt5(md)
    out = {}
    for name in FEEDS:
        df = await asyncio.to_thread(hist._read, session_factory, name, tf, start, end)
        if hist._covers(df, tf, start, end):
            out[name] = df["close"].astype(float)
            continue
        if p is None:
            continue
        try:
            cs = await p.history(_inst(name), tf, start, end)
        except DataUnavailable as exc:
            log.info("reaction feed %s history unavailable: %s", name, exc)
            continue
        if not cs.df.empty:
            await asyncio.to_thread(hist._store, session_factory, name, tf, cs.df, cs.provider)
            out[name] = cs.df["close"].astype(float)
    return out


def z_sum(close: pd.Series, index: pd.DatetimeIndex, z_len: int) -> pd.Series:
    """The script's f_z summed over 6 bars / sqrt(6), on the chart's bars (feed carried forward)."""
    src = close[~close.index.duplicated()].sort_index().reindex(index.union(close.index)).ffill().reindex(index)
    ch = src.diff()
    sd = ch.rolling(z_len).std(ddof=0)
    z = (ch / sd).where(sd > 0, 0.0)
    return (z.rolling(6).sum() / math.sqrt(6)).fillna(0.0)


def react(inst: Instrument, cls: str, z: dict[str, float]) -> float:
    """The script's per-class mix of the three feeds (positive = bullish for the instrument)."""
    zd, zy, zv = z.get("DXY", 0.0), z.get("US10Y", 0.0), z.get("VIX", 0.0)
    if cls == "FX":
        return -zd if inst.quote == "USD" else zd if inst.base == "USD" else 0.0
    if cls == "GOLD":
        return -zd * 0.6 - zy * 0.6 + zv * 0.3
    if cls == "OIL":
        return -zv * 0.5 - zd * 0.5
    if cls == "CRYPTO":
        return -zv * 0.6 - zd * 0.4
    return -zv * 0.7 - zy * 0.3


USED = {"FX": ("DXY",), "GOLD": ("DXY", "US10Y", "VIX"), "OIL": ("DXY", "VIX"), "CRYPTO": ("DXY", "VIX"),
        "INDEX": ("US10Y", "VIX")}
