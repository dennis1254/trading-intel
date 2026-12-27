"""Market data provider adapters.

Each adapter returns completed candles and live quotes, or raises DataUnavailable.
No adapter ever fills gaps with invented prices. The SimulatedProvider is a
development tool only: its output is flagged simulated=True end to end and the
pipeline refuses to notify or publish anything derived from it.
"""
from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone

import httpx
import numpy as np
import pandas as pd

from ..instruments import Instrument
from .base import TF_MINUTES, CandleSet, DataUnavailable, Quote, normalise, utcnow

log = logging.getLogger(__name__)


class Provider(ABC):
    name: str
    simulated = False

    def supports(self, inst: Instrument) -> bool:
        return self.name in inst.provider_symbols

    @abstractmethod
    async def candles(self, inst: Instrument, timeframe: str, count: int) -> CandleSet: ...

    @abstractmethod
    async def quote(self, inst: Instrument) -> Quote: ...

    async def history(self, inst: Instrument, timeframe: str, start: datetime, end: datetime) -> CandleSet:
        """Completed candles between start and end (UTC), paginated. Override per provider."""
        raise DataUnavailable(f"{self.name} does not support historical downloads")

    async def aclose(self) -> None:  # pragma: no cover - trivial
        pass


async def _get_json(client: httpx.AsyncClient, url: str, *, params=None, headers=None, retries: int = 3):
    """GET with bounded retries and exponential backoff on 429/5xx/network errors."""
    delay = 1.0
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            r = await client.get(url, params=params, headers=headers)
            if r.status_code == 429 or r.status_code >= 500:
                last_exc = DataUnavailable(f"HTTP {r.status_code} from {url}")
            elif r.status_code >= 400:
                raise DataUnavailable(f"HTTP {r.status_code} from {url}: {r.text[:200]}")
            else:
                return r.json()
        except httpx.HTTPError as exc:
            last_exc = exc
        if attempt < retries - 1:
            await asyncio.sleep(delay)
            delay *= 2
    raise DataUnavailable(f"{url}: {last_exc}")


# --------------------------------------------------------------------------- OANDA
class OandaProvider(Provider):
    """OANDA v20 REST. Broker bid/ask feed: preferred for FX, metals and index CFDs."""
    name = "oanda"
    GRAN = {"M5": "M5", "M15": "M15", "M30": "M30", "H1": "H1", "H4": "H4", "D1": "D", "W1": "W", "MN1": "M"}

    def __init__(self, api_key: str, account_id: str | None, environment: str = "practice"):
        host = "api-fxpractice.oanda.com" if environment == "practice" else "api-fxtrade.oanda.com"
        self.base = f"https://{host}/v3"
        self.account_id = account_id
        self.client = httpx.AsyncClient(
            timeout=20, headers={"Authorization": f"Bearer {api_key}", "Accept-Datetime-Format": "RFC3339"}
        )
        self._sem = asyncio.Semaphore(10)

    async def candles(self, inst: Instrument, timeframe: str, count: int) -> CandleSet:
        sym = inst.provider_symbols["oanda"]
        params = {"granularity": self.GRAN[timeframe], "count": min(count + 1, 5000), "price": "M"}
        # Default OANDA alignment: daily candles close 17:00 New York (FX convention).
        async with self._sem:
            data = await _get_json(self.client, f"{self.base}/instruments/{sym}/candles", params=params)
        rows = [
            {"time": c["time"], "open": c["mid"]["o"], "high": c["mid"]["h"], "low": c["mid"]["l"],
             "close": c["mid"]["c"], "volume": c.get("volume", 0)}
            for c in data.get("candles", []) if c.get("complete")
        ]
        if not rows:
            raise DataUnavailable(f"oanda {sym} {timeframe}: no completed candles")
        df = pd.DataFrame(rows).set_index("time")
        return CandleSet(inst.symbol, timeframe, normalise(df).tail(count), self.name)

    async def history(self, inst: Instrument, timeframe: str, start: datetime, end: datetime) -> CandleSet:
        sym = inst.provider_symbols["oanda"]
        frames, cursor = [], start
        while cursor < end:
            params = {"granularity": self.GRAN[timeframe], "price": "M", "from": cursor.isoformat(), "count": 5000}
            async with self._sem:
                data = await _get_json(self.client, f"{self.base}/instruments/{sym}/candles", params=params)
            rows = [{"time": c["time"], "open": c["mid"]["o"], "high": c["mid"]["h"], "low": c["mid"]["l"],
                     "close": c["mid"]["c"], "volume": c.get("volume", 0)}
                    for c in data.get("candles", []) if c.get("complete")]
            if not rows:
                break
            df = normalise(pd.DataFrame(rows).set_index("time"))
            frames.append(df)
            nxt = df.index[-1].to_pydatetime() + timedelta(minutes=TF_MINUTES[timeframe])
            if nxt <= cursor:
                break
            cursor = nxt
        if not frames:
            raise DataUnavailable(f"oanda {sym} {timeframe}: no history")
        df = pd.concat(frames)
        df = df[~df.index.duplicated()].sort_index()
        return CandleSet(inst.symbol, timeframe, df[(df.index >= start) & (df.index < end)], self.name)

    async def quote(self, inst: Instrument) -> Quote:
        if not self.account_id:
            raise DataUnavailable("OANDA_ACCOUNT_ID is required for live pricing")
        sym = inst.provider_symbols["oanda"]
        async with self._sem:
            data = await _get_json(self.client, f"{self.base}/accounts/{self.account_id}/pricing",
                                   params={"instruments": sym})
        prices = data.get("prices") or []
        if not prices:
            raise DataUnavailable(f"oanda {sym}: no price")
        p = prices[0]
        return Quote(inst.symbol, float(p["bids"][0]["price"]), float(p["asks"][0]["price"]),
                     pd.Timestamp(p["time"]).to_pydatetime(), self.name, bool(p.get("tradeable", True)))

    async def aclose(self) -> None:
        await self.client.aclose()


