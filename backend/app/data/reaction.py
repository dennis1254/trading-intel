"""Market reaction feeds for News Shock Retest v5: DXY, US10Y and VIX from the MT5 broker.

The v5 script reads TVC:DXY, TVC:US10Y and TVC:VIX on TradingView. Here they come from the MT5 bridge, so
they exist only if your broker offers them (Exness has DXY; check yours for US10Y and VIX). The bridge
finds the broker's own name with the usual suffix rules ("DXYm"), and MT5_SYMBOL_MAP on the bridge can
point a feed at any symbol, e.g. {"VIX": "VIX.f"}. A feed the broker lacks counts as no reaction (zero),
exactly as the script does when a symbol is invalid.

Fallback (REACTION_FALLBACK=yahoo, the default): a feed your broker does not offer is read from Yahoo
Finance's public chart data instead, hourly and with no key: ^VIX for VIX, ^TNX for US10Y (the 10-year yield
x10; the reaction uses z-scores of the changes, so the scale does not matter) and DX-Y.NYB for DXY. Used only
for this filter, never for trading. Yahoo keeps about two years of hourly history, so a backtest that starts
earlier than that has the feed only for the part it covers. REACTION_FALLBACK=off turns it off.
"""
from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone

import httpx
import pandas as pd

from ..instruments import Category, Instrument
from .base import DataUnavailable

log = logging.getLogger(__name__)

FEEDS = ("DXY", "US10Y", "VIX")
YAHOO = {"DXY": "DX-Y.NYB", "US10Y": "^TNX", "VIX": "^VIX"}
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
YAHOO_MAX_AGE = timedelta(days=729)        # Yahoo serves 60-minute bars for the last 730 days only
UA = "Mozilla/5.0 (compatible; TradingIntelligence/0.3; market reaction reader)"


def _inst(name: str) -> Instrument:
    return Instrument(name, Category.INDEX, "USD", "USD", 0.01, 1.0, 1e9, {"mt5": name})


def _mt5(md):
    return getattr(md, "providers", {}).get("mt5")


def _fallback_on(md) -> bool:
    st = getattr(md, "settings", None)
    return st is not None and (getattr(st, "reaction_fallback", "yahoo") or "off").lower() == "yahoo"


def _parse_yahoo(data: dict, now: datetime) -> pd.DataFrame:
    """Yahoo chart JSON -> H1 candles indexed by open time (UTC). The bar still forming is dropped."""
    res = ((data or {}).get("chart") or {}).get("result") or []
    if not res or not res[0].get("timestamp"):
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    r = res[0]
    q = (r.get("indicators", {}).get("quote") or [{}])[0]
    idx = pd.to_datetime(r["timestamp"], unit="s", utc=True)
    df = pd.DataFrame({k: q.get(k) or [None] * len(idx) for k in ("open", "high", "low", "close", "volume")},
                      index=idx, dtype=float)
    df = df.dropna(subset=["close"])
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df["volume"] = df["volume"].fillna(0.0)
    return df[df.index + pd.Timedelta(hours=1) <= pd.Timestamp(now)]


async def yahoo_candles(name: str, start: datetime | None = None, end: datetime | None = None,
                        client: httpx.AsyncClient | None = None) -> pd.DataFrame:
    """Hourly candles for a reaction feed from Yahoo Finance (no key). Latest ~3 months, or start..end."""
    now = datetime.now(timezone.utc)
    params = {"interval": "60m", "includePrePost": "false"}
    if start is None:
        params["range"] = "3mo"
    else:
        lo = max(start, now - YAHOO_MAX_AGE)
        hi = min(end or now, now)
        if lo >= hi:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        params.update(period1=str(int(lo.timestamp())), period2=str(int(hi.timestamp())))
    own = client is None
    client = client or httpx.AsyncClient(timeout=20, headers={"User-Agent": UA})
    try:
        r = await client.get(YAHOO_URL.format(sym=YAHOO[name]), params=params)
        if r.status_code != 200:
            raise DataUnavailable(f"yahoo HTTP {r.status_code} for {YAHOO[name]}")
        return _parse_yahoo(r.json(), now)
    except httpx.HTTPError as exc:
        raise DataUnavailable(f"yahoo: {exc}") from exc
    finally:
        if own:
            await client.aclose()


async def _yahoo_series(name: str, start=None, end=None) -> pd.DataFrame | None:
    try:
        df = await yahoo_candles(name, start, end)
    except DataUnavailable as exc:
        log.info("reaction feed %s unavailable from Yahoo too: %s", name, exc)
        return None
    return df if len(df) else None


async def live(md, tf: str = "H1", count: int = 600) -> dict[str, pd.Series]:
    """Latest closed candles' closes per feed, from MT5 or else Yahoo. Feeds neither has are left out."""
    p = _mt5(md)
    fallback = _fallback_on(md) and tf == "H1"
    if p is None and not fallback:
        return {}

    async def one(name):
        if p is not None:
            try:
                return name, (await p.candles(_inst(name), tf, count)).df["close"]
            except DataUnavailable as exc:
                log.info("reaction feed %s unavailable from MT5: %s", name, exc)
        if fallback:
            df = await _yahoo_series(name)
            return name, None if df is None else df["close"]
        return name, None
    got = await asyncio.gather(*(one(n) for n in FEEDS))
    return {n: s for n, s in got if s is not None and len(s)}


async def history(md, session_factory, start: datetime, end: datetime, tf: str = "H1") -> dict[str, pd.Series]:
    """Closes per feed for a backtest window: the candle store, else the MT5 bridge, else Yahoo (then stored)."""
    from . import history as hist
    p = _mt5(md)
    out = {}
    for name in FEEDS:
        df = await asyncio.to_thread(hist._read, session_factory, name, tf, start, end)
        if hist._covers(df, tf, start, end):
            out[name] = df["close"].astype(float)
            continue
        got, provider = None, None
        if p is not None:
            try:
                cs = await p.history(_inst(name), tf, start, end)
                if not cs.df.empty:
                    got, provider = cs.df, cs.provider
            except DataUnavailable as exc:
                log.info("reaction feed %s history unavailable from MT5: %s", name, exc)
        if got is None and _fallback_on(md) and tf == "H1":
            got, provider = await _yahoo_series(name, start, end), "yahoo"
        if got is None:
            if not df.empty:
                out[name] = df["close"].astype(float)      # what is stored is better than nothing
            continue
        await asyncio.to_thread(hist._store, session_factory, name, tf, got, provider)
        both = pd.concat([df["close"], got["close"]]).astype(float) if not df.empty else got["close"].astype(float)
        out[name] = both[~both.index.duplicated(keep="last")].sort_index()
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
