"""Commodities: registry, hours, price levels, costs, news links and the USOIL row of News Shock Retest."""
from datetime import datetime, timezone

import pytest

from app.analysis.levels import _psych_step
from app.data.news import Feed, assess_rules
from app.engine import sessions
from app.engine.backtest import SYMBOL_COSTS, BTConfig, _costs
from app.engine.setups import nsr_class, nsr_settings
from app.engine.trade_rules import TradeRules
from app.instruments import BASE_METALS, CORE_SYMBOLS, Category, get

COMMODITIES = ["USOIL", "UKOIL", "XNGUSD", "XPTUSD", "XPDUSD", "XCUUSD", "XALUSD", "XNIUSD", "XPBUSD", "XZNUSD"]


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def test_registry():
    assert [s for s in CORE_SYMBOLS if get(s).category == Category.COMMODITY] == COMMODITIES
    assert get("USOIL").contract_size == 1_000 and get("XNGUSD").contract_size == 10_000
    assert get("XCUUSD").provider_symbols == {}      # other feeds price copper per pound
    assert get("XAUUSD").category == Category.METAL
    assert set(SYMBOL_COSTS) | BASE_METALS <= set(COMMODITIES)


def test_hours():
    assert sessions.market_open(get("USOIL"), utc(2026, 12, 15, 21, 0))
    assert not sessions.market_open(get("USOIL"), utc(2026, 12, 15, 22, 30))     # 17:30 New York pause
    assert sessions.market_open(get("XCUUSD"), utc(2026, 12, 15, 10, 0))
    assert not sessions.market_open(get("XCUUSD"), utc(2026, 12, 15, 20, 0))     # LME closed
    assert not sessions.market_open(get("XCUUSD"), utc(2026, 12, 19, 10, 0))     # Saturday
    assert sessions.default_best_sessions(get("USOIL")) == ["London", "London/New York overlap"]
    assert sessions.default_best_sessions(get("XNGUSD")) == ["New York"]
    assert sessions.default_best_sessions(get("XZNUSD")) == ["London"]


@pytest.mark.parametrize("sym,price,step", [("USOIL", 65, 5), ("XNGUSD", 3.5, 0.5), ("XPTUSD", 1600, 100),
                                            ("XCUUSD", 12000, 1000)])
def test_round_number_step(sym, price, step):
    assert _psych_step(get(sym), price) == pytest.approx(step)


def test_costs():
    cfg = BTConfig(symbols=[], start=utc(2026, 1, 1), end=utc(2026, 2, 1))
    assert _costs(get("USOIL"), cfg) == (4.0, 1.0, 0.0) and _costs(get("XNGUSD"), cfg) == SYMBOL_COSTS["XNGUSD"]
    cfg.cost_overrides["XNGUSD"] = (1.0, 0.0, 0.0)
    assert _costs(get("XNGUSD"), cfg) == (1.0, 0.0, 0.0)


def test_news_shock_retest_uses_the_usoil_row():
    p, text = nsr_settings(get("USOIL"), None)
    assert (p["shock_mult"], p["retr"], p["react_w"], p["day_mask"]) == (1.75, 0.35, 1.4, 11) and "USOIL" in text
    assert nsr_class(get("USOIL")) == nsr_class(get("UKOIL")) == "OIL"


def test_news_links():
    a = assess_rules("Oil jumps as OPEC extends cuts", "", Feed("x", "http://x"))
    assert a.instrument_bias["USOIL"] == a.instrument_bias["UKOIL"] == "bullish"
    assert "USOIL" not in assess_rules("Market turmoil hits the euro", "", Feed("x", "http://x")).currencies


def test_end_of_day_rule_can_cover_commodities():
    assert TradeRules(eod_categories=["commodity"]).eod_applies(get("USOIL"))
    assert not TradeRules().eod_applies(get("USOIL"))