# --------------------------------------------------------------------------- MT5 bridge
class MT5BridgeProvider(Provider):
    """Broker feed from a MetaTrader 5 terminal via the mt5bridge service (see mt5bridge/README.md).

    The bridge resolves broker symbol names (e.g. Exness "EURUSDm", "USTECm"), returns completed
    candles in UTC and the broker's own bid/ask, so spreads are real broker spreads.
    """
    name = "mt5"

    def __init__(self, url: str, token: str | None):
        self.base = url.rstrip("/")
        self.client = httpx.AsyncClient(timeout=30, headers={"X-Bridge-Token": token or ""})
        self._sem = asyncio.Semaphore(4)   # the terminal serialises calls anyway

    def supports(self, inst: Instrument) -> bool:
        return True   # the bridge answers 404 for symbols the broker account lacks

    async def _get(self, path: str, params=None) -> dict:
        async with self._sem:
            try:
                r = await self.client.get(f"{self.base}{path}", params=params)
            except httpx.HTTPError as exc:
                raise DataUnavailable(f"mt5 bridge unreachable: {exc}") from exc
        if r.status_code != 200:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise DataUnavailable(f"mt5 bridge HTTP {r.status_code}: {str(detail)[:200]}")
        return r.json()

    @staticmethod
    def _frame(data: dict, what: str) -> pd.DataFrame:
        rows = data.get("candles") or []
        if not rows:
            raise DataUnavailable(f"mt5 {what}: no candles")
        return normalise(pd.DataFrame(rows).set_index("time"))

    async def candles(self, inst: Instrument, timeframe: str, count: int) -> CandleSet:
        data = await self._get(f"/candles/{inst.symbol}", {"tf": timeframe, "count": min(count, 5000)})
        return CandleSet(inst.symbol, timeframe, self._frame(data, f"{inst.symbol} {timeframe}").tail(count), self.name)

    async def history(self, inst: Instrument, timeframe: str, start: datetime, end: datetime) -> CandleSet:
        data = await self._get(f"/history/{inst.symbol}",
                               {"tf": timeframe, "start": start.isoformat(), "end": end.isoformat()})
        df = self._frame(data, f"{inst.symbol} {timeframe} history")
        return CandleSet(inst.symbol, timeframe, df[(df.index >= start) & (df.index < end)], self.name)

    async def quote(self, inst: Instrument) -> Quote:
        q = await self._get(f"/quote/{inst.symbol}")
        return Quote(inst.symbol, float(q["bid"]), float(q["ask"]), pd.Timestamp(q["time"]).to_pydatetime(),
                     self.name, bool(q.get("tradeable", True)))

    async def aclose(self) -> None:
        await self.client.aclose()


