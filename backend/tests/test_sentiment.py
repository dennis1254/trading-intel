"""Sentiment sources: friendly errors, User-Agent/app token, and the cached COT fallback (fixtures only)."""
from __future__ import annotations

import asyncio

import httpx

from app.data import sentiment
from app.db.models import make_session_factory

COT_ROWS = [{"market_and_exchange_names": "EURO FX - CHICAGO MERCANTILE EXCHANGE",
             "report_date_as_yyyy_mm_dd": f"2026-12-0{d}T00:00:00.000", "noncomm_positions_long_all": str(100 + d),
             "noncomm_positions_short_all": "50", "open_interest_all": "1000"} for d in (8, 1)]
REAL_CLIENT = httpx.AsyncClient


def run(monkeypatch, cot_status, sf, token=None):
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        if req.url.host == "publicreporting.cftc.gov":
            return httpx.Response(cot_status, json=COT_ROWS if cot_status == 200 else {"error": "no"})
        if req.url.host == "api.alternative.me":
            return httpx.Response(200, json={"data": [{"value": "7", "value_classification": "Extreme Fear",
                                                       "timestamp": "1765497600"}]})
        return httpx.Response(451)

    monkeypatch.setattr(sentiment.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw))
    return asyncio.run(sentiment.snapshot(sf, token)), seen


def test_cot_falls_back_to_last_good_report_with_a_friendly_message(monkeypatch, tmp_path):
    sf = make_session_factory(f"sqlite:///{tmp_path}/t.db")
    good, seen = run(monkeypatch, 200, sf, token="abc")
    cot_req = next(r for r in seen if r.url.host == "publicreporting.cftc.gov")
    assert cot_req.headers["X-App-Token"] == "abc" and cot_req.headers["User-Agent"].startswith("TradingIntelligence")
    assert good["cot"]["markets"]["EUR"]["net_speculative"] == 58 and "cot" not in good["errors"]

    bad, _ = run(monkeypatch, 403, sf)
    assert bad["cot"]["stale"] and bad["cot"]["markets"]["EUR"]["report_date"] == "2026-12-08"
    assert bad["errors"]["cot"].startswith("CFTC COT refused the request from this network (HTTP 403)")
    assert "CFTC_APP_TOKEN" in bad["errors"]["cot"] and "publicreporting" not in bad["errors"]["cot"]
    assert bad["crypto_fear_greed"]["value"] == 7


def test_cot_without_cache_reports_error_only(monkeypatch, tmp_path):
    res, seen = run(monkeypatch, 403, make_session_factory(f"sqlite:///{tmp_path}/t.db"))
    assert "cot" not in res and "403" in res["errors"]["cot"]
    assert "X-App-Token" not in next(r for r in seen if r.url.host == "publicreporting.cftc.gov").headers
