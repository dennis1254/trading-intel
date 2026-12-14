"""Binance USDT-M + Gate.io futures scanner: contract discovery, coin selection, data parsing, routing."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

import httpx
import pandas as pd
import pytest

from app.config import Settings
from app.data import futures as fut
from app.data.exchange_futures import (BinanceFuturesProvider, Contract, GateFuturesProvider, WindowLimiter,
                                       calendar_resample, coin_of)
from app.data.base import DataUnavailable
from app.data.service import MarketData
from app.db.models import make_session_factory
from app.instruments import INSTRUMENTS, Category, core_instruments
from app.notify import alert_rules as ar


def run(coro):
    return asyncio.run(coro)


def mock(provider, handler):
    base = str(provider.client.base_url)
    provider.client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=base)
    return provider


def C(ex, native, base, vol, tick=0.01):
    return Contract(ex, native, base, coin_of(base), tick, vol)


# ------------------------------------------------------------------ coin matching and selection
@pytest.mark.parametrize("base,coin", [("1000PEPE", "PEPE"), ("1000000MOG", "MOG"), ("1MBABYDOGE", "BABYDOGE"),
                                       ("1INCH", "1INCH"), ("BTC", "BTC"), ("1000SATS", "SATS")])
def test_coin_of(base, coin):
    assert coin_of(base) == coin


CONTRACTS = {
    "binance_futures": [C("binance_futures", "BTCUSDT", "BTC", 9e9), C("binance_futures", "1000PEPEUSDT", "1000PEPE", 5e8),
                        C("binance_futures", "DOGEUSDT", "DOGE", 1e9), C("binance_futures", "THINUSDT", "THIN", 2e5)],
    "gate_futures": [C("gate_futures", "BTC_USDT", "BTC", 3e9), C("gate_futures", "PEPE_USDT", "PEPE", 9e8),
                     C("gate_futures", "THIN_USDT", "THIN", 4e6), C("gate_futures", "GATEONLY_USDT", "GATEONLY", 2e6)],
}


def test_select_dedupes_prefers_binance_and_skips_core_coins():
    chosen = fut.select(CONTRACTS, fut.FuturesSettings())
    names = [c.native for c in chosen]
    assert "BTCUSDT" not in names and "BTC_USDT" not in names     # BTC already scanned as spot BTCUSD
    assert "1000PEPEUSDT" in names and "PEPE_USDT" not in names     # one listing per coin, Binance preferred
    assert "THIN_USDT" in names and "THINUSDT" not in names         # too thin on Binance, liquid on Gate
    assert "GATEONLY_USDT" in names
    assert names == sorted(names, key=lambda n: -next(c.volume_usd for c in chosen if c.native == n))


def test_select_prefer_gate_toggles_and_cap():
    s = fut.FuturesSettings(prefer="gate_futures", skip_core_coins=False)
    names = [c.native for c in fut.select(CONTRACTS, s)]
    assert "PEPE_USDT" in names and "BTC_USDT" in names and "BTCUSDT" not in names
    only_binance = fut.select(CONTRACTS, fut.FuturesSettings(gate_enabled=False))
    assert {c.exchange for c in only_binance} == {"binance_futures"}
    assert fut.select(CONTRACTS, fut.FuturesSettings(binance_enabled=False, gate_enabled=False)) == []
    assert len(fut.select(CONTRACTS, fut.FuturesSettings(max_symbols=2))) == 2
    every = fut.select(CONTRACTS, fut.FuturesSettings(min_volume_usd=0, skip_core_coins=False))
    assert len(every) == 5   # BTC, PEPE, DOGE, THIN, GATEONLY: one each


# ------------------------------------------------------------------ Binance USDT-M
def _binance_handler(calls):
    def handler(req: httpx.Request):
        calls.append(req.url.path)
        if req.url.path == "/fapi/v1/exchangeInfo":
            return httpx.Response(200, json={"symbols": [
                {"symbol": "1000PEPEUSDT", "contractType": "PERPETUAL", "status": "TRADING", "quoteAsset": "USDT",
                 "baseAsset": "1000PEPE", "underlyingType": "COIN", "pricePrecision": 7,
                 "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.0000001"}]},
                {"symbol": "BTCUSDT_261225", "contractType": "CURRENT_QUARTER", "status": "TRADING", "quoteAsset": "USDT",
                 "baseAsset": "BTC", "underlyingType": "COIN", "filters": []},
                {"symbol": "DEFIUSDT", "contractType": "PERPETUAL", "status": "TRADING", "quoteAsset": "USDT",
                 "baseAsset": "DEFI", "underlyingType": "INDEX", "filters": []},
                {"symbol": "OLDUSDT", "contractType": "PERPETUAL", "status": "SETTLING", "quoteAsset": "USDT",
                 "baseAsset": "OLD", "underlyingType": "COIN", "filters": []},
                {"symbol": "ETHUSDC", "contractType": "PERPETUAL", "status": "TRADING", "quoteAsset": "USDC",
                 "baseAsset": "ETH", "underlyingType": "COIN", "filters": []}]})
        if req.url.path == "/fapi/v1/ticker/24hr":
            return httpx.Response(200, json=[{"symbol": "1000PEPEUSDT", "quoteVolume": "123456789.5"}])
        if req.url.path == "/fapi/v1/ticker/bookTicker":
            return httpx.Response(200, json=[{"symbol": "1000PEPEUSDT", "bidPrice": "0.0101", "askPrice": "0.0102"}])
        if req.url.path == "/fapi/v1/klines":
            now_ms = int(time.time() * 1000)
            hour = 3_600_000
            start = now_ms - now_ms % hour - 5 * hour
            rows = [[start + i * hour, "1", "2", "0.5", "1.5", "10", start + (i + 1) * hour - 1] for i in range(6)]
            return httpx.Response(200, json=rows, headers={"X-MBX-USED-WEIGHT-1M": "12"})
        return httpx.Response(404)
    return handler


def test_binance_contracts_candles_quote():
    calls = []
    p = mock(BinanceFuturesProvider(), _binance_handler(calls))
    cs = run(p.contracts())
    assert [c.native for c in cs] == ["1000PEPEUSDT"]
    c = cs[0]
    assert c.coin == "PEPE" and c.tick == 1e-7 and c.volume_usd == pytest.approx(123456789.5)
    inst = fut.to_instrument(c)
    assert inst.category == Category.BINANCE_FUTURES and inst.trades_24_7 and inst.is_crypto
    candles = run(p.candles(inst, "H1", 10))
    assert len(candles.df) == 5   # forming candle dropped
    q1 = run(p.quote(inst))
    q2 = run(p.quote(inst))
    assert (q1.bid, q1.ask) == (0.0101, 0.0102) and q2.bid == q1.bid
    assert calls.count("/fapi/v1/ticker/bookTicker") == 1   # bulk quotes are cached
    assert p.limiter._used >= 12                             # follows the exchange's weight header


def test_binance_geo_block_is_explained():
    p = mock(BinanceFuturesProvider(), lambda req: httpx.Response(451, json={"msg": "restricted location"}))
    with pytest.raises(DataUnavailable, match="refuses requests from your location"):
        run(p.contracts())


def test_kline_weight():
    assert [BinanceFuturesProvider.kline_weight(n) for n in (50, 301, 601, 1500)] == [1, 2, 5, 10]


# ------------------------------------------------------------------ Gate.io
def _gate_handler(req: httpx.Request):
    path = req.url.path
    if path.endswith("/futures/usdt/contracts"):
        return httpx.Response(200, json=[
            {"name": "PEPE_USDT", "type": "direct", "order_price_round": "0.00000001", "in_delisting": False, "status": "trading"},
            {"name": "DEAD_USDT", "type": "direct", "order_price_round": "0.001", "in_delisting": True},
            {"name": "NEW_USDT", "type": "direct", "order_price_round": "0.001", "status": "prelaunch"}])
    if path.endswith("/futures/usdt/tickers"):
        return httpx.Response(200, json=[{"contract": "PEPE_USDT", "volume_24h_quote": "5000000",
                                          "highest_bid": "0.00001", "lowest_ask": "0.0000101"},
                                         {"contract": "DEAD_USDT", "highest_bid": "", "lowest_ask": ""}])
    if path.endswith("/futures/usdt/candlesticks"):
        interval = req.url.params["interval"]
        step = 86400 if interval == "1d" else 3600
        now = int(time.time())
        start = now - now % step - 40 * step
        rows = [{"t": start + i * step, "o": "1", "h": "2", "l": "0.5", "c": "1.5", "v": 3, "sum": "100"} for i in range(41)]
        return httpx.Response(200, json=rows)
    return httpx.Response(404)


def test_gate_contracts_candles_quote():
    p = mock(GateFuturesProvider(), _gate_handler)
    cs = run(p.contracts())
    assert [c.native for c in cs] == ["PEPE_USDT"] and cs[0].volume_usd == 5e6 and cs[0].coin == "PEPE"
    inst = fut.to_instrument(cs[0])
    assert inst.category == Category.GATE_FUTURES
    h1 = run(p.candles(inst, "H1", 500))
    assert len(h1.df) == 40   # the forming hour (last row) is dropped
    w1 = run(p.candles(inst, "W1", 10))
    assert all(ts.weekday() == 0 for ts in w1.df.index)     # calendar weeks starting Monday
    q = run(p.quote(inst))
    assert q.bid == 0.00001 and q.ask == 0.0000101


def test_calendar_resample_drops_forming_bucket():
    idx = pd.date_range("2026-11-30", "2026-12-13", freq="D", tz="UTC")   # Mon 30 Nov .. Sun 13 Dec
    d = pd.DataFrame({"open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 1.0}, index=idx)
    w = calendar_resample(d, "W1")
    assert list(w.index.strftime("%Y-%m-%d")) == ["2026-11-30", "2026-12-07"]
    assert w["volume"].tolist() == [7.0, 7.0]
    assert list(calendar_resample(d, "MN1").index.strftime("%Y-%m")) == ["2026-11"]  # December not complete


def test_window_limiter_waits_when_budget_spent():
    async def go():
        lim = WindowLimiter(3, 0.3)
        t0 = time.monotonic()
        for _ in range(4):
            await lim.acquire(1)
        return time.monotonic() - t0
    assert run(go()) >= 0.25


# ------------------------------------------------------------------ universe, routing, alerts
def test_universe_refresh_registers_caches_and_survives_failure(tmp_path):
    sf = make_session_factory(f"sqlite:///{tmp_path}/u.db")
    b = mock(BinanceFuturesProvider(), _binance_handler([]))
    g = mock(GateFuturesProvider(), _gate_handler)
    u = fut.FuturesUniverse(sf, b, g)
    run(u.refresh(force=True))
    assert "1000PEPEUSDT" in INSTRUMENTS and "PEPE_USDT" in INSTRUMENTS   # both registered for monitoring
    assert u.scan_symbols() == ["1000PEPEUSDT"]                           # scanned once, on Binance
    s = u.summary()
    assert s["scanned_total"] == 1 and s["exchanges"][1]["listed"] == 1

    # A second process (API vs worker) loads the same list from the database without the network.
    u2 = fut.FuturesUniverse(sf, None, None)
    u2.load_cached()
    assert u2.scan_symbols() == ["1000PEPEUSDT"]

    # Exchange down: the last list is kept and the error is reported.
    u.providers["gate_futures"] = mock(GateFuturesProvider(), lambda req: httpx.Response(400, text="bad"))
    run(u.refresh(force=True))
    assert "PEPE_USDT" in [c.native for c in u.contracts["gate_futures"]]
    assert "gate_futures" in u.errors

    fut.save_settings(sf, fut.FuturesSettings(binance_enabled=False))
    assert u.scan_symbols() == ["PEPE_USDT"]


def test_market_data_never_fails_over_between_exchanges():
    md = MarketData(Settings(_env_file=None))
    inst = fut.to_instrument(C("gate_futures", "ZZTEST_USDT", "ZZTEST", 1e7))
    assert md.coverage(inst) == ["gate_futures"]
    assert all(not i.is_exchange_futures for i in core_instruments())


def test_alert_rule_categories_and_lenient_load(tmp_path):
    from app.instruments import register
    register(fut.to_instrument(C("binance_futures", "ZZALERTUSDT", "ZZALERT", 1e7)))
    rule = ar.AlertRule(categories=["binance_futures"])
    assert ar.rule_matches(rule, "ZZALERTUSDT", "Breakout and retest", "London", 85)
    assert not ar.rule_matches(rule, "EURUSD", "Breakout and retest", "London", 85)
    both = ar.AlertRule(symbols=["EURUSD"], categories=["gate_futures"])
    assert ar.rule_matches(both, "EURUSD", "x", "London", 85)
    with pytest.raises(Exception):
        ar.AlertRule(categories=["nonsense"])
    with pytest.raises(Exception):
        ar.AlertRule(symbols=["DELISTEDUSDT"])
    # A stored rule naming a coin no longer listed must not switch routing back to "send everything".
    sf = make_session_factory(f"sqlite:///{tmp_path}/a.db")
    from app.db.models import CacheEntry
    with sf() as db:
        db.merge(CacheEntry(key=ar.KEY, value={"mode": "rules", "rules": [{"symbols": ["DELISTEDUSDT"]}]},
                            updated_at=datetime.now(timezone.utc)))
        db.commit()
    loaded = ar.load(sf)
    assert loaded.mode == "rules" and loaded.rules[0].symbols == ["DELISTEDUSDT"]


def test_futures_use_crypto_score_threshold():
    from app.engine.scanner import Scanner
    inst = fut.to_instrument(C("binance_futures", "ZZSCOREUSDT", "ZZSCORE", 1e7))
    s = Settings(_env_file=None)
    sc = Scanner(s, None, None, None)
    assert sc.min_score(inst) == s.publish_min_score_crypto
