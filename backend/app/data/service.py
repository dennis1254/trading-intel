"""Provider routing, failover and data-freshness validation."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from ..config import Settings
from ..instruments import Instrument
from .base import TF_MINUTES, CandleSet, DataUnavailable, Quote
from .providers import BinanceProvider, MT5BridgeProvider, OandaProvider, Provider, SimulatedProvider, TwelveDataProvider

log = logging.getLogger(__name__)

# Maximum age of the last *completed* candle while the market is open.
FRESHNESS_SLACK = timedelta(minutes=10)
QUOTE_MAX_AGE = timedelta(minutes=3)


class MarketData:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.providers: dict[str, Provider] = {}
        if settings.mt5_bridge_url:
            self.providers["mt5"] = MT5BridgeProvider(settings.mt5_bridge_url, settings.mt5_bridge_token)
        if settings.oanda_api_key:
            self.providers["oanda"] = OandaProvider(settings.oanda_api_key, settings.oanda_account_id,
                                                    settings.oanda_environment)
        if settings.twelvedata_api_key:
            self.providers["twelvedata"] = TwelveDataProvider(settings.twelvedata_api_key,
                                                               settings.twelvedata_requests_per_minute)
        self.providers["binance"] = BinanceProvider(settings.binance_base_url)  # public, no key
        if settings.allow_simulated_data:
            self.providers["simulated"] = SimulatedProvider()

    def chain(self, inst: Instrument) -> list[Provider]:
        order = self.settings.crypto_providers if inst.trades_24_7 else self.settings.fx_providers
        out = [self.providers[n] for n in order if n in self.providers and self.providers[n].supports(inst)]
        if not out and "simulated" in self.providers:
            out = [self.providers["simulated"]]
        return out

    def coverage(self, inst: Instrument) -> list[str]:
        return [p.name for p in self.chain(inst)]

    async def candles(self, inst: Instrument, timeframe: str, count: int) -> CandleSet:
        errors = []
        for p in self.chain(inst):
            try:
                return await p.candles(inst, timeframe, count)
            except DataUnavailable as exc:
                errors.append(f"{p.name}: {exc}")
                log.warning("candles %s %s failed on %s: %s", inst.symbol, timeframe, p.name, exc)
        raise DataUnavailable("; ".join(errors) or f"no configured provider covers {inst.symbol}")

    async def history(self, inst: Instrument, timeframe: str, start: datetime, end: datetime) -> CandleSet:
        errors = []
        for p in self.chain(inst):
            try:
                return await p.history(inst, timeframe, start, end)
            except DataUnavailable as exc:
                errors.append(f"{p.name}: {exc}")
        raise DataUnavailable("; ".join(errors) or f"no configured provider covers {inst.symbol}")

    async def quote(self, inst: Instrument) -> Quote:
        errors = []
        for p in self.chain(inst):
            try:
                return await p.quote(inst)
            except DataUnavailable as exc:
                errors.append(f"{p.name}: {exc}")
        raise DataUnavailable("; ".join(errors) or f"no configured provider covers {inst.symbol}")

    async def aclose(self) -> None:
        for p in self.providers.values():
            await p.aclose()


def check_fresh(cs: CandleSet, now: datetime, market_is_open: bool) -> str | None:
    """Return a reason string if the candle set is stale, else None."""
    if not market_is_open:
        return None
    tf = TF_MINUTES[cs.timeframe]
    if tf >= 1440:
        max_age = timedelta(days=4 if tf == 1440 else 10) if tf < 43200 else timedelta(days=40)
    else:
        max_age = timedelta(minutes=2 * tf) + FRESHNESS_SLACK
    age = now - cs.last_close_time
    if age > max_age:
        return f"{cs.timeframe} data stale: last candle closed {age} ago (max {max_age})"
    return None


def check_quote(q: Quote, now: datetime) -> str | None:
    if now - q.time > QUOTE_MAX_AGE:
        return f"quote stale ({now - q.time} old)"
    if not q.tradeable:
        return "instrument not tradeable at broker right now"
    return None
