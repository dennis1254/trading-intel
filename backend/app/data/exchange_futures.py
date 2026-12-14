"""Binance USDT-M and Gate.io USDT perpetual futures: public market data, no API keys.

Both adapters follow the Provider contract (completed candles only, real bid/ask, DataUnavailable on any
doubt) and stay well inside each exchange's published rate limits, because a full scan touches hundreds of
contracts:

* Binance USDT-M: 2,400 request weight per minute per IP. Klines cost 1-10 weight depending on `limit`.
  We budget 1,800/min and also follow the `X-MBX-USED-WEIGHT-1M` header the exchange sends back.
* Gate.io: 200 public requests per 10 s per endpoint. We budget 150 per 10 s.

Quotes come from one bulk book-ticker request per exchange, cached for a few seconds, so quoting 500
contracts costs one request instead of 500.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx
import pandas as pd

from ..instruments import Instrument
from .base import TF_MINUTES, CandleSet, DataUnavailable, Quote, normalise, utcnow
from .providers import Provider

log = logging.getLogger(__name__)

QUOTE_TTL_S = 10.0


class WindowLimiter:
    """Fixed-window budget: at most `capacity` units per `window` seconds, shared by all callers."""

    def __init__(self, capacity: int, window: float):
        self.capacity, self.window = capacity, window
        self._start = 0.0
        self._used = 0
        self._lock = asyncio.Lock()

    async def acquire(self, weight: int = 1) -> None:
        weight = min(weight, self.capacity)
        while True:
            async with self._lock:
                now = time.monotonic()
                if now - self._start >= self.window:
                    self._start, self._used = now, 0
                if self._used + weight <= self.capacity:
                    self._used += weight
                    return
                wait = self.window - (now - self._start) + 0.05
            await asyncio.sleep(wait)

    def observe(self, used: int) -> None:
        """The exchange told us how much of the window is spent (it may count other programs on this IP)."""
        if used > self._used:
            self._used = used


@dataclass
class Contract:
    """One tradable perpetual contract as listed by an exchange."""
    exchange: str          # "binance_futures" | "gate_futures"
    native: str            # exchange symbol, e.g. 1000PEPEUSDT or PEPE_USDT (also our canonical symbol)
    base: str              # exchange base asset, e.g. 1000PEPE
    coin: str              # normalised coin used to match listings across exchanges, e.g. PEPE
    tick: float            # minimum price increment
    volume_usd: float = 0.0  # 24h quote volume

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def coin_of(base: str) -> str:
    """1000PEPE / 1000000MOG / 1MBABYDOGE -> PEPE / MOG / BABYDOGE. 1INCH stays 1INCH."""
    b = base.upper()
    for prefix in ("1000000", "100000", "10000", "1000", "100", "1M"):
        if b.startswith(prefix) and len(b) > len(prefix) and b[len(prefix)].isalpha():
            return b[len(prefix):]
    return b


class _ExchangeProvider(Provider):
    INTERVAL: dict[str, str] = {}

    def __init__(self, base_url: str, limiter: WindowLimiter, concurrency: int = 16):
        self.client = httpx.AsyncClient(timeout=20, base_url=base_url,
                                        limits=httpx.Limits(max_connections=concurrency * 2))
        self.limiter = limiter
        self._sem = asyncio.Semaphore(concurrency)
        self._book: dict[str, tuple[float, float]] = {}
        self._book_at = 0.0
        self._book_lock = asyncio.Lock()

    async def _get(self, path: str, params: dict | None = None, weight: int = 1, retries: int = 3):
        delay = 1.0
        last = "no response"
        for attempt in range(retries):
            await self.limiter.acquire(weight)
            async with self._sem:
                try:
                    r = await self.client.get(path, params=params)
                except httpx.HTTPError as exc:
                    last = f"{type(exc).__name__}: {exc}"
                    r = None
            if r is not None:
                self._observe(r)
                if r.status_code == 200:
                    return r.json()
                if r.status_code == 451 or (r.status_code == 403 and "restricted" in r.text.lower()):
                    raise DataUnavailable(f"{self.name}: this exchange refuses requests from your location (HTTP {r.status_code})")
                if r.status_code == 418:
                    raise DataUnavailable(f"{self.name}: IP temporarily banned for exceeding rate limits (HTTP 418)")
                if r.status_code == 429 or r.status_code >= 500:
                    last = f"HTTP {r.status_code}"
                    retry_after = r.headers.get("Retry-After")
                    if retry_after and retry_after.isdigit():
                        delay = max(delay, float(retry_after))
                else:
                    raise DataUnavailable(f"{self.name} HTTP {r.status_code} {path}: {r.text[:200]}")
            if attempt < retries - 1:
                await asyncio.sleep(delay)
                delay *= 2
        raise DataUnavailable(f"{self.name} {path}: {last}")

    def _observe(self, r: httpx.Response) -> None:
        pass

    async def _bookticker(self) -> dict[str, tuple[float, float]]:
        async with self._book_lock:
            if time.monotonic() - self._book_at > QUOTE_TTL_S or not self._book:
                self._book = await self._fetch_book()
                self._book_at = time.monotonic()
            return self._book

    async def _fetch_book(self) -> dict[str, tuple[float, float]]:  # pragma: no cover - abstract
        raise NotImplementedError

    async def quote(self, inst: Instrument) -> Quote:
        sym = inst.provider_symbols[self.name]
        book = await self._bookticker()
        if sym not in book:
            raise DataUnavailable(f"{self.name} {sym}: no bid/ask (contract not trading?)")
        bid, ask = book[sym]
        if bid <= 0 or ask <= 0 or ask < bid:
            raise DataUnavailable(f"{self.name} {sym}: invalid bid/ask {bid}/{ask}")
        return Quote(inst.symbol, bid, ask, utcnow(), self.name)

    async def aclose(self) -> None:
        await self.client.aclose()


# --------------------------------------------------------------------------- Binance USDT-M
class BinanceFuturesProvider(_ExchangeProvider):
    """Binance USDT-margined perpetuals (fapi.binance.com), public endpoints."""
    name = "binance_futures"
    INTERVAL = {"M5": "5m", "M15": "15m", "M30": "30m", "H1": "1h", "H4": "4h", "D1": "1d", "W1": "1w", "MN1": "1M"}
    MAX_LIMIT = 1500

    def __init__(self, base_url: str = "https://fapi.binance.com", weight_per_minute: int = 1800):
        super().__init__(base_url, WindowLimiter(weight_per_minute, 60.0))

    @staticmethod
    def kline_weight(limit: int) -> int:
        return 1 if limit < 100 else 2 if limit < 500 else 5 if limit <= 1000 else 10

    def _observe(self, r: httpx.Response) -> None:
        used = r.headers.get("X-MBX-USED-WEIGHT-1M") or r.headers.get("x-mbx-used-weight-1m")
        if used and used.isdigit():
            self.limiter.observe(int(used))

    @staticmethod
    def _rows(rows: list, now_ms: float) -> list[dict]:
        return [{"time": pd.Timestamp(r[0], unit="ms", tz="UTC"), "open": r[1], "high": r[2], "low": r[3],
                 "close": r[4], "volume": r[5]} for r in rows if r[6] < now_ms]

    async def candles(self, inst: Instrument, timeframe: str, count: int) -> CandleSet:
        sym = inst.provider_symbols[self.name]
        limit = min(count + 1, self.MAX_LIMIT)
        rows = await self._get("/fapi/v1/klines", {"symbol": sym, "interval": self.INTERVAL[timeframe], "limit": limit},
                               weight=self.kline_weight(limit))
        recs = self._rows(rows, utcnow().timestamp() * 1000)
        if not recs:
            raise DataUnavailable(f"binance futures {sym} {timeframe}: empty")
        return CandleSet(inst.symbol, timeframe, normalise(pd.DataFrame(recs).set_index("time")).tail(count), self.name)

    async def history(self, inst: Instrument, timeframe: str, start: datetime, end: datetime) -> CandleSet:
        sym = inst.provider_symbols[self.name]
        recs, cursor = [], int(start.timestamp() * 1000)
        end_ms, now_ms = int(end.timestamp() * 1000), utcnow().timestamp() * 1000
        while cursor < end_ms:
            rows = await self._get("/fapi/v1/klines", {"symbol": sym, "interval": self.INTERVAL[timeframe],
                                                       "startTime": cursor, "endTime": end_ms, "limit": self.MAX_LIMIT},
                                   weight=self.kline_weight(self.MAX_LIMIT))
            if not rows:
                break
            recs += self._rows(rows, now_ms)
            nxt = rows[-1][0] + TF_MINUTES[timeframe] * 60_000
            if nxt <= cursor or len(rows) < self.MAX_LIMIT:
                break
            cursor = nxt
        if not recs:
            raise DataUnavailable(f"binance futures {sym} {timeframe}: no history")
        return CandleSet(inst.symbol, timeframe, normalise(pd.DataFrame(recs).set_index("time")), self.name)

    async def _fetch_book(self) -> dict[str, tuple[float, float]]:
        data = await self._get("/fapi/v1/ticker/bookTicker", weight=5)
        return {d["symbol"]: (float(d["bidPrice"]), float(d["askPrice"])) for d in data}

    async def contracts(self) -> list[Contract]:
        """Every USDT-margined perpetual on a crypto coin that is trading now, with 24h volume."""
        info = await self._get("/fapi/v1/exchangeInfo", weight=1)
        tickers = await self._get("/fapi/v1/ticker/24hr", weight=40)
        vol = {t["symbol"]: float(t.get("quoteVolume") or 0) for t in tickers}
        out = []
        for s in info.get("symbols", []):
            if s.get("contractType") != "PERPETUAL" or s.get("status") != "TRADING" or s.get("quoteAsset") != "USDT":
                continue
            if s.get("underlyingType", "COIN") != "COIN":
                continue   # index baskets, stock/commodity perps: not crypto coins
            tick = next((float(f["tickSize"]) for f in s.get("filters", []) if f.get("filterType") == "PRICE_FILTER"), 0.0)
            if tick <= 0:
                tick = 10 ** -int(s.get("pricePrecision", 4))
            out.append(Contract(self.name, s["symbol"], s["baseAsset"], coin_of(s["baseAsset"]), tick,
                                vol.get(s["symbol"], 0.0)))
        return out


# --------------------------------------------------------------------------- Gate.io
class GateFuturesProvider(_ExchangeProvider):
    """Gate.io USDT-settled perpetuals (api.gateio.ws/api/v4/futures/usdt), public endpoints."""
    name = "gate_futures"
    INTERVAL = {"M5": "5m", "M15": "15m", "M30": "30m", "H1": "1h", "H4": "4h", "D1": "1d"}
    MAX_POINTS = 2000

    def __init__(self, base_url: str = "https://api.gateio.ws/api/v4", requests_per_10s: int = 150):
        super().__init__(base_url, WindowLimiter(requests_per_10s, 10.0))

    @staticmethod
    def _frame(rows: list, timeframe: str) -> pd.DataFrame:
        recs = [{"time": pd.Timestamp(int(float(r["t"])), unit="s", tz="UTC"), "open": r["o"], "high": r["h"],
                 "low": r["l"], "close": r["c"], "volume": r.get("sum") or r.get("v") or 0} for r in rows]
        if not recs:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        df = normalise(pd.DataFrame(recs).set_index("time"))
        # Gate returns the forming candle last: keep completed candles only.
        now = pd.Timestamp(utcnow())
        return df[df.index + pd.Timedelta(minutes=TF_MINUTES[timeframe]) <= now]

    async def _raw(self, contract: str, timeframe: str, limit: int) -> pd.DataFrame:
        rows = await self._get("/futures/usdt/candlesticks",
                               {"contract": contract, "interval": self.INTERVAL[timeframe], "limit": min(limit, self.MAX_POINTS)})
        return self._frame(rows, timeframe)

    async def candles(self, inst: Instrument, timeframe: str, count: int) -> CandleSet:
        sym = inst.provider_symbols[self.name]
        if timeframe in ("W1", "MN1"):
            # Gate's 7d/30d buckets are not calendar weeks/months: build them from completed daily candles.
            daily = await self._raw(sym, "D1", self.MAX_POINTS)
            df = calendar_resample(daily, timeframe)
        else:
            df = await self._raw(sym, timeframe, count + 1)
        if df.empty:
            raise DataUnavailable(f"gate futures {sym} {timeframe}: empty")
        return CandleSet(inst.symbol, timeframe, df.tail(count), self.name)

    async def history(self, inst: Instrument, timeframe: str, start: datetime, end: datetime) -> CandleSet:
        sym = inst.provider_symbols[self.name]
        if timeframe in ("W1", "MN1"):
            d = await self.history(inst, "D1", start, end)
            return CandleSet(inst.symbol, timeframe, calendar_resample(d.df, timeframe), self.name)
        step = timedelta(minutes=TF_MINUTES[timeframe] * (self.MAX_POINTS - 1))
        frames, cursor = [], start
        while cursor < end:
            to = min(cursor + step, end)
            rows = await self._get("/futures/usdt/candlesticks", {
                "contract": sym, "interval": self.INTERVAL[timeframe],
                "from": int(cursor.timestamp()), "to": int(to.timestamp())})
            df = self._frame(rows, timeframe)
            if len(df):
                frames.append(df)
            cursor = to
        if not frames:
            raise DataUnavailable(f"gate futures {sym} {timeframe}: no history")
        df = pd.concat(frames)
        df = df[~df.index.duplicated()].sort_index()
        return CandleSet(inst.symbol, timeframe, df[(df.index >= start) & (df.index < end)], self.name)

    async def _tickers(self) -> list[dict]:
        return await self._get("/futures/usdt/tickers")

    async def _fetch_book(self) -> dict[str, tuple[float, float]]:
        out = {}
        for t in await self._tickers():
            try:
                bid, ask = float(t.get("highest_bid") or 0), float(t.get("lowest_ask") or 0)
            except (TypeError, ValueError):
                continue
            if bid > 0 and ask > 0:
                out[t["contract"]] = (bid, ask)
        return out

    async def contracts(self) -> list[Contract]:
        info = await self._get("/futures/usdt/contracts")
        tickers = await self._tickers()
        vol = {}
        for t in tickers:
            try:
                vol[t["contract"]] = float(t.get("volume_24h_quote") or t.get("volume_24h_settle") or 0)
            except (TypeError, ValueError):
                vol[t["contract"]] = 0.0
        out = []
        for c in info:
            name = c.get("name", "")
            if not name.endswith("_USDT") or c.get("in_delisting"):
                continue
            if c.get("status") not in (None, "", "trading"):
                continue   # prelaunch, delisting, delisted, circuit_breaker
            if c.get("type", "direct") != "direct":
                continue
            base = name[: -len("_USDT")]
            try:
                tick = float(c.get("order_price_round") or 0)
            except ValueError:
                tick = 0.0
            out.append(Contract(self.name, name, base, coin_of(base), tick or 1e-8, vol.get(name, 0.0)))
        return out


def calendar_resample(daily: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    """Completed daily candles -> completed calendar weeks (Monday open) or months. Drops the forming bucket."""
    if daily.empty:
        return daily
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    if timeframe == "W1":
        out = daily.resample("W-MON", label="left", closed="left").agg(agg).dropna(subset=["open"])
        bucket_end = out.index + pd.Timedelta(days=7)
    else:
        out = daily.resample("MS").agg(agg).dropna(subset=["open"])
        bucket_end = out.index + pd.offsets.MonthBegin(1)
    last_daily_close = daily.index[-1] + pd.Timedelta(days=1)
    return out[bucket_end <= last_daily_close]
