"""Provider-neutral market data types."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pandas as pd

TIMEFRAMES = ["M5", "M15", "M30", "H1", "H4", "D1", "W1", "MN1"]
TF_MINUTES = {"M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440, "W1": 10080, "MN1": 43200}
OHLCV = ["open", "high", "low", "close", "volume"]


class DataUnavailable(Exception):
    """Raised when a provider cannot supply trustworthy data. Never swallowed into fake data."""


@dataclass
class Quote:
    symbol: str
    bid: float
    ask: float
    time: datetime
    provider: str
    tradeable: bool = True

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2

    @property
    def spread(self) -> float:
        return self.ask - self.bid


@dataclass
class CandleSet:
    """Completed candles only (the forming candle is dropped), UTC DatetimeIndex."""
    symbol: str
    timeframe: str
    df: pd.DataFrame
    provider: str
    simulated: bool = False

    @property
    def last_close_time(self) -> datetime:
        """Close time of the last completed candle."""
        if self.df.empty:
            raise DataUnavailable(f"{self.symbol} {self.timeframe}: no candles")
        open_t = self.df.index[-1].to_pydatetime()
        return open_t + timedelta(minutes=TF_MINUTES[self.timeframe])


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def normalise(df: pd.DataFrame) -> pd.DataFrame:
    df = df[OHLCV].astype(float)
    df.index = pd.to_datetime(df.index, utc=True)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    if (df["high"] < df["low"]).any():
        raise DataUnavailable("provider returned high < low")
    return df


def resample(df: pd.DataFrame, timeframe: str, source_tf: str) -> pd.DataFrame:
    """Resample completed intraday candles (e.g. H1 -> H4, M15 -> M30).

    The final bucket is dropped unless it is fully covered by source candles, so a
    partially formed higher-timeframe candle is never treated as closed.
    """
    rule = {"M30": "30min", "H1": "1h", "H4": "4h"}[timeframe]
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    out = df.resample(rule, origin="epoch").agg(agg).dropna(subset=["open"])
    if len(out):
        last_src_close = df.index[-1] + pd.Timedelta(minutes=TF_MINUTES[source_tf])
        bucket_close = out.index[-1] + pd.Timedelta(minutes=TF_MINUTES[timeframe])
        if last_src_close < bucket_close:
            out = out.iloc[:-1]
    return out
