"""Instrument registry: the single source of truth for what the platform monitors.

Contract specifications are common retail-CFD defaults. They differ between
brokers, so every field can be overridden in configuration before sizing real
positions (see docs/PROVIDERS.md).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Category(str, Enum):
    MAJOR = "major"
    MINOR = "minor"
    EXOTIC = "exotic"
    METAL = "metal"
    COMMODITY = "commodity"     # energies, platinum group and base metals (gold and silver stay in METAL)
    INDEX = "index"
    CRYPTO = "crypto"
    # Exchange perpetual futures (USDT-margined), discovered at runtime from the exchanges' public APIs.
    BINANCE_FUTURES = "binance_futures"
    GATE_FUTURES = "gate_futures"


FUTURES_CATEGORIES = (Category.BINANCE_FUTURES, Category.GATE_FUTURES)
CRYPTO_CATEGORIES = (Category.CRYPTO,) + FUTURES_CATEGORIES


@dataclass(frozen=True)
class Instrument:
    symbol: str                 # canonical, e.g. EURUSD
    category: Category
    base: str                   # base currency / asset
    quote: str                  # quote currency
    pip_size: float             # price increment called a "pip" for display
    contract_size: float        # units per 1.0 lot
    max_spread_pips: float      # above this, the instrument is not tradable this cycle
    provider_symbols: dict[str, str] = field(default_factory=dict)
    trades_24_7: bool = False

    @property
    def is_fx(self) -> bool:
        return self.category in (Category.MAJOR, Category.MINOR, Category.EXOTIC)

    @property
    def is_crypto(self) -> bool:
        """Spot crypto and exchange crypto futures: 24/7, crypto score threshold and costs."""
        return self.category in CRYPTO_CATEGORIES

    @property
    def is_exchange_futures(self) -> bool:
        return self.category in FUTURES_CATEGORIES

    @property
    def currencies(self) -> tuple[str, str]:
        return self.base, self.quote


def _fx(sym: str, cat: Category, max_spread: float, oanda: bool = True, td: bool = True) -> Instrument:
    base, quote = sym[:3], sym[3:]
    pip = 0.01 if quote in ("JPY", "HUF", "INR", "THB") else 0.0001
    ps: dict[str, str] = {}
    if oanda:
        ps["oanda"] = f"{base}_{quote}"
    if td:
        ps["twelvedata"] = f"{base}/{quote}"
    return Instrument(sym, cat, base, quote, pip, 100_000, max_spread, ps)


MAJORS = ["EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD"]
MINORS = [
    "EURGBP", "EURJPY", "EURCHF", "EURCAD", "EURAUD", "EURNZD",
    "GBPJPY", "GBPCHF", "GBPCAD", "GBPAUD", "GBPNZD",
    "AUDJPY", "NZDJPY", "CADJPY", "CHFJPY",
    "AUDCAD", "AUDCHF", "AUDNZD",
    "NZDCAD", "NZDCHF",
    "CADCHF",
]
EXOTICS = [
    "USDZAR", "USDMXN", "USDTRY", "USDNOK", "USDSEK", "USDSGD", "USDHKD", "USDPLN",
    "USDHUF", "USDCNH", "USDTHB", "USDINR", "EURTRY", "EURZAR", "GBPZAR", "USDILS",
]

_REGISTRY: list[Instrument] = []
_REGISTRY += [_fx(s, Category.MAJOR, 3.0) for s in MAJORS]
_REGISTRY += [_fx(s, Category.MINOR, 6.0) for s in MINORS]
# Exotics: spreads are wide by nature; the risk engine also rejects setups where
# spread is a large fraction of the stop distance.
_REGISTRY += [_fx(s, Category.EXOTIC, 120.0) for s in EXOTICS]

_REGISTRY += [
    Instrument("XAUUSD", Category.METAL, "XAU", "USD", 0.1, 100, 6.0,
               {"oanda": "XAU_USD", "twelvedata": "XAU/USD"}),
    Instrument("XAGUSD", Category.METAL, "XAG", "USD", 0.01, 5_000, 6.0,
               {"oanda": "XAG_USD", "twelvedata": "XAG/USD"}),
    Instrument("XAUEUR", Category.METAL, "XAU", "EUR", 0.1, 100, 10.0,
               {"oanda": "XAU_EUR", "twelvedata": "XAU/EUR"}),
    Instrument("XAUJPY", Category.METAL, "XAU", "JPY", 10.0, 100, 15.0,
               {"oanda": "XAU_JPY"}),
    Instrument("XAGJPY", Category.METAL, "XAG", "JPY", 1.0, 5_000, 15.0,
               {"oanda": "XAG_JPY"}),
    # Commodities, as offered by Exness on MT5. Contract sizes are Exness's published ones: 1,000 barrels,
    # 10,000 MMBtu, 100 troy oz and 1 tonne. Pips are display units (like gold's 0.1), not the broker's smallest
    # step, and max_spread_pips are starting estimates. Copper is priced per tonne here; OANDA and Twelve Data
    # quote it per pound, so they are deliberately not mapped for it.
    Instrument("USOIL", Category.COMMODITY, "USOIL", "USD", 0.01, 1_000, 12.0,
               {"oanda": "WTICO_USD", "twelvedata": "WTI/USD"}),
    Instrument("UKOIL", Category.COMMODITY, "UKOIL", "USD", 0.01, 1_000, 12.0, {"oanda": "BCO_USD"}),
    Instrument("XNGUSD", Category.COMMODITY, "XNG", "USD", 0.001, 10_000, 30.0, {"oanda": "NATGAS_USD"}),
    Instrument("XPTUSD", Category.COMMODITY, "XPT", "USD", 0.1, 100, 80.0, {"oanda": "XPT_USD"}),
    Instrument("XPDUSD", Category.COMMODITY, "XPD", "USD", 0.1, 100, 150.0, {"oanda": "XPD_USD"}),
    Instrument("XCUUSD", Category.COMMODITY, "XCU", "USD", 1.0, 1, 50.0),
    Instrument("XALUSD", Category.COMMODITY, "XAL", "USD", 1.0, 1, 20.0),
    Instrument("XNIUSD", Category.COMMODITY, "XNI", "USD", 1.0, 1, 100.0),
    Instrument("XPBUSD", Category.COMMODITY, "XPB", "USD", 1.0, 1, 20.0),
    Instrument("XZNUSD", Category.COMMODITY, "XZN", "USD", 1.0, 1, 25.0),
    # Index CFDs: 1 lot = 1 x index point value in quote currency (broker dependent).
    Instrument("NAS100", Category.INDEX, "NAS100", "USD", 1.0, 1, 4.0, {"oanda": "NAS100_USD"}),
    Instrument("US30", Category.INDEX, "US30", "USD", 1.0, 1, 6.0, {"oanda": "US30_USD"}),
    Instrument("SPX500", Category.INDEX, "SPX500", "USD", 0.1, 1, 10.0, {"oanda": "SPX500_USD"}),
    Instrument("GER40", Category.INDEX, "GER40", "EUR", 1.0, 1, 4.0, {"oanda": "DE30_EUR"}),
    Instrument("UK100", Category.INDEX, "UK100", "GBP", 1.0, 1, 4.0, {"oanda": "UK100_GBP"}),
    Instrument("JPN225", Category.INDEX, "JPN225", "JPY", 1.0, 1, 15.0, {"oanda": "JP225_USD"}),
    # Crypto: Binance spot USDT pairs are used as the USD price (USDT ~ USD, disclosed in UI).
    Instrument("BTCUSD", Category.CRYPTO, "BTC", "USD", 1.0, 1, 50.0,
               {"binance": "BTCUSDT", "twelvedata": "BTC/USD"}, trades_24_7=True),
    Instrument("ETHUSD", Category.CRYPTO, "ETH", "USD", 0.1, 1, 50.0,
               {"binance": "ETHUSDT", "twelvedata": "ETH/USD"}, trades_24_7=True),
    Instrument("SOLUSD", Category.CRYPTO, "SOL", "USD", 0.01, 1, 50.0,
               {"binance": "SOLUSDT", "twelvedata": "SOL/USD"}, trades_24_7=True),
    Instrument("XRPUSD", Category.CRYPTO, "XRP", "USD", 0.0001, 1, 50.0,
               {"binance": "XRPUSDT", "twelvedata": "XRP/USD"}, trades_24_7=True),
    Instrument("BNBUSD", Category.CRYPTO, "BNB", "USD", 0.01, 1, 50.0,
               {"binance": "BNBUSDT", "twelvedata": "BNB/USD"}, trades_24_7=True),
]

# Base metals follow the London Metal Exchange's electronic hours (see engine/sessions.py).
BASE_METALS = frozenset({"XCUUSD", "XALUSD", "XNIUSD", "XPBUSD", "XZNUSD"})

INSTRUMENTS: dict[str, Instrument] = {i.symbol: i for i in _REGISTRY}
# The fixed list above (forex, metals, commodities, indices, spot crypto). Exchange futures are added to INSTRUMENTS at
# runtime by app.data.futures and are never part of this list.
CORE_SYMBOLS: tuple[str, ...] = tuple(i.symbol for i in _REGISTRY)

STRENGTH_CURRENCIES = [
    "USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD", "ZAR", "MXN", "TRY",
    "NOK", "SEK", "SGD", "CNH", "PLN", "HUF", "INR", "THB", "HKD", "ILS",
]


def get(symbol: str) -> Instrument:
    try:
        return INSTRUMENTS[symbol.upper()]
    except KeyError as exc:
        raise KeyError(f"Unknown instrument {symbol}") from exc


def core_instruments() -> list[Instrument]:
    return [INSTRUMENTS[s] for s in CORE_SYMBOLS]


def register(inst: Instrument) -> None:
    """Add (or update) a runtime instrument. Core instruments are never replaced."""
    if inst.symbol in CORE_SYMBOLS:
        return
    INSTRUMENTS[inst.symbol] = inst


def fx_pairs() -> list[Instrument]:
    return [i for i in _REGISTRY if i.is_fx]
