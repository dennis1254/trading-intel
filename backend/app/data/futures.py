"""Crypto futures universe: every perpetual on Binance USDT-M and Gate.io, chosen for the scanner.

Settings (Settings → Crypto futures scanner, key settings.futures_scanner):

* each exchange can be switched on or off;
* a coin listed on both exchanges is scanned once, on the exchange you prefer (default Binance). If it is
  too thin there but liquid on the other, the other is used. Prices of the two listings are never mixed
  (they can differ in scale, e.g. Binance 1000PEPEUSDT vs Gate PEPE_USDT);
* coins the platform already covers as spot crypto (BTC, ETH, SOL, XRP, BNB) are skipped by default, so the
  same idea is not signalled twice;
* contracts below a 24h volume floor are skipped (dead contracts give stale candles and wide spreads);
* an optional cap keeps only the N most traded coins.

Contracts are refreshed from the exchanges before each scan (at most once every 50 minutes) and kept in the
database, so the API and the worker see the same list and a restart works without the network. Every
contract ever seen stays registered as an instrument for the life of the process, so a signal on a coin that
later drops out of the scan is still monitored to its end.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from pydantic import BaseModel, Field

from ..instruments import CORE_SYMBOLS, INSTRUMENTS, Category, Instrument, register
from .exchange_futures import BinanceFuturesProvider, Contract, GateFuturesProvider

log = logging.getLogger(__name__)

KEY = "settings.futures_scanner"
CACHE_KEY = "futures.universe"
REFRESH_EVERY_S = 50 * 60
EXCHANGES = {"binance_futures": "Binance USDT-M futures", "gate_futures": "Gate.io USDT futures"}
CATEGORY = {"binance_futures": Category.BINANCE_FUTURES, "gate_futures": Category.GATE_FUTURES}
MAX_SPREAD_TICKS = 50.0


class FuturesSettings(BaseModel):
    binance_enabled: bool = True
    gate_enabled: bool = True
    prefer: str = Field("binance_futures", pattern="^(binance_futures|gate_futures)$")
    min_volume_usd: float = Field(1_000_000, ge=0, description="skip contracts with less 24h volume (USDT); 0 = scan all")
    max_symbols: int = Field(0, ge=0, le=2000, description="scan only the N most traded coins; 0 = no cap")
    skip_core_coins: bool = Field(True, description="skip coins already scanned as spot crypto (BTCUSD, ETHUSD, ...)")
    shortlist_size: int = Field(10, ge=0, le=50, description="futures given full multi-timeframe analysis per scan")
    model_config = {"extra": "forbid"}

    def enabled(self, exchange: str) -> bool:
        return self.binance_enabled if exchange == "binance_futures" else self.gate_enabled


def load_settings(session_factory) -> FuturesSettings:
    from ..db.models import CacheEntry
    with session_factory() as db:
        row = db.get(CacheEntry, KEY)
        value = dict(row.value) if row and row.value else {}
    try:
        return FuturesSettings.model_validate(value)
    except Exception:
        return FuturesSettings()


def save_settings(session_factory, s: FuturesSettings) -> None:
    from ..db.models import CacheEntry
    with session_factory() as db:
        db.merge(CacheEntry(key=KEY, value=s.model_dump(), updated_at=datetime.now(timezone.utc)))
        db.commit()


def core_coins() -> set[str]:
    return {INSTRUMENTS[s].base for s in CORE_SYMBOLS if INSTRUMENTS[s].category == Category.CRYPTO}


def to_instrument(c: Contract) -> Instrument:
    # base = the plain coin (PEPE), so news and exposure checks treat 1000PEPEUSDT and PEPE_USDT as PEPE.
    # USDT stands in for USD, as for spot crypto.
    return Instrument(c.native, CATEGORY[c.exchange], c.coin, "USD", c.tick, 1, MAX_SPREAD_TICKS,
                      {c.exchange: c.native}, trades_24_7=True)


def select(contracts: dict[str, list[Contract]], s: FuturesSettings, skip: set[str] | None = None) -> list[Contract]:
    """Pick one contract per coin from the enabled exchanges. Pure function (tested)."""
    skip = skip if skip is not None else (core_coins() if s.skip_core_coins else set())
    order = [s.prefer] + [e for e in EXCHANGES if e != s.prefer]
    order = [e for e in order if s.enabled(e)]
    best: dict[str, Contract] = {}
    for ex in order:   # preferred exchange first: it wins any coin it lists with enough volume
        for c in contracts.get(ex, []):
            if c.coin in skip or c.volume_usd < s.min_volume_usd or c.coin in best:
                continue
            best[c.coin] = c
    chosen = sorted(best.values(), key=lambda c: -c.volume_usd)
    return chosen[: s.max_symbols] if s.max_symbols else chosen


class FuturesUniverse:
    def __init__(self, session_factory, binance: BinanceFuturesProvider | None, gate: GateFuturesProvider | None):
        self.sf = session_factory
        self.providers = {k: v for k, v in (("binance_futures", binance), ("gate_futures", gate)) if v is not None}
        self.contracts: dict[str, list[Contract]] = {}
        self.fetched_at: dict[str, str] = {}
        self.errors: dict[str, str] = {}
        self._refreshed = 0.0
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------- persistence
    def load_cached(self) -> None:
        from ..db.models import CacheEntry
        try:
            with self.sf() as db:
                row = db.get(CacheEntry, CACHE_KEY)
                value = dict(row.value) if row and row.value else {}
        except Exception:
            log.exception("could not read cached futures universe")
            return
        for ex, rows in (value.get("contracts") or {}).items():
            if ex in EXCHANGES:
                self.contracts[ex] = [Contract(**r) for r in rows]
        self.fetched_at = value.get("fetched_at") or {}
        self._register()

    def _save(self) -> None:
        from ..db.models import CacheEntry
        value = {"contracts": {ex: [c.to_dict() for c in cs] for ex, cs in self.contracts.items()},
                 "fetched_at": self.fetched_at}
        with self.sf() as db:
            db.merge(CacheEntry(key=CACHE_KEY, value=value, updated_at=datetime.now(timezone.utc)))
            db.commit()

    def _register(self) -> None:
        for cs in self.contracts.values():
            for c in cs:
                register(to_instrument(c))

    # ------------------------------------------------------------- refresh
    async def refresh(self, force: bool = False) -> None:
        """Re-read contract lists and 24h volumes from the enabled exchanges. Failures keep the last list."""
        loop = asyncio.get_running_loop()
        async with self._lock:
            if not force and self._refreshed and loop.time() - self._refreshed < REFRESH_EVERY_S:
                return
            s = load_settings(self.sf)
            todo = {ex: p for ex, p in self.providers.items() if s.enabled(ex)}
            results = await asyncio.gather(*(p.contracts() for p in todo.values()), return_exceptions=True)
            for ex, res in zip(todo, results):
                if isinstance(res, BaseException):
                    self.errors[ex] = str(res)[:300]
                    log.warning("futures contract list from %s failed: %s", ex, res)
                    continue
                if res:
                    self.contracts[ex] = res
                    self.fetched_at[ex] = datetime.now(timezone.utc).isoformat()
                    self.errors.pop(ex, None)
            self._refreshed = loop.time()
            self._register()
            try:
                self._save()
            except Exception:
                log.exception("could not cache futures universe")

    # ------------------------------------------------------------- views
    def selected(self, s: FuturesSettings | None = None) -> list[Contract]:
        return select(self.contracts, s or load_settings(self.sf))

    def scan_symbols(self, s: FuturesSettings | None = None) -> list[str]:
        return [c.native for c in self.selected(s) if c.native in INSTRUMENTS]

    def summary(self) -> dict:
        s = load_settings(self.sf)
        chosen = self.selected(s)
        per = {ex: sum(1 for c in chosen if c.exchange == ex) for ex in EXCHANGES}
        listed = {ex: len(self.contracts.get(ex, [])) for ex in EXCHANGES}
        return {"settings": s.model_dump(), "exchanges": [
            {"key": ex, "name": name, "enabled": s.enabled(ex), "listed": listed[ex], "scanned": per[ex],
             "fetched_at": self.fetched_at.get(ex), "error": self.errors.get(ex)} for ex, name in EXCHANGES.items()],
            "scanned_total": len(chosen),
            "top": [{"symbol": c.native, "exchange": c.exchange, "coin": c.coin, "volume_usd": round(c.volume_usd)}
                    for c in chosen[:15]]}
