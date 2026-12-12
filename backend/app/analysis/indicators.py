"""Deterministic technical indicators (pure pandas, no look-ahead)."""
from __future__ import annotations

import numpy as np
import pandas as pd


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = gain / loss.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.fillna(100.0).where(loss.notna())


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig})


def true_range(df: pd.DataFrame) -> pd.Series:
    prev = df["close"].shift(1)
    return pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return true_range(df).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    tr = true_range(df).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    plus_di = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / n, adjust=False, min_periods=n).mean() / tr
    minus_di = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / n, adjust=False, min_periods=n).mean() / tr
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def relative_volume(df: pd.DataFrame, n: int = 20) -> float | None:
    vol = df["volume"]
    if vol.tail(n).sum() <= 0 or len(vol) < n + 1:
        return None
    base = vol.iloc[-n - 1:-1].mean()
    return float(vol.iloc[-1] / base) if base > 0 else None


def summary(df: pd.DataFrame) -> dict:
    """Indicator snapshot of the last completed candle."""
    c = df["close"]
    out: dict = {"close": float(c.iloc[-1])}
    for n in (20, 50, 100, 200):
        v = ema(c, n).iloc[-1] if len(c) >= n else np.nan
        out[f"ema{n}"] = None if pd.isna(v) else float(v)
    r = rsi(c).iloc[-1]
    out["rsi"] = None if pd.isna(r) else float(r)
    m = macd(c).iloc[-1]
    out["macd"] = None if pd.isna(m["macd"]) else float(m["macd"])
    out["macd_signal"] = None if pd.isna(m["signal"]) else float(m["signal"])
    out["macd_hist"] = None if pd.isna(m["hist"]) else float(m["hist"])
    a = atr(df).iloc[-1]
    out["atr"] = None if pd.isna(a) else float(a)
    x = adx(df).iloc[-1]
    out["adx"] = None if pd.isna(x) else float(x)
    out["rel_volume"] = relative_volume(df)
    # Volatility regime: current ATR vs its 100-bar median.
    at = atr(df)
    med = at.tail(100).median()
    out["atr_ratio"] = None if pd.isna(med) or med == 0 or pd.isna(a) else float(a / med)
    return out
