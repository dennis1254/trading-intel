"""Historical candle store: downloads once from the provider chain, then serves from the DB."""
from __future__ import annotations

import asyncio

import logging
from datetime import datetime, timedelta

import pandas as pd
from sqlalchemy import delete, select

from ..db.models import Candle
from ..instruments import Instrument
from .base import TF_MINUTES, DataUnavailable
from .service import MarketData

log = logging.getLogger(__name__)


def _from_db(db, symbol: str, tf: str, start: datetime, end: datetime) -> pd.DataFrame:
    rows = db.execute(select(Candle.ts, Candle.open, Candle.high, Candle.low, Candle.close, Candle.volume,
                             Candle.provider)
                      .where(Candle.symbol == symbol, Candle.timeframe == tf, Candle.ts >= start, Candle.ts < end)
                      .order_by(Candle.ts)).all()
    if not rows:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume", "provider"])
    df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume", "provider"]).set_index("ts")
    df.index = pd.to_datetime(df.index, utc=True)
    return df


def _covers(df: pd.DataFrame, tf: str, start: datetime, end: datetime) -> bool:
    if df.empty:
        return False
    slack = timedelta(days=4) + timedelta(minutes=TF_MINUTES[tf] * 2)  # weekends / holidays
    return df.index[0].to_pydatetime() <= start + slack and df.index[-1].to_pydatetime() >= end - slack


def _read(session_factory, symbol: str, tf: str, start: datetime, end: datetime) -> pd.DataFrame:
    with session_factory() as db:
        return _from_db(db, symbol, tf, start, end)


def _store(session_factory, symbol: str, tf: str, df: pd.DataFrame, provider: str) -> None:
    with session_factory() as db:
        db.execute(delete(Candle).where(Candle.symbol == symbol, Candle.timeframe == tf,
                                        Candle.ts >= df.index[0].to_pydatetime(),
                                        Candle.ts <= df.index[-1].to_pydatetime()))
        db.bulk_insert_mappings(Candle, [
            {"symbol": symbol, "timeframe": tf, "ts": ts.to_pydatetime(), "open": r.open, "high": r.high,
             "low": r.low, "close": r.close, "volume": r.volume, "provider": provider}
            for ts, r in df.iterrows()])
        db.commit()


async def load(md: MarketData, session_factory, inst: Instrument, tf: str, start: datetime,
               end: datetime) -> tuple[pd.DataFrame, str, bool]:
    """Return (candles, provider, simulated) for [start, end).

    Database work runs in a thread so that a large history load never blocks the API."""
    df = await asyncio.to_thread(_read, session_factory, inst.symbol, tf, start, end)
    if _covers(df, tf, start, end):
        provider = str(df["provider"].iloc[-1])
        return df.drop(columns=["provider"]).astype(float), provider, provider == "simulated"
    cs = await md.history(inst, tf, start, end)
    if cs.df.empty:
        raise DataUnavailable(f"{inst.symbol} {tf}: provider returned no history")
    if not cs.simulated:  # never persist simulated candles
        await asyncio.to_thread(_store, session_factory, inst.symbol, tf, cs.df, cs.provider)
    log.info("downloaded %d %s %s candles from %s", len(cs.df), inst.symbol, tf, cs.provider)
    return cs.df, cs.provider, cs.simulated