# ---------------------------------------------------------------------- Twelve Data
class TwelveDataProvider(Provider):
    """Twelve Data REST. Good FX/metal/crypto coverage; no bid/ask, so spread is unknown."""
    name = "twelvedata"
    INTERVAL = {"M5": "5min", "M15": "15min", "M30": "30min", "H1": "1h", "H4": "4h",
                "D1": "1day", "W1": "1week", "MN1": "1month"}

    def __init__(self, api_key: str, requests_per_minute: int = 8):
        self.key = api_key
        self.client = httpx.AsyncClient(timeout=20, base_url="https://api.twelvedata.com")
        self._interval = 60.0 / max(requests_per_minute, 1)
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def _throttle(self):
        async with self._lock:
            loop = asyncio.get_running_loop()
            wait = self._last + self._interval - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = loop.time()

    async def candles(self, inst: Instrument, timeframe: str, count: int) -> CandleSet:
        await self._throttle()
        data = await _get_json(self.client, "/time_series", params={
            "symbol": inst.provider_symbols["twelvedata"], "interval": self.INTERVAL[timeframe],
            "outputsize": min(count + 1, 5000), "timezone": "UTC", "apikey": self.key})
        if data.get("status") == "error":
            raise DataUnavailable(f"twelvedata {inst.symbol}: {data.get('message')}")
        values = data.get("values") or []
        if not values:
            raise DataUnavailable(f"twelvedata {inst.symbol} {timeframe}: empty")
        df = pd.DataFrame(values).set_index("datetime")
        if "volume" not in df:
            df["volume"] = 0
        df = normalise(df)
        # Drop the forming candle: its open + duration is still in the future.
        if df.index[-1] + timedelta(minutes=TF_MINUTES[timeframe]) > pd.Timestamp(utcnow()):
            df = df.iloc[:-1]
        return CandleSet(inst.symbol, timeframe, df.tail(count), self.name)

    async def history(self, inst: Instrument, timeframe: str, start: datetime, end: datetime) -> CandleSet:
        frames, cursor_end = [], end
        while cursor_end > start:
            await self._throttle()
            data = await _get_json(self.client, "/time_series", params={
                "symbol": inst.provider_symbols["twelvedata"], "interval": self.INTERVAL[timeframe],
                "start_date": start.strftime("%Y-%m-%d %H:%M:%S"), "end_date": cursor_end.strftime("%Y-%m-%d %H:%M:%S"),
                "outputsize": 5000, "timezone": "UTC", "apikey": self.key})
            if data.get("status") == "error":
                break
            values = data.get("values") or []
            if not values:
                break
            df = pd.DataFrame(values).set_index("datetime")
            if "volume" not in df:
                df["volume"] = 0
            df = normalise(df)
            frames.append(df)
            if len(values) < 5000:
                break
            cursor_end = df.index[0].to_pydatetime()
        if not frames:
            raise DataUnavailable(f"twelvedata {inst.symbol} {timeframe}: no history")
        df = pd.concat(frames)
        df = df[~df.index.duplicated()].sort_index()
        now = pd.Timestamp(utcnow())
        df = df[df.index + pd.Timedelta(minutes=TF_MINUTES[timeframe]) <= now]
        return CandleSet(inst.symbol, timeframe, df[(df.index >= start) & (df.index < end)], self.name)

    async def quote(self, inst: Instrument) -> Quote:
        await self._throttle()
        data = await _get_json(self.client, "/price", params={
            "symbol": inst.provider_symbols["twelvedata"], "apikey": self.key})
        if "price" not in data:
            raise DataUnavailable(f"twelvedata {inst.symbol}: {data.get('message')}")
        px = float(data["price"])
        # No bid/ask available: spread reported as 0 and flagged as unknown upstream.
        return Quote(inst.symbol, px, px, utcnow(), self.name)

    async def aclose(self) -> None:
        await self.client.aclose()


