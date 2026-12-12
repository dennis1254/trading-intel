"""Market sentiment and positioning data from free, official or public sources.

* CFTC Commitments of Traders (legacy futures-only report, Socrata API): large
  speculator (non-commercial) net positioning for currency, metal and bitcoin futures.
  Weekly, as of Tuesday, published Friday: positioning context, not a timing signal.
* Crypto Fear & Greed Index (alternative.me): daily 0-100 sentiment for crypto.
* Binance USD-M futures funding rate and open interest. Binance restricts this API in
  some jurisdictions; a restricted response is reported, never worked around.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

import httpx

log = logging.getLogger(__name__)
UA = "TradingIntelligence/0.3 (market sentiment reader)"

COT_URL = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"
COT_MARKETS = {
    "EUR": "EURO FX - CHICAGO MERCANTILE EXCHANGE",
    "GBP": "BRITISH POUND - CHICAGO MERCANTILE EXCHANGE",
    "JPY": "JAPANESE YEN - CHICAGO MERCANTILE EXCHANGE",
    "CHF": "SWISS FRANC - CHICAGO MERCANTILE EXCHANGE",
    "CAD": "CANADIAN DOLLAR - CHICAGO MERCANTILE EXCHANGE",
    "AUD": "AUSTRALIAN DOLLAR - CHICAGO MERCANTILE EXCHANGE",
    "NZD": "NZ DOLLAR - CHICAGO MERCANTILE EXCHANGE",
    "MXN": "MEXICAN PESO - CHICAGO MERCANTILE EXCHANGE",
    "ZAR": "SO AFRICAN RAND - CHICAGO MERCANTILE EXCHANGE",
    "XAU": "GOLD - COMMODITY EXCHANGE INC.",
    "XAG": "SILVER - COMMODITY EXCHANGE INC.",
    "BTC": "BITCOIN - CHICAGO MERCANTILE EXCHANGE",
}


async def cot(client: httpx.AsyncClient, weeks: int = 12, app_token: str | None = None) -> dict:
    names = ", ".join(f"'{n}'" for n in COT_MARKETS.values())
    headers = {"Accept": "application/json"}
    if app_token:
        headers["X-App-Token"] = app_token     # free Socrata app token: higher limits, fewer refusals
    r = await client.get(COT_URL, headers=headers, params={
        "$select": "market_and_exchange_names,report_date_as_yyyy_mm_dd,noncomm_positions_long_all,"
                   "noncomm_positions_short_all,open_interest_all",
        "$where": f"market_and_exchange_names in ({names})",
        "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": len(COT_MARKETS) * weeks})
    r.raise_for_status()
    by_name: dict[str, list[dict]] = {}
    for row in r.json():
        by_name.setdefault(row["market_and_exchange_names"], []).append(row)
    out = {}
    for ccy, name in COT_MARKETS.items():
        rows = by_name.get(name, [])
        if not rows:
            continue
        nets = [int(float(x["noncomm_positions_long_all"])) - int(float(x["noncomm_positions_short_all"])) for x in rows]
        oi = float(rows[0].get("open_interest_all") or 0)
        lo, hi = min(nets), max(nets)
        out[ccy] = {
            "report_date": rows[0]["report_date_as_yyyy_mm_dd"][:10],
            "net_speculative": nets[0],
            "change_1w": nets[0] - nets[1] if len(nets) > 1 else None,
            "net_pct_open_interest": round(nets[0] / oi * 100, 1) if oi else None,
            # Where this week's net sits in the lookback range: 0 = most short, 100 = most long.
            "range_position": round((nets[0] - lo) / (hi - lo) * 100) if hi > lo else 50,
        }
    return {"source": "CFTC Commitments of Traders (legacy, futures only)", "weeks": weeks, "markets": out}


async def fear_greed(client: httpx.AsyncClient) -> dict:
    r = await client.get("https://api.alternative.me/fng/", params={"limit": 8})
    r.raise_for_status()
    data = r.json().get("data", [])
    if not data:
        return {}
    return {"source": "alternative.me Crypto Fear & Greed Index", "value": int(data[0]["value"]),
            "classification": data[0]["value_classification"],
            "as_of": datetime.fromtimestamp(int(data[0]["timestamp"]), timezone.utc).isoformat(),
            "week_ago": int(data[-1]["value"]) if len(data) > 7 else None}


async def funding(client: httpx.AsyncClient, symbols=("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT")) -> dict:
    out = {}
    for s in symbols:
        r = await client.get("https://fapi.binance.com/fapi/v1/premiumIndex", params={"symbol": s})
        if r.status_code == 451:
            return {"error": "Binance futures data is restricted from this server's location."}
        r.raise_for_status()
        d = r.json()
        oi = await client.get("https://fapi.binance.com/fapi/v1/openInterest", params={"symbol": s})
        out[s] = {"funding_rate_pct": round(float(d["lastFundingRate"]) * 100, 4),
                  "mark_price": float(d["markPrice"]),
                  "open_interest": float(oi.json()["openInterest"]) if oi.status_code == 200 else None}
    return {"source": "Binance USD-M futures", "symbols": out}


NAMES = {"cot": "CFTC COT", "crypto_fear_greed": "Crypto Fear & Greed", "funding": "Binance funding"}


def friendly_error(key: str, exc: Exception) -> str:
    """A short message a trader can act on, instead of an HTTP library dump."""
    name = NAMES.get(key, key)
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 403:
            hint = (" Add a free CFTC_APP_TOKEN in backend/.env (see docs/PROVIDERS.md); it is retried hourly."
                    if key == "cot" else " It is retried hourly.")
            return f"{name} refused the request from this network (HTTP 403).{hint}"
        if code == 429:
            return f"{name} is rate-limiting requests (HTTP 429). It is retried hourly."
        return f"{name} returned HTTP {code}. It is retried hourly."
    if isinstance(exc, httpx.TimeoutException):
        return f"{name} did not answer in time. It is retried hourly."
    if isinstance(exc, httpx.TransportError):
        return f"{name} could not be reached (network error). It is retried hourly."
    return f"{name} failed: {type(exc).__name__}."


def _cache_get(session_factory, key: str):
    if session_factory is None:
        return None
    from ..db.models import CacheEntry
    with session_factory() as db:
        row = db.get(CacheEntry, key)
        return (row.value, row.updated_at) if row else None


def _cache_put(session_factory, key: str, value: dict) -> None:
    if session_factory is None:
        return
    from ..db.models import CacheEntry
    with session_factory() as db:
        db.merge(CacheEntry(key=key, value=value, updated_at=datetime.now(timezone.utc)))
        db.commit()


async def snapshot(session_factory=None, cftc_app_token: str | None = None) -> dict:
    """Collect all sentiment sources; each failure is reported, not hidden.

    COT is weekly, so when the CFTC cannot be reached the last report fetched successfully is
    shown instead, clearly marked with its report date."""
    res: dict = {"fetched_at": datetime.now(timezone.utc).isoformat(), "errors": {}}
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": UA}) as c:
        jobs = (("cot", lambda: cot(c, app_token=cftc_app_token)), ("crypto_fear_greed", lambda: fear_greed(c)),
                ("funding", lambda: funding(c)))
        for key, fn in jobs:
            try:
                res[key] = await fn()
                if key == "cot" and res[key].get("markets"):
                    _cache_put(session_factory, "sentiment.cot", res[key])
            except Exception as exc:
                res["errors"][key] = friendly_error(key, exc)
                log.warning("sentiment %s failed: %s", key, exc)
                if key == "cot":
                    cached = _cache_get(session_factory, "sentiment.cot")
                    if cached:
                        res["cot"] = {**cached[0], "stale": True, "cached_at": cached[1].isoformat()}
    return res
