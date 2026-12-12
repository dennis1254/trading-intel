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


async def cot(client: httpx.AsyncClient, weeks: int = 12) -> dict:
    names = ", ".join(f"'{n}'" for n in COT_MARKETS.values())
    r = await client.get(COT_URL, params={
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


async def snapshot() -> dict:
    """Collect all sentiment sources; each failure is reported, not hidden."""
    res: dict = {"fetched_at": datetime.now(timezone.utc).isoformat(), "errors": {}}
    async with httpx.AsyncClient(timeout=20) as c:
        for key, fn in (("cot", cot), ("crypto_fear_greed", fear_greed), ("funding", funding)):
            try:
                res[key] = await fn(c)
            except Exception as exc:
                res["errors"][key] = f"{type(exc).__name__}: {str(exc)[:150]}"
                log.warning("sentiment %s failed: %s", key, exc)
    return res