# -------------------------------------------------------------------------- Binance
class BinanceProvider(Provider):
    """Binance public spot market data (no key). USDT pairs stand in for USD."""
    name = "binance"
    INTERVAL = {"M5": "5m", "M15": "15m", "M30": "30m", "H1": "1h", "H4": "4h", "D1": "1d", "W1": "1w", "MN1": "1M"}

    def __init__(self, base_url: str = "https://data-api.binance.vision"):
        self.client = httpx.AsyncClient(timeout=20, base_url=base_url)

    async def candles(self, inst: Instrument, timeframe: str, count: int) -> CandleSet:
        rows = await _get_json(self.client, "/api/v3/klines", params={
            "symbol": inst.provider_symbols["binance"], "interval": self.INTERVAL[timeframe],
            "limit": min(count + 1, 1000)})
        now_ms = utcnow().timestamp() * 1000
        recs = [{"time": pd.Timestamp(r[0], unit="ms", tz="UTC"), "open": r[1], "high": r[2], "low": r[3],
                 "close": r[4], "volume": r[5]} for r in rows if r[6] < now_ms]
        if not recs:
            raise DataUnavailable(f"binance {inst.symbol} {timeframe}: empty")
        df = pd.DataFrame(recs).set_index("time")
        return CandleSet(inst.symbol, timeframe, normalise(df).tail(count), self.name)

    async def history(self, inst: Instrument, timeframe: str, start: datetime, end: datetime) -> CandleSet:
        recs, cursor = [], int(start.timestamp() * 1000)
        end_ms = int(end.timestamp() * 1000)
        now_ms = utcnow().timestamp() * 1000
        while cursor < end_ms:
            rows = await _get_json(self.client, "/api/v3/klines", params={
                "symbol": inst.provider_symbols["binance"], "interval": self.INTERVAL[timeframe],
                "startTime": cursor, "endTime": end_ms, "limit": 1000})
            if not rows:
                break
            recs += [{"time": pd.Timestamp(r[0], unit="ms", tz="UTC"), "open": r[1], "high": r[2], "low": r[3],
                      "close": r[4], "volume": r[5]} for r in rows if r[6] < now_ms]
            nxt = rows[-1][0] + TF_MINUTES[timeframe] * 60_000
            if nxt <= cursor or len(rows) < 1000:
                break
            cursor = nxt
        if not recs:
            raise DataUnavailable(f"binance {inst.symbol} {timeframe}: no history")
        df = normalise(pd.DataFrame(recs).set_index("time"))
        return CandleSet(inst.symbol, timeframe, df, self.name)

    async def quote(self, inst: Instrument) -> Quote:
        d = await _get_json(self.client, "/api/v3/ticker/bookTicker",
                            params={"symbol": inst.provider_symbols["binance"]})
        return Quote(inst.symbol, float(d["bidPrice"]), float(d["askPrice"]), utcnow(), self.name)

    async def aclose(self) -> None:
        await self.client.aclose()


# ------------------------------------------------------------------------ Simulated
class SimulatedProvider(Provider):
    """DEVELOPMENT SIMULATION ONLY. Deterministic random walk. Never used for signals users act on."""
    name = "simulated"
    simulated = True
    SEED_PRICES = {"JPY": 150.0, "XAU": 2650.0, "XAG": 31.0, "USOIL": 65.0, "UKOIL": 69.0, "XNG": 3.5,
                   "XPT": 1_600.0, "XPD": 1_400.0, "XCU": 11_000.0, "XAL": 2_800.0, "XNI": 15_000.0, "XPB": 2_000.0,
                   "XZN": 3_000.0, "BTC": 95_000.0, "ETH": 3_500.0}

    def supports(self, inst: Instrument) -> bool:
        return True

    def _series(self, inst: Instrument, timeframe: str, count: int) -> pd.DataFrame:
        rng = np.random.default_rng(abs(hash((inst.symbol, timeframe))) % 2**32)
        start = self.SEED_PRICES.get(inst.base, self.SEED_PRICES.get(inst.quote, 1.1))
        vol = 0.0008 * np.sqrt(TF_MINUTES[timeframe] / 60)
        rets = rng.normal(0.00005, vol, count)
        close = start * np.exp(np.cumsum(rets))
        open_ = np.concatenate([[start], close[:-1]])
        spread = np.abs(rng.normal(0, vol, count)) * close
        high = np.maximum(open_, close) + spread
        low = np.minimum(open_, close) - spread
        end = pd.Timestamp(utcnow()).floor(f"{TF_MINUTES[timeframe]}min")
        idx = pd.date_range(end=end - pd.Timedelta(minutes=TF_MINUTES[timeframe]), periods=count,
                            freq=f"{TF_MINUTES[timeframe]}min", tz="UTC")
        return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close,
                             "volume": rng.integers(100, 1000, count)}, index=idx)

    async def candles(self, inst: Instrument, timeframe: str, count: int) -> CandleSet:
        return CandleSet(inst.symbol, timeframe, normalise(self._series(inst, timeframe, count)), self.name, True)

    async def history(self, inst: Instrument, timeframe: str, start: datetime, end: datetime) -> CandleSet:
        n = int((end - start).total_seconds() // 60 // TF_MINUTES[timeframe])
        df = self._series(inst, timeframe, max(n, 1))
        df.index = pd.date_range(start, periods=len(df), freq=f"{TF_MINUTES[timeframe]}min", tz="UTC")
        return CandleSet(inst.symbol, timeframe, normalise(df), self.name, True)

    async def quote(self, inst: Instrument) -> Quote:
        px = float(self._series(inst, "M5", 50)["close"].iloc[-1])
        half = inst.pip_size * 0.5
        return Quote(inst.symbol, px - half, px + half, datetime.now(timezone.utc), self.name)
