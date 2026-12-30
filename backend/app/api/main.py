"""REST API (FastAPI). Read endpoints for the dashboard; write endpoints require X-API-Token."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import delete, desc, or_, select, update

import asyncio
import dataclasses
import logging

from ..db.models import BacktestRun, BestSessionOverride, BuiltinSettings, CacheEntry, CustomStrategyRow, ExecutedTrade, StrategyToggle, InstrumentSnapshot, LearnedRule, ManualTrade, Notification, ScanRun, Signal
from ..config import get_settings
from ..engine import adaptive
from ..engine import auto_backtest as auto_bt
from ..engine import backtest as bt
from ..engine.exits import ExitSettings
from ..engine import insights
from ..engine import manual, manual_strategy
from ..engine import risk as risk_mod
from ..engine import sessions
from ..engine import strategies as strat
from ..engine import trade_rules
from ..engine.scanner import risk_config
from ..instruments import BASE_METALS, CORE_SYMBOLS, INSTRUMENTS, get as get_inst
from ..runtime import Runtime

rt: Runtime | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global rt
    rt = Runtime()
    _mark_interrupted_backtests()
    refresh = asyncio.create_task(_refresh_futures())   # contract lists for the futures scanner, in the background
    yield
    refresh.cancel()
    bt.shutdown_pool()
    await rt.aclose()


app = FastAPI(title="Trading Intelligence Platform", version="0.2.0", lifespan=lifespan)


@app.middleware("http")
async def _errors_as_json(request, call_next):
    """Turn unexpected errors into JSON *inside* the CORS layer.

    Starlette's default 500 page is produced outside CORSMiddleware, so the browser sees a
    missing CORS header and reports only "Failed to fetch", hiding the real error.
    """
    try:
        return await call_next(request)
    except Exception as exc:
        logging.getLogger(__name__).exception("unhandled error on %s", request.url.path)
        return JSONResponse({"detail": f"{type(exc).__name__}: {str(exc)[:300]}"}, status_code=500)


app.add_middleware(CORSMiddleware, allow_origins=get_settings().cors_origins, allow_methods=["GET", "POST", "PUT", "DELETE"],
                   allow_headers=["X-API-Token", "Content-Type"])
STATIC = Path(__file__).resolve().parent.parent / "static"


async def _refresh_futures():
    try:
        await rt.futures.refresh()
    except asyncio.CancelledError:
        raise
    except Exception:
        logging.getLogger(__name__).exception("futures universe refresh failed")


def require_token(x_api_token: str | None = Header(default=None)):
    expected = rt.settings.api_token
    if not expected:
        raise HTTPException(503, "API_TOKEN not configured; write endpoints disabled")
    if x_api_token != expected:
        raise HTTPException(401, "invalid token")


def _latest_run(db) -> ScanRun | None:
    return db.scalars(select(ScanRun).where(ScanRun.finished_at.is_not(None))
                      .order_by(desc(ScanRun.finished_at)).limit(1)).first()


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/api/status")
def status():
    now = datetime.now(timezone.utc)
    with rt.sf() as db:
        run = _latest_run(db)
    coverage = {s: rt.md.coverage(i) for s, i in INSTRUMENTS.items() if not i.is_exchange_futures}
    return {
        "now_wat": now.astimezone(sessions.WAT).isoformat(),
        "providers_configured": list(rt.md.providers),
        "simulated_data_enabled": rt.settings.allow_simulated_data,
        "instruments_without_provider": [s for s, c in coverage.items() if not c],
        "telegram_enabled": rt.notifier.telegram_enabled,
        "ai_enabled": rt.ai is not None,
        "calendar_error": rt.calendar.error,
        "futures": [{k: e[k] for k in ("name", "enabled", "listed", "scanned", "error")}
                    for e in rt.futures.summary()["exchanges"]],
        "last_scan": None if run is None else {
            "cycle_key": run.cycle_key, "finished_at": run.finished_at, "status": run.status,
            "scanned": run.instruments_scanned, "failed": run.instruments_failed, "published": run.published,
            "simulated": run.simulated, "message": run.message},
    }


@app.get("/api/sessions")
def get_sessions():
    now = datetime.now(timezone.utc)
    return {"now_wat": now.astimezone(sessions.WAT).strftime("%a %d %b %H:%M WAT"),
            "fx_market_open": sessions.fx_market_open(now), "active": sessions.active_sessions(now),
            "schedule_wat": sessions.schedule_wat(now)}


@app.get("/api/scan/latest")
def latest_scan():
    with rt.sf() as db:
        run = _latest_run(db)
        if run is None:
            return {"message": "No scan has completed yet."}
        sigs = db.scalars(select(Signal).where(Signal.scan_id == run.id)).all()
        return {"cycle_key": run.cycle_key, "finished_at": run.finished_at, "status": run.status,
                "simulated": run.simulated, "sessions": run.sessions,
                "message": run.message, "top_opportunities": run.top_opportunities,
                "published": [s.payload | {"id": s.id, "status": s.status} for s in sigs]}


@app.get("/api/scanner")
def scanner_table(category: str | None = None, q: str | None = None):
    with rt.sf() as db:
        run = _latest_run(db)
        if run is None:
            return []
        stmt = select(InstrumentSnapshot).where(InstrumentSnapshot.scan_id == run.id)
        if category:
            stmt = stmt.where(InstrumentSnapshot.category == category)
        rows = db.scalars(stmt).all()
    out = []
    for r in rows:
        if q and q.upper() not in r.symbol:
            continue
        row = r.analysis.get("row", {}) if r.analysis else {}
        out.append({"symbol": r.symbol, "category": r.category, "price": r.price, "direction": r.direction,
                    "trend_strength": r.trend_strength, "change_pct_24h": r.change_pct_24h,
                    "volatility_pct": r.volatility, "strength_diff": r.strength_diff,
                    "opportunity_score": r.opportunity_score, "tags": r.tags, "data_status": r.data_status,
                    "best_sessions": row.get("best_sessions"), "spread_pips": row.get("spread_pips"),
                    "simulated": row.get("simulated", False)})
    return sorted(out, key=lambda x: -(x["opportunity_score"] or -1))


@app.get("/api/instruments/{symbol}")
def instrument(symbol: str):
    inst = get_inst(symbol)
    with rt.sf() as db:
        snap = db.scalars(select(InstrumentSnapshot).where(InstrumentSnapshot.symbol == inst.symbol)
                          .order_by(desc(InstrumentSnapshot.id)).limit(1)).first()
        sigs = db.scalars(select(Signal).where(Signal.symbol == inst.symbol)
                          .order_by(desc(Signal.created_at)).limit(10)).all()
    tv_prefix = {"oanda": "OANDA"}.get((rt.md.coverage(inst) or [""])[0], "OANDA")
    if inst.is_exchange_futures:   # TradingView perpetual tickers: BINANCE:BTCUSDT.P, GATEIO:BTCUSDT.P
        ex = "BINANCE" if "binance_futures" in inst.provider_symbols else "GATEIO"
        tv = f"{ex}:{next(iter(inst.provider_symbols.values())).replace('_', '')}.P"
    elif inst.symbol in BASE_METALS:   # no TradingView symbol mapped that is priced per tonne like the broker
        tv = None
    else:
        tv = (f"{'BINANCE' if inst.trades_24_7 else tv_prefix}:"
              f"{inst.provider_symbols.get('binance', inst.provider_symbols.get('oanda', inst.symbol)).replace('_', '')}")
    return {"symbol": inst.symbol, "category": inst.category.value,
            "tradingview_symbol": tv,
            "providers": rt.md.coverage(inst), "snapshot": None if snap is None else
            {"price": snap.price, "data_status": snap.data_status, "analysis": snap.analysis},
            "signals": [{"id": s.id, "created_at": s.created_at, "direction": s.direction, "score": s.score,
                         "status": s.status, "setup_type": s.setup_type} for s in sigs]}


@app.get("/api/strength")
def currency_strength():
    with rt.sf() as db:
        run = _latest_run(db)
    return run.strength if run else {}


@app.get("/api/signals")
def signals(status: str | None = None, symbol: str | None = None, direction: str | None = None,
            category: str | None = None, min_score: float = 0, min_rr: float = 0,
            days: int = Query(30, le=365), include_simulated: bool = False):
    since = datetime.now(timezone.utc) - timedelta(days=days)
    with rt.sf() as db:
        stmt = select(Signal).where(Signal.created_at >= since, Signal.score >= min_score)
        if status:
            stmt = stmt.where(Signal.status == status)
        if symbol:
            stmt = stmt.where(Signal.symbol == symbol.upper())
        if direction:
            stmt = stmt.where(Signal.direction == direction.upper())
        if category:
            stmt = stmt.where(Signal.category == category)
        if not include_simulated:
            stmt = stmt.where(Signal.simulated.is_(False))
        rows = db.scalars(stmt.order_by(desc(Signal.created_at))).all()
    return [{"id": s.id, "created_at": s.created_at, "symbol": s.symbol, "direction": s.direction,
             "setup_type": s.setup_type, "entry": s.entry, "stop": s.stop, "tp": [s.tp1, s.tp2, s.tp3],
             "rr": s.rr, "score": s.score, "classification": s.classification, "session": s.session,
             "status": s.status, "outcome_r": s.outcome_r, "mfe": s.mfe, "mae": s.mae,
             "expires_at": s.expires_at, "simulated": s.simulated}
            for s in rows if not s.rr or s.rr[0] >= min_rr]


@app.get("/api/signals/{signal_id}")
def signal_detail(signal_id: int):
    with rt.sf() as db:
        s = db.get(Signal, signal_id)
        if not s:
            raise HTTPException(404)
        done = insights.from_signal(s)
        why = None
        if done:
            rows = db.scalars(select(Signal).where(Signal.simulated.is_(s.simulated), Signal.outcome_r.is_not(None))).all()
            why = insights.explain(done, peers=[insights.from_signal(x) for x in rows])
        return {"id": s.id, "status": s.status, "payload": s.payload, "outcome_r": s.outcome_r, "why": why,
                "outcome_pnl": s.outcome_pnl, "outcome_reason": s.outcome_reason, "mfe": s.mfe, "mae": s.mae,
                "events": [{"at": e.at, "kind": e.kind, "price": e.price, "note": e.note} for e in s.events]}


def _aware(d: datetime | None) -> datetime | None:
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


def _r_group(items: list[dict], key) -> dict:
    """Per-key results in R: n, wins, losses, win_rate, r (total), avg_r, profit_factor (and pnl if present)."""
    g: dict = {}
    for t in items:
        g.setdefault(key(t), []).append(t)
    out = {}
    for k, v in sorted(g.items(), key=lambda kv: (-len(kv[1]), str(kv[0]))):
        rs = [t["r"] for t in v]
        w, lo = [x for x in rs if x > 0], [x for x in rs if x < 0]
        d = {"n": len(v), "wins": len(w), "losses": len(lo), "win_rate": round(len(w) / len(v), 3),
             "r": round(sum(rs), 2), "avg_r": round(sum(rs) / len(v), 2),
             "profit_factor": round(sum(w) / -sum(lo), 2) if lo else None}
        if any(t.get("pnl") is not None for t in v):
            d["pnl"] = round(sum(t.get("pnl") or 0 for t in v), 2)
        out[k] = d
    return out


def _r_summary(closed: list[dict]) -> dict:
    rs = [t["r"] for t in closed]
    w, lo = [x for x in rs if x > 0], [x for x in rs if x < 0]
    eq, peak, mdd = 0.0, 0.0, 0.0
    for t in sorted(closed, key=lambda x: x["when"]):
        eq += t["r"]
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    return {"closed": len(closed), "wins": len(w), "losses": len(lo),
            "win_rate": round(len(w) / len(closed), 3) if closed else None,
            "profit_factor": round(sum(w) / -sum(lo), 2) if lo else None,
            "expectancy_r": round(sum(rs) / len(closed), 3) if closed else None,
            "total_r": round(sum(rs), 2) if closed else None, "max_drawdown_r": round(mdd, 2)}


CATEGORY_ORDER = ["major", "minor", "exotic", "metal", "commodity", "index", "crypto", "binance_futures", "gate_futures", "other"]


def _category(symbol: str, fallback: str | None = None) -> str:
    inst = INSTRUMENTS.get(symbol.upper())
    return inst.category.value if inst else (fallback or "other")


def _options(items: list[dict]) -> dict:
    """Filter choices: strategies, pairs, categories present, and which category each pair is in."""
    cats = {t["symbol"]: t["category"] for t in items}
    return {"strategies": sorted({t["strategy"] for t in items}), "symbols": sorted(cats),
            "categories": sorted(set(cats.values()), key=lambda c: (CATEGORY_ORDER + [c]).index(c)),
            "symbol_category": cats}


def _perf_filter(strategy: str | None, symbol: str | None, days: int, category: str | None = None):
    cutoff = datetime.now(timezone.utc) - timedelta(days=days) if days else None

    def keep(t: dict) -> bool:
        if strategy and t["strategy"] != strategy:
            return False
        if category and t["category"] != category:
            return False
        if symbol and t["symbol"] != symbol.upper():
            return False
        return not (cutoff and t["when"] < cutoff)
    return keep


@app.get("/api/journal/stats")
def journal_stats(strategy: str | None = None, symbol: str | None = None, category: str | None = None,
                  days: int = Query(0, ge=0, le=3650)):
    """Theoretical signal performance (hypothetical, not executed trades), filterable by strategy (setup type),
    pair and period (by signal time), with breakdowns by instrument, strategy, strategy x pair, session and score."""
    with rt.sf() as db:
        rows = db.scalars(select(Signal).where(Signal.simulated.is_(False))).all()
    sigs = [{"symbol": s.symbol, "category": _category(s.symbol, s.category), "strategy": s.setup_type, "session": s.session, "score": s.score,
             "when": _aware(s.created_at), "closed_at": _aware(s.closed_at), "triggered": s.triggered_at is not None,
             "r": s.outcome_r} for s in rows]
    options = _options(sigs)
    keep = _perf_filter(strategy, symbol, days, category)
    match = [t for t in sigs if keep(t)]
    closed = [t | {"when": t["closed_at"] or t["when"]} for t in match if t["r"] is not None]
    return {
        "label": "Theoretical signal performance (hypothetical; not executed trading results)",
        "filters": {"strategy": strategy, "symbol": symbol.upper() if symbol else None, "category": category, "days": days},
        "options": options,
        "total_signals": len(match), "triggered": sum(1 for t in match if t["triggered"]), **_r_summary(closed),
        "by_instrument": _r_group(closed, lambda t: t["symbol"]),
        "by_category": _r_group(closed, lambda t: t["category"]),
        "by_setup": _r_group(closed, lambda t: t["strategy"]),
        "by_strategy_symbol": _r_group(closed, lambda t: f"{t['strategy']} · {t['symbol']}"),
        "by_session": _r_group(closed, lambda t: t["session"]),
        "by_score_band": _r_group(closed, lambda t: "90+" if t["score"] >= 90 else "80-89" if t["score"] >= 80
                                   else "75-79" if t["score"] >= 75 else "below 75"),
    }


@app.get("/api/calendar")
async def calendar(hours: int = 48):
    now = datetime.now(timezone.utc)
    fetched = rt.calendar.fetched_at
    if rt.settings.calendar_provider and (fetched is None or (now - fetched).total_seconds() > 3600):
        await rt.calendar.refresh()
    return {"source": "Fair Economy weekly calendar", "error": rt.calendar.error,
            "events": [e.to_dict() for e in rt.calendar.upcoming(now, hours)]}


@app.get("/api/notifications")
def notifications(limit: int = 50):
    with rt.sf() as db:
        rows = db.scalars(select(Notification).where(Notification.channel == "inapp")
                          .order_by(desc(Notification.sent_at)).limit(limit)).all()
    return [{"id": n.id, "signal_id": n.signal_id, "kind": n.kind, "sent_at": n.sent_at, "body": n.body}
            for n in rows]


class SizeRequest(BaseModel):
    symbol: str
    entry: float
    stop: float
    targets: list[float] = []
    account_balance: float | None = None
    risk_per_trade_pct: float | None = None


@app.post("/api/risk/position-size")
def position_size(req: SizeRequest):
    inst = get_inst(req.symbol)
    overrides = {k: v for k, v in {"account_balance": req.account_balance,
                                   "risk_per_trade_pct": req.risk_per_trade_pct}.items() if v is not None}
    cfg = risk_config(rt.settings, overrides)
    with rt.sf() as db:
        run = _latest_run(db)
        snaps = db.scalars(select(InstrumentSnapshot).where(InstrumentSnapshot.scan_id == run.id)).all() if run else []
    prices = {s.symbol: s.price for s in snaps if s.price}
    try:
        return risk_mod.position_plan(inst, req.entry, req.stop, req.targets, cfg, prices).to_dict()
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.post("/api/scan", dependencies=[Depends(require_token)])
async def manual_scan(symbols: list[str] | None = None):
    return await rt.scanner.run(datetime.now(timezone.utc), force=True, symbols=symbols)


@app.post("/api/monitor", dependencies=[Depends(require_token)])
async def manual_monitor():
    return await rt.monitor()


@app.post("/api/notify/test", dependencies=[Depends(require_token)])
async def test_notification():
    if not rt.notifier.telegram_enabled:
        raise HTTPException(400, "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set")
    try:
        await rt.notifier.send_telegram("Trading Intelligence Platform: Telegram connection test (no signal).")
    except Exception as exc:
        raise HTTPException(502, f"Telegram refused or could not be reached: {exc}")
    return {"sent": True}


# ------------------------------------------------------------------ executed-trade journal
class ExecutedIn(BaseModel):
    symbol: str
    direction: str
    opened_at: datetime
    entry: float
    stop: float
    lots: float
    signal_id: int | None = None
    closed_at: datetime | None = None
    exit_price: float | None = None
    pnl: float | None = None          # account-currency P&L as reported by the broker
    notes: str | None = None


def _exec_r(t: ExecutedTrade) -> float | None:
    if t.exit_price is None or t.entry == t.stop:
        return None
    sign = 1 if t.direction == "BUY" else -1
    return round(sign * (t.exit_price - t.entry) / abs(t.entry - t.stop), 2)


@app.post("/api/journal/executed", dependencies=[Depends(require_token)])
def add_executed(t: ExecutedIn):
    get_inst(t.symbol)
    if t.direction.upper() not in ("BUY", "SELL"):
        raise HTTPException(422, "direction must be BUY or SELL")
    with rt.sf() as db:
        row = ExecutedTrade(**(t.model_dump() | {"symbol": t.symbol.upper(), "direction": t.direction.upper()}))
        db.add(row)
        db.commit()
        return {"id": row.id}


@app.get("/api/journal/executed")
def list_executed(strategy: str | None = None, symbol: str | None = None, category: str | None = None,
                  days: int = Query(0, ge=0, le=3650)):
    """Trades the user actually took (entered by hand, or journaled by auto-trading). Separate from theoretical
    signal results. Filterable by strategy (the linked signal's setup type), pair and period (by open time)."""
    with rt.sf() as db:
        rows = db.execute(select(ExecutedTrade, Signal.setup_type).outerjoin(Signal, ExecutedTrade.signal_id == Signal.id)
                          .order_by(desc(ExecutedTrade.opened_at))).all()
    every = [{"id": t.id, "signal_id": t.signal_id, "symbol": t.symbol, "category": _category(t.symbol),
              "direction": t.direction,
              "strategy": setup or "No signal linked", "when": _aware(t.opened_at),
              "opened_at": t.opened_at, "closed_at": t.closed_at, "entry": t.entry, "stop": t.stop,
              "lots": t.lots, "exit_price": t.exit_price, "pnl": t.pnl, "r": _exec_r(t), "notes": t.notes}
             for t, setup in rows]
    options = _options(every)
    trades = [t for t in every if _perf_filter(strategy, symbol, days, category)(t)]
    closed = [t for t in trades if t["r"] is not None]
    summary = _r_summary(closed)
    for t in trades:
        t.pop("when")
    return {"label": "Executed trades (entered manually from your broker)", "trades": trades, "options": options,
            "filters": {"strategy": strategy, "symbol": symbol.upper() if symbol else None, "category": category,
                        "days": days},
            **summary, "total_pnl": round(sum(t["pnl"] or 0 for t in trades), 2),
            "by_strategy": _r_group(closed, lambda t: t["strategy"]),
            "by_instrument": _r_group(closed, lambda t: t["symbol"]),
            "by_category": _r_group(closed, lambda t: t["category"]),
            "by_strategy_symbol": _r_group(closed, lambda t: f"{t['strategy']} · {t['symbol']}")}


# ------------------------------------------------------------------ news & sentiment
@app.get("/api/news")
async def news(hours: int = Query(24, le=24 * 14), symbol: str | None = None, currency: str | None = None,
         min_impact: str | None = None, limit: int = Query(100, le=500)):
    last = rt.news.last_refresh
    if last is None or (datetime.now(timezone.utc) - last).total_seconds() > 900:
        # Serve what is stored now; the worker also refreshes every 15 minutes.
        _background(rt.news.refresh())
    rows = rt.news.recent(hours=hours, symbol=symbol.upper() if symbol else None, limit=500)
    order = {"low": 0, "medium": 1, "high": 2}
    out = []
    for r in rows:
        a = r.analysis or {}
        if currency and currency.upper() not in (r.currencies or []):
            continue
        if min_impact and order.get(a.get("impact"), 0) < order.get(min_impact, 0):
            continue
        out.append({"id": r.id, "source": r.source, "title": r.title, "url": r.url, "published_at": r.published_at,
                    "summary": r.summary, "currencies": r.currencies, "instruments": r.instruments,
                    "topics": r.topics, "impact": a.get("impact"), "horizon": a.get("horizon"),
                    "confirmed": a.get("confirmed"), "official": a.get("official"),
                    "currency_bias": a.get("currency_bias"), "instrument_bias": a.get("instrument_bias"),
                    "explanation": a.get("explanation"), "analysed_by": r.analysed_by})
    return {"feed_errors": rt.news.errors, "items": out[:limit], "refreshing": rt.news._lock.locked(),
            "note": "Bias from keyword rules unless analysed_by names a Claude model. Rules are coarse."}


@app.get("/api/sentiment")
async def market_sentiment():
    return await rt.get_sentiment()


# ------------------------------------------------------------------ auto-execution
from .. import execution as ex_mod  # noqa: E402


def _parts(db) -> dict[int, dict]:
    """The TP1 part of every split auto-trade, by trade id."""
    from ..db.models import AutoTradePart
    return {p.trade_id: {c: getattr(p, c) for c in ("tp", "signal_tp", "limit_tp", "volume", "closed_at", "exit_price", "profit")}
            for p in db.scalars(select(AutoTradePart))}


def _trade_out(t, parts: dict[int, dict] | None = None) -> dict:
    return {"tp1_part": (parts or {}).get(t.id)} | {c: getattr(t, c) for c in ("id", "signal_id", "symbol", "direction", "kind", "account", "status",
                                       "entry", "stop", "current_stop", "tp", "volume", "risk_money", "created_at",
                                       "opened_at", "breakeven_at", "closed_at", "exit_price", "profit",
                                       "close_reason", "error", "position_ticket", "order_ticket")}


@app.get("/api/exec")
async def exec_status():
    from ..db.models import AutoTrade, ExecLog
    ex = rt.executor
    cfg = ex.settings()
    with rt.sf() as db:
        st = ex.state(db)
        state = {"killed": st.killed, "killed_at": st.killed_at, "live_armed": st.live_armed,
                 "live_armed_at": st.live_armed_at}
        parts = _parts(db)
        trades = [_trade_out(t, parts) for t in db.scalars(select(AutoTrade).order_by(AutoTrade.id.desc()).limit(50)).all()]
        logs = [{"at": l.at, "action": l.action, "ok": l.ok, "symbol": l.symbol, "message": l.message,
                 "signal_id": l.signal_id, "trade_id": l.trade_id}
                for l in db.scalars(select(ExecLog).order_by(ExecLog.id.desc()).limit(100)).all()]
        db.commit()
    account, bridge_error = None, None
    if rt.trader.configured:
        try:
            account = await rt.trader.account()
        except ex_mod.BridgeError as exc:
            bridge_error = str(exc)
    else:
        bridge_error = "MT5 bridge not configured (MT5_BRIDGE_URL in backend/.env)"
    return {"settings": cfg.model_dump(), "state": state, "account": account, "bridge_error": bridge_error,
            "trades": trades, "log": logs, "live_confirmation": ex_mod.LIVE_CONFIRMATION,
            "symbol_options": _exec_symbol_options(), "eligible_pairs": _eligible_pairs(cfg), "strategy_options": _exec_strategy_options(),
            "publish_min_score": {"default": rt.settings.publish_min_score, "crypto": rt.settings.publish_min_score_crypto},
            "trading_hours": _exec_trading_hours(cfg, ex)}


class Tp1In(BaseModel):
    use: str = Field(pattern="^(signal|limit)$")


@app.post("/api/exec/trades/{trade_id}/tp1", dependencies=[Depends(require_token)])
async def exec_set_tp1(trade_id: int, body: Tp1In):
    """On an open trade whose TP1 was limited, switch the TP1 part to the signal's own TP1, or back to the limit."""
    try:
        return {"trade_id": trade_id, "tp": await rt.executor.set_tp1(trade_id, body.use)}
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except (ValueError, ex_mod.BridgeError) as exc:
        raise HTTPException(409, str(exc))


def _exec_strategy_options() -> list[dict]:
    """Every strategy auto-trading can be limited to; `enabled` = switched on for signals on the Strategies page."""
    with rt.sf() as db:
        toggles = {t.key: t.enabled for t in db.scalars(select(StrategyToggle)).all()}
        customs = db.scalars(select(CustomStrategyRow).order_by(CustomStrategyRow.name)).all()
        out = [{"key": k, "name": v["name"], "custom": False, "enabled": strat.builtin_enabled(k, toggles)}
               for k, v in strat.BUILTIN.items()]
        out += [{"key": strat.CUSTOM_PREFIX + r.name, "name": f"Custom: {r.name}", "custom": True, "enabled": r.enabled}
                for r in customs]
        db.commit()
    return out


def _exec_trading_hours(cfg, ex) -> dict:
    """Whether new orders are allowed right now, and today's session times in the executor's zone."""
    from ..engine.sessions import BEST_SESSION_CHOICES, SESSIONS, _window, active_sessions
    now = datetime.now(timezone.utc)
    blocked = cfg.time_block(now, ex.tz)
    sched = []
    for sd in SESSIONS:
        s, e = _window(sd, now)
        sched.append({"session": sd.name, "start": s.astimezone(ex.tz).strftime("%H:%M"),
                      "end": e.astimezone(ex.tz).strftime("%H:%M")})
    return {"open": blocked is None, "reason": blocked, "now": now.astimezone(ex.tz).strftime("%a %H:%M"),
            "tz": str(ex.tz), "active_sessions": active_sessions(now), "session_choices": list(BEST_SESSION_CHOICES),
            "schedule": sched}


HISTORY_STATUSES = ("closed", "rejected", "cancelled", "expired")


def _trade_r(t: dict) -> float | None:
    """Result of a closed trade in R: profit / money risked, else from prices."""
    if t["status"] != "closed":
        return None
    if t.get("profit") is not None and t.get("risk_money"):
        return round(t["profit"] / t["risk_money"], 2)
    if t.get("exit_price") is not None and t["entry"] != t["stop"]:
        sign = 1 if t["direction"] == "BUY" else -1
        return round(sign * (t["exit_price"] - t["entry"]) / abs(t["entry"] - t["stop"]), 2)
    return None


def trade_stats(trades: list[dict]) -> dict:
    """Totals for auto-traded orders: closed trades give the results, refused/expired orders are counted."""
    closed = [t for t in trades if t["status"] == "closed"]
    pl = [t["profit"] or 0.0 for t in closed]
    wins = [x for x in pl if x > 0]
    losses = [x for x in pl if x < 0]
    rs = [t["r"] for t in closed if t.get("r") is not None]
    eq, peak, dd = 0.0, 0.0, 0.0
    for t in sorted(closed, key=lambda x: x.get("closed_at") or x["created_at"]):
        eq += t["profit"] or 0.0
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {"orders": len(trades), "closed": len(closed), "not_filled": len(trades) - len(closed),
            "wins": len(wins), "losses": len(losses),
            "win_rate": round(len(wins) / len(closed), 3) if closed else None,
            "net_profit": round(sum(pl), 2), "avg_profit": round(sum(pl) / len(closed), 2) if closed else None,
            "best": round(max(pl), 2) if pl else None, "worst": round(min(pl), 2) if pl else None,
            "profit_factor": round(sum(wins) / -sum(losses), 2) if losses else None,
            "total_r": round(sum(rs), 2) if rs else None, "avg_r": round(sum(rs) / len(rs), 2) if rs else None,
            "max_drawdown": round(dd, 2)}


def _group_stats(trades: list[dict], key) -> list[dict]:
    g: dict[str, list[dict]] = {}
    for t in trades:
        g.setdefault(key(t), []).append(t)
    rows = [{"key": k, **trade_stats(v)} for k, v in g.items()]
    return sorted(rows, key=lambda r: (-r["closed"], -r["orders"], r["key"]))


@app.get("/api/exec/history")
def exec_history(strategy: str | None = None, symbol: str | None = None, category: str | None = None,
                 account: str | None = None,
                 days: int = Query(0, ge=0, le=3650), include_unfilled: bool = False,
                 limit: int = Query(500, ge=1, le=5000)):
    """Auto-traded order history with each trade's strategy, filterable by strategy and pair, with statistics
    overall, by strategy, by pair and by strategy x pair. Statistics cover every matching trade, not only the
    rows returned (limit)."""
    from ..db.models import AutoTrade
    with rt.sf() as db:
        q = (select(AutoTrade, Signal.setup_type).outerjoin(Signal, AutoTrade.signal_id == Signal.id)
             .where(AutoTrade.status.in_(HISTORY_STATUSES)))
        rows = db.execute(q).all()
        parts = _parts(db)
    every = []
    for t, setup in rows:
        d = _trade_out(t, parts) | {"strategy": setup or "Unknown (signal deleted)", "category": _category(t.symbol)}
        d["r"] = _trade_r(d)
        every.append(d)
    options = _options(every)
    cutoff = datetime.now(timezone.utc) - timedelta(days=days) if days else None

    def when(t: dict) -> datetime:
        w = t["closed_at"] or t["created_at"]
        return w.replace(tzinfo=timezone.utc) if w.tzinfo is None else w

    def keep(t: dict) -> bool:
        if strategy and t["strategy"] != strategy:
            return False
        if symbol and t["symbol"] != symbol.upper():
            return False
        if category and t["category"] != category:
            return False
        if account and t["account"] != account:
            return False
        if not include_unfilled and t["status"] != "closed":
            return False
        return not (cutoff and when(t) < cutoff)

    match = sorted((t for t in every if keep(t)), key=when, reverse=True)
    return {"filters": {"strategy": strategy, "symbol": symbol.upper() if symbol else None, "category": category,
                        "account": account,
                        "days": days, "include_unfilled": include_unfilled},
            "options": options, "stats": trade_stats(match),
            "by_strategy": _group_stats(match, lambda t: t["strategy"]),
            "by_symbol": _group_stats(match, lambda t: t["symbol"]),
            "by_category": _group_stats(match, lambda t: t["category"]),
            "by_strategy_symbol": _group_stats(match, lambda t: f"{t['strategy']} · {t['symbol']}"),
            "total": len(match), "trades": match[:limit],
            "note": "Profit is in your MT5 account currency and includes the broker's costs. R = profit / money risked."}


INSIGHT_NOTES = {
    "signals": "Theoretical results of published signals, before spread and commission.",
    "auto": "Orders auto-trading placed in MT5. R is profit divided by the money risked, after the broker's costs.",
    "executed": "Trades in your executed-trade journal. R comes from entry, stop and exit prices, before costs.",
    "backtest": "Published setups of this backtest, after estimated costs. Trades still open when the data ended are left out.",
}


@app.get("/api/insights")
def trade_insights(source: str = Query("signals", pattern="^(signals|auto|executed|backtest)$"), run_id: int | None = None,
                   strategy: str | None = None, symbol: str | None = None, category: str | None = None,
                   account: str | None = None, days: int = Query(0, ge=0, le=3650),
                   limit: int = Query(200, ge=1, le=1000)):
    """Why the matching trades won or lost, and which changes would have improved them (engine/insights.py)."""
    from ..db.models import AutoTrade
    with rt.sf() as db:
        if source == "signals":
            every = [insights.from_signal(s) for s in db.scalars(
                select(Signal).where(Signal.simulated.is_(False), Signal.outcome_r.is_not(None)))]
        elif source == "backtest":
            run = db.get(BacktestRun, run_id) if run_id is not None else None
            if run is None:
                raise HTTPException(404, "Backtest not found")
            if run.status != "ok":
                raise HTTPException(409, "This backtest has no finished report to analyse.")
            every = [insights.from_backtest(t) for t in run.trades or [] if t.get("published")]
        elif source == "auto":
            q = (select(AutoTrade, Signal).outerjoin(Signal, AutoTrade.signal_id == Signal.id)
                 .where(AutoTrade.status == "closed"))
            if account:
                q = q.where(AutoTrade.account == account)
            every = [insights.from_order(t, s, _trade_r(_trade_out(t)), source="auto", reason=t.close_reason,
                                         opened=t.opened_at or t.created_at) for t, s in db.execute(q)]
        else:
            q = select(ExecutedTrade, Signal).outerjoin(Signal, ExecutedTrade.signal_id == Signal.id)
            every = [insights.from_order(t, s, _exec_r(t), source="executed", reason=None, opened=t.opened_at)
                     for t, s in db.execute(q)]
    every = [t for t in every if t]
    keep = _perf_filter(strategy, symbol, days, category)
    match = [t for t in every if keep(t | {"when": t["opened"]})]
    return {"source": source, "run_id": run_id, "note": INSIGHT_NOTES[source], "options": _options(every),
            "min_trades": insights.MIN_TRADES, **insights.report(match, limit)}


@app.get("/api/backtests/{run_id}/explain")
def explain_backtest_trade(run_id: int, symbol: str, time: str):
    """Why one filled backtest trade won or lost, compared with the run's other filled trades."""
    with rt.sf() as db:
        run = db.get(BacktestRun, run_id)
        rows = list(run.trades or []) if run else []
    trades = [t for t in (insights.from_backtest(x) for x in rows) if t]
    one = next((t for t in trades if t["id"] == f"{symbol}|{time}"), None)
    if one is None:
        raise HTTPException(404, "No finished trade with this time in this backtest.")
    return insights.explain(one, peers=trades)


# ------------------------------------------------------------------ learning and adapting
def _rule_out(r: LearnedRule) -> dict:
    out = {c: getattr(r, c) for c in ("id", "strategy", "trait", "value", "active", "proposed", "dismissed", "updated_at",
                                      "decided_at", "stats")}
    said = {"active": r.active, "proposed": r.proposed, "dismissed": r.dismissed}
    return out | {"name": "Every strategy" if r.strategy == adaptive.EVERY else strat.strategy_label(r.strategy),
                  "text": {k: adaptive.describe(r.strategy, r.trait, r.value, v) for k, v in said.items() if v}}


def _markets_now(db) -> dict:
    """How the markets in the latest scan are behaving: {"as_of", "conditions": {condition: [symbols]}}."""
    run = _latest_run(db)
    groups: dict[str, list[str]] = {c: [] for c in adaptive.CONDITIONS}
    if run is not None:
        for s in db.scalars(select(InstrumentSnapshot).where(InstrumentSnapshot.scan_id == run.id,
                                                             InstrumentSnapshot.data_status == "ok")):
            c = ((s.analysis or {}).get("row") or {}).get("condition")
            if c in groups and not s.category.endswith("_futures"):
                groups[c].append(s.symbol)
    return {"as_of": run.finished_at if run else None, "conditions": groups}


@app.get("/api/adaptive")
def adaptive_status():
    """What has been learned, what is suggested, what you approved, and how the markets are behaving now."""
    cfg = adaptive.load_settings(rt.sf)
    data = adaptive.collect(rt.sf, cfg)
    groups = adaptive.learn(data["trades"], datetime.now(timezone.utc), cfg.half_life_days)
    with rt.sf() as db:
        rules = [_rule_out(r) for r in db.scalars(select(LearnedRule).order_by(LearnedRule.key))]
        now = _markets_now(db)
        runs = [{"id": r.id, "symbols": r.config.get("symbols") or [], "start": r.config.get("start"),
                 "end": r.config.get("end"), "trades": ((r.summary or {}).get("published") or {}).get("trades")}
                for r in db.scalars(select(BacktestRun).where(BacktestRun.status == "ok", BacktestRun.simulated.is_(False))
                                    .order_by(BacktestRun.id.desc()).limit(50))]
    return {"settings": cfg.model_dump(), "min_trades": adaptive.MIN_TRADES, "min_days": adaptive.MIN_DAYS,
            "sources": {k: data[k] for k in ("live", "real", "backtest", "note")},
            "suggested": [r for r in rules if r["proposed"]], "active": [r for r in rules if r["active"]],
            "dismissed": [r for r in rules if r["dismissed"] and not r["proposed"]],
            "groups": [dataclasses.asdict(g) | {"name": strat.strategy_label(g.strategy)} for g in groups],
            "markets": now, "backtests": runs}


@app.get("/api/adaptive/replay")
def adaptive_replay():
    """Whether learning would have helped on the same trades, each week using only what was known by then."""
    cfg = adaptive.load_settings(rt.sf)
    return adaptive.replay(adaptive.collect(rt.sf, cfg)["trades"], cfg.half_life_days)


@app.put("/api/adaptive/settings", dependencies=[Depends(require_token)])
def put_adaptive_settings(body: dict):
    try:
        cfg = adaptive.AdaptiveSettings.model_validate({**adaptive.load_settings(rt.sf).model_dump(), **body})
    except ValidationError as exc:
        raise HTTPException(422, "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()))
    if cfg.backtest_run is not None and "backtest_run" in body:
        with rt.sf() as db:
            run = db.get(BacktestRun, cfg.backtest_run)
            if run is None or run.status != "ok" or run.simulated:
                raise HTTPException(422, "Choose a finished backtest on real prices.")
    adaptive.save_settings(rt.sf, cfg)
    adaptive.refresh(rt.sf)
    return cfg.model_dump()


@app.post("/api/adaptive/learn", dependencies=[Depends(require_token)])
def adaptive_learn():
    return {"new": len(adaptive.refresh(rt.sf))}


class DecisionIn(BaseModel):
    decision: str = Field(pattern="^(approve|dismiss|remove|reconsider)$")
    action: str | None = Field(None, pattern="^(skip|half|lift)$")      # the suggestion as it was shown


@app.post("/api/adaptive/rules/{rule_id}", dependencies=[Depends(require_token)])
def adaptive_decide(rule_id: int, body: DecisionIn):
    try:
        done = adaptive.decide(rt.sf, rule_id, body.decision, body.action)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except adaptive.Outdated as exc:
        raise HTTPException(409, str(exc))
    rt.executor.audit("learning", f"you {done}")
    adaptive.refresh(rt.sf)
    manual.refresh(rt.sf)
    return {"done": done}


# ------------------------------------------------------------------ trades opened by hand
@app.get("/api/manual")
def manual_trades(days: int = Query(0, ge=0, le=3650), account: str | None = Query(None, pattern="^(demo|live|journal)$"),
                  limit: int = Query(200, ge=1, le=1000)):
    """Your own trades: open ones with remarks, results explained, what to change, and how they compare with auto-trading."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days) if days else None
    recent = lambda xs: [x for x in xs if cutoff is None or x["opened"] >= cutoff]    # noqa: E731
    mine = recent(manual.closed_rows(manual.rows(rt.sf, account)))
    auto = recent(manual.auto_rows(rt.sf, account)) if account != "journal" else []
    signals = adaptive.collect(rt.sf, adaptive.load_settings(rt.sf))["trades"]
    with rt.sf() as db:
        q = select(ManualTrade.account, ManualTrade.closed_at, ManualTrade.entry_info, ManualTrade.symbol, ManualTrade.tries)
        have = db.execute(q).all()
        rules = [_rule_out(r) for r in db.scalars(select(LearnedRule).where(LearnedRule.strategy == adaptive.EVERY))]
    waiting = sum(1 for _, _, info, sym, tries in have if not info and sym in INSTRUMENTS and tries < manual.MAX_TRIES)
    return {"settings": manual.load_settings(rt.sf).model_dump(), "sync": manual.sync_state(rt.sf), "waiting": waiting,
            "accounts": sorted({a for a, *_ in have}), "open": manual.open_out(rt.sf, account), "min_trades": insights.MIN_TRADES,
            "report": manual.report(mine, limit), "compare": manual.compare(mine, auto), "agreement": manual.agreement(mine),
            "exits": manual.exit_check(mine), "strategy": manual_strategy.status(rt.sf),
            "suggested": [r for r in rules if r["proposed"]], "active": [r for r in rules if r["active"]],
            "allow": manual.blocked_edges(manual.closed_rows(manual.rows(rt.sf)), signals, rt.executor.settings())}


@app.put("/api/manual/settings", dependencies=[Depends(require_token)])
def put_manual_settings(body: dict):
    try:
        s = manual.ManualSettings.model_validate({**manual.load_settings(rt.sf).model_dump(), **body})
    except ValidationError as exc:
        raise HTTPException(422, "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()))
    manual.save_settings(rt.sf, s)
    return s.model_dump()


@app.post("/api/manual/strategy/backtest", dependencies=[Depends(require_token)])
async def backtest_manual_strategy():
    """Backtest the strategy made from your trades, as it is now, on its pairs over the last six months."""
    st = manual_strategy.status(rt.sf)
    if st["id"] is None:
        raise HTTPException(404, "There is no strategy made from your trades yet.")
    if st["backtest"] and st["backtest"]["status"] == "running":
        raise HTTPException(409, "Its backtest is already running.")
    with rt.sf() as db:
        definition = dict(db.get(CustomStrategyRow, st["id"]).definition)
    symbols = definition.get("symbols") or []
    if not symbols:
        raise HTTPException(422, "The strategy has no pairs. Choose them on the Strategies page.")
    now = datetime.now(timezone.utc)
    s = rt.settings
    floor = s.publish_min_score_crypto if all(get_inst(x).is_crypto for x in symbols) else s.publish_min_score
    run = await start_backtest(BacktestRequest(symbols=symbols, start=now - timedelta(days=180), end=now, builtins=[],
                                               custom_ids=[st["id"]], publish_min_score=floor))
    manual_strategy.save(rt.sf, manual_strategy.load(rt.sf) | {"run": {"id": run["id"], "definition": definition}})
    return run


@app.post("/api/manual/strategy/approve", dependencies=[Depends(require_token)])
def approve_manual_strategy():
    try:
        return {"done": manual_strategy.approve(rt.sf, rt.executor)}
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(409, str(exc))


def _exec_symbol_options() -> dict[str, list[str]]:
    """Instruments that can be auto-traded through MT5, by category (exchange futures are alerts only)."""
    from ..instruments import core_instruments
    cats: dict[str, list[str]] = {}
    for inst in core_instruments():
        cats.setdefault(inst.category.value, []).append(inst.symbol)
    return cats


@app.put("/api/exec/settings", dependencies=[Depends(require_token)])
def exec_settings(body: dict):
    from pydantic import ValidationError
    try:
        return rt.executor.update_settings(body).model_dump()
    except ValidationError as exc:
        raise HTTPException(422, "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()))


@app.post("/api/exec/kill", dependencies=[Depends(require_token)])
async def exec_kill():
    return await rt.executor.kill()


@app.post("/api/exec/resume", dependencies=[Depends(require_token)])
def exec_resume():
    rt.executor.resume()
    return {"killed": False}


class LiveIn(BaseModel):
    arm: bool
    confirmation: str | None = None


@app.post("/api/exec/live", dependencies=[Depends(require_token)])
def exec_live(body: LiveIn):
    try:
        rt.executor.arm_live(body.arm, body.confirmation)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return {"live_armed": body.arm}


# ------------------------------------------------------------------ strategies
def _validate_strategy(definition: dict) -> strat.CustomStrategy:
    from pydantic import ValidationError
    try:
        return strat.CustomStrategy.model_validate(definition)
    except ValidationError as exc:
        msgs = []
        for e in exc.errors():
            where = ".".join(str(x) for x in e["loc"] if not str(x).endswith("Cond"))
            msgs.append(f"{where}: {e['msg']}" if where else e["msg"])
        raise HTTPException(422, "; ".join(msgs[:8]))


def _custom_out(r: CustomStrategyRow) -> dict:
    try:
        notes = strat.CustomStrategy.model_validate(r.definition).notes()
        valid = True
    except Exception:
        notes, valid = ["This stored definition is no longer valid and is skipped."], False
    return {"id": r.id, "name": r.name, "enabled": r.enabled, "valid": valid, "notes": notes,
            "definition": r.definition, "updated_at": r.updated_at}


@app.get("/api/alert-rules")
def get_alert_rules():
    """Which signals are pushed to Telegram: all, or only those matching your pair/strategy/session rules."""
    from ..notify import alert_rules
    return alert_rules.load(rt.sf).model_dump()


@app.get("/api/alert-rules/options")
def alert_rule_options():
    """What a rule can pick from: instruments by category, strategy names, sessions."""
    from ..notify import alert_rules
    cats: dict[str, list[str]] = {}
    for sym, inst in INSTRUMENTS.items():
        if not inst.is_exchange_futures:
            cats.setdefault(inst.category.value, []).append(sym)
    for c in rt.futures.selected():   # the coins the futures scanner covers now, most traded first
        cats.setdefault(c.exchange, []).append(c.native)
    with rt.sf() as db:
        customs = [r.name for r in db.scalars(select(CustomStrategyRow).order_by(CustomStrategyRow.name)).all()]
    return {"instruments": cats,
            "strategies": [v["name"] for v in strat.BUILTIN.values()] + [f"Custom: {n}" for n in customs],
            "sessions": list(alert_rules.SESSION_NAMES)}


@app.put("/api/alert-rules", dependencies=[Depends(require_token)])
def put_alert_rules(body: dict):
    from ..notify import alert_rules
    try:
        rules = alert_rules.AlertRules.model_validate(body)
    except ValidationError as exc:
        raise HTTPException(422, "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()))
    alert_rules.save(rt.sf, rules)
    return rules.model_dump()


@app.get("/api/futures")
def futures_scanner():
    """Crypto futures scanner: settings, contracts listed and scanned per exchange, most traded coins."""
    return rt.futures.summary()


@app.put("/api/futures/settings", dependencies=[Depends(require_token)])
def put_futures_settings(body: dict):
    from ..data import futures as futures_mod
    try:
        cfg = futures_mod.FuturesSettings.model_validate(body)
    except ValidationError as exc:
        raise HTTPException(422, "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()))
    futures_mod.save_settings(rt.sf, cfg)
    return rt.futures.summary()


@app.post("/api/futures/refresh", dependencies=[Depends(require_token)])
async def refresh_futures():
    """Re-read contract lists and 24h volumes from the exchanges now."""
    await rt.futures.refresh(force=True)
    return rt.futures.summary()


@app.get("/api/trade-rules")
def get_trade_rules():
    """Take-profit before H4/D1/W1 blocks, and closing currency trades before the end of the trading day."""
    return trade_rules.load(rt.sf).model_dump()


@app.put("/api/trade-rules", dependencies=[Depends(require_token)])
def put_trade_rules(body: dict):
    try:
        rules = trade_rules.TradeRules.model_validate(body)
    except ValidationError as exc:
        raise HTTPException(422, "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()))
    trade_rules.save(rt.sf, rules)
    return rules.model_dump()


@app.get("/api/strategies")
def list_strategies():
    with rt.sf() as db:
        toggles = {t.key: t.enabled for t in db.scalars(select(StrategyToggle)).all()}
        rows = db.scalars(select(CustomStrategyRow).order_by(CustomStrategyRow.name)).all()
        custom = [_custom_out(r) for r in rows]
        stored = {r.key: r for r in db.scalars(select(BuiltinSettings)).all()}
        builtin = []
        for k, v in strat.BUILTIN.items():
            cur = strat.builtin_settings(k, stored.get(k))
            builtin.append({"key": k, "enabled": strat.builtin_enabled(k, toggles), "params": cur["params"],
                            "default_params": strat.BASE_PARAMS[k]().model_dump(), "follow_exits": cur["follow_exits"],
                            "edited": cur["edited"], **v})
    from ..engine.mmxm import PEERS
    from ..engine.setups import NSR_TABLE
    return {"builtin": builtin, "custom": custom, "engine": strat.ENGINE_RULES, "example": strat.EXAMPLE,
            "timeframes": list(strat.TIMEFRAMES), "sessions": list(strat.SESSIONS), "nsr_table": NSR_TABLE,
            "mmxm_peers": PEERS}


class StrategyIn(BaseModel):
    definition: dict
    enabled: bool = True


class EnabledIn(BaseModel):
    enabled: bool


@app.post("/api/strategies/validate", dependencies=[Depends(require_token)])
def validate_strategy(body: StrategyIn):
    cs = _validate_strategy(body.definition)
    return {"ok": True, "notes": cs.notes()}


@app.post("/api/strategies", dependencies=[Depends(require_token)])
def create_strategy(body: StrategyIn):
    cs = _validate_strategy(body.definition)
    with rt.sf() as db:
        if db.scalar(select(CustomStrategyRow.id).where(CustomStrategyRow.name == cs.name)):
            raise HTTPException(409, f"A strategy named '{cs.name}' already exists.")
        r = CustomStrategyRow(name=cs.name, definition=cs.model_dump(by_alias=True), enabled=body.enabled)
        db.add(r)
        db.commit()
        return _custom_out(r)


@app.post("/api/strategies/duplicate/{key}", dependencies=[Depends(require_token)])
def duplicate_builtin(key: str):
    """Save an editable copy of a built-in. It starts switched off so it does not double the built-in's signals."""
    if key not in strat.BUILTIN:
        raise HTTPException(404)
    with rt.sf() as db:
        names = set(db.scalars(select(CustomStrategyRow.name)).all())
        base, n = f"Copy of {strat.BUILTIN[key]['name']}", 1
        name = base
        while name in names:
            n += 1
            name = f"{base} ({n})"
        cur = strat.builtin_settings(key, db.get(BuiltinSettings, key))
        r = CustomStrategyRow(name=name, definition=strat.duplicate_builtin(key, name, cur), enabled=False)
        db.add(r)
        db.commit()
        return _custom_out(r)


@app.put("/api/strategies/custom/{sid}", dependencies=[Depends(require_token)])
def update_strategy(sid: int, body: StrategyIn):
    cs = _validate_strategy(body.definition)
    with rt.sf() as db:
        r = db.get(CustomStrategyRow, sid)
        if not r:
            raise HTTPException(404)
        clash = db.scalar(select(CustomStrategyRow.id).where(CustomStrategyRow.name == cs.name, CustomStrategyRow.id != sid))
        if clash:
            raise HTTPException(409, f"A strategy named '{cs.name}' already exists.")
        old = r.name
        r.name, r.definition, r.enabled = cs.name, cs.model_dump(by_alias=True), body.enabled
        db.commit()
        out = _custom_out(r)
    if old != cs.name:   # keep the auto-trading strategy choice pointing at the renamed strategy
        rt.executor.rename_strategy(strat.CUSTOM_PREFIX + old, strat.CUSTOM_PREFIX + cs.name)
    return out


@app.put("/api/strategies/custom/{sid}/enabled", dependencies=[Depends(require_token)])
def enable_strategy(sid: int, body: EnabledIn):
    with rt.sf() as db:
        r = db.get(CustomStrategyRow, sid)
        if not r:
            raise HTTPException(404)
        r.enabled = body.enabled
        db.commit()
        return _custom_out(r)


@app.delete("/api/strategies/custom/{sid}", dependencies=[Depends(require_token)])
def delete_strategy(sid: int):
    with rt.sf() as db:
        r = db.get(CustomStrategyRow, sid)
        if not r:
            raise HTTPException(404)
        db.delete(r)
        db.commit()
    return {"deleted": sid}


@app.put("/api/strategies/builtin/{key}", dependencies=[Depends(require_token)])
def toggle_builtin(key: str, body: EnabledIn):
    if key not in strat.BUILTIN:
        raise HTTPException(404)
    with rt.sf() as db:
        t = db.get(StrategyToggle, key) or StrategyToggle(key=key)
        t.enabled = body.enabled
        db.merge(t)
        db.commit()
    return {"key": key, "enabled": body.enabled}


class BuiltinSettingsIn(BaseModel):
    params: dict = {}
    follow_exits: bool = False


@app.put("/api/strategies/builtin/{key}/settings", dependencies=[Depends(require_token)])
def put_builtin_settings(key: str, body: BuiltinSettingsIn):
    """Edit a built-in strategy's settings in place. Applies from the next scan (and to new backtests)."""
    if key not in strat.BUILTIN:
        raise HTTPException(404)
    try:
        params = strat.BASE_PARAMS[key].model_validate(body.params).model_dump()
    except ValidationError as exc:
        raise HTTPException(422, "; ".join(f"{'.'.join(map(str, e['loc'])) or 'settings'}: {e['msg']}" for e in exc.errors()))
    with rt.sf() as db:
        r = db.get(BuiltinSettings, key) or BuiltinSettings(key=key)
        r.params, r.follow_exits = params, body.follow_exits
        db.merge(r)
        db.commit()
        r = db.get(BuiltinSettings, key)
        out = strat.builtin_settings(key, r)
        db.commit()
    return {"key": key, **out}


@app.delete("/api/strategies/builtin/{key}/settings", dependencies=[Depends(require_token)])
def reset_builtin_settings(key: str):
    """Back to the built-in's own defaults."""
    if key not in strat.BUILTIN:
        raise HTTPException(404)
    with rt.sf() as db:
        r = db.get(BuiltinSettings, key)
        if r is not None:
            db.delete(r)
        db.commit()
    return {"key": key, **strat.builtin_settings(key)}


@app.get("/api/sessions/best")
def best_sessions():
    edits = strat.load_best_sessions(rt.sf)
    rows = [{"symbol": i.symbol, "category": i.category.value, "default": sessions.default_best_sessions(i),
             "sessions": edits.get(i.symbol) or sessions.default_best_sessions(i), "edited": i.symbol in edits}
            for i in INSTRUMENTS.values() if not i.is_exchange_futures]
    return {"choices": list(sessions.BEST_SESSION_CHOICES), "instruments": rows,
            "schedule": sessions.schedule_wat(datetime.now(timezone.utc))}


class BestSessionsIn(BaseModel):
    sessions: list[str] | None = None      # None or empty = back to the default


@app.put("/api/sessions/best/{symbol}", dependencies=[Depends(require_token)])
def set_best_sessions(symbol: str, body: BestSessionsIn):
    try:
        inst = get_inst(symbol)
    except KeyError:
        raise HTTPException(404, f"unknown instrument {symbol}")
    bad = [x for x in body.sessions or [] if x not in sessions.BEST_SESSION_CHOICES]
    if bad:
        raise HTTPException(422, f"unknown sessions: {', '.join(bad)}")
    with rt.sf() as db:
        row = db.get(BestSessionOverride, inst.symbol)
        if body.sessions:
            row = row or BestSessionOverride(symbol=inst.symbol)
            row.sessions = [x for x in sessions.BEST_SESSION_CHOICES if x in body.sessions]
            db.merge(row)
        elif row:
            db.delete(row)
        db.commit()
    edits = strat.load_best_sessions(rt.sf)
    return {"symbol": inst.symbol, "sessions": edits.get(inst.symbol) or sessions.default_best_sessions(inst),
            "edited": inst.symbol in edits}


def _backtest_strategies(req) -> strat.StrategySet:
    if req.builtins is None and req.custom_ids is None:
        return strat.load_active(rt.sf)
    bad = [k for k in (req.builtins or []) if k not in strat.BUILTIN]
    if bad:
        raise HTTPException(422, f"unknown built-in strategies: {', '.join(bad)}")
    custom = []
    with rt.sf() as db:
        for sid in req.custom_ids or []:
            r = db.get(CustomStrategyRow, sid)
            if not r:
                raise HTTPException(422, f"no custom strategy with id {sid}")
            custom.append(_validate_strategy(r.definition))
    if not (req.builtins or custom):
        raise HTTPException(422, "choose at least one strategy")
    edits = strat.load_builtin_settings(rt.sf)
    chosen = set(req.builtins or [])
    return strat.StrategySet(list(req.builtins or []), custom, strat.load_best_sessions(rt.sf),
                             {k: v["params"] for k, v in edits.items() if k in chosen},
                             [k for k, v in edits.items() if k in chosen and v["follow_exits"]])


# ------------------------------------------------------------------ backtests
class BacktestRequest(BaseModel):
    symbols: list[str] = Field(default_factory=list)       # may be empty only with `auto`: every eligible pair
    start: datetime
    end: datetime
    publish_min_score: float = 75
    step_hours: int = 1
    folds: int = 4
    builtins: list[str] | None = None      # None = the strategies enabled now
    custom_ids: list[int] | None = None
    capital: float | None = Field(None, gt=0)          # starting balance (USD); None = account balance in settings
    lot_size: float | None = Field(None, gt=0)         # fixed lots per trade; None = risk % of balance
    risk_per_trade_pct: float | None = Field(None, gt=0, le=100)  # used when lot_size is None; None = settings
    exits: ExitSettings | None = None      # close trades as auto-trading would; None = each strategy's own targets
    # Trade as auto-trading would: the saved auto-trading settings, with these changes for this run only ({} = none).
    # Strategies are the ones switched on. Scores, sizing and exits come from the settings, so publish_min_score,
    # builtins, custom_ids, lot_size, risk_per_trade_pct, exits and folds are not used.
    auto: dict | None = None


def _eligible_pairs(cfg: ex_mod.ExecSettings, active: strat.StrategySet | None = None) -> list[str]:
    """The pairs auto-trading may trade with these settings and the strategies switched on."""
    active = active or strat.load_active(rt.sf)
    keys = [*active.builtins, *(strat.CUSTOM_PREFIX + c.name for c in active.custom)]
    return auto_bt.eligible_pairs(cfg, CORE_SYMBOLS, keys)


def _auto_backtest(req: BacktestRequest) -> tuple[dict, list[str], strat.StrategySet]:
    """(BTConfig.auto, pairs, strategies) of a backtest of the auto-trading settings."""
    try:
        cfg = ex_mod.ExecSettings.model_validate({**rt.executor.settings().model_dump(), **req.auto})
    except ValidationError as exc:
        raise HTTPException(422, "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()))
    active = strat.load_active(rt.sf)
    eligible = _eligible_pairs(cfg, active)
    if not eligible:
        raise HTTPException(422, "No pair can be traded with your auto-trading settings: check the pairs and "
                                 "strategies chosen there, and that those strategies are switched on.")
    pairs = list(dict.fromkeys(s.upper() for s in req.symbols)) or eligible
    bad = [s for s in pairs if s not in eligible]
    if bad:
        raise HTTPException(422, f"not traded with your auto-trading settings: {', '.join(bad)}")
    s = rt.settings
    run = auto_bt.AutoRun(settings=cfg.model_dump(), tz=s.timezone, publish_min=s.publish_min_score,
                          publish_min_crypto=s.publish_min_score_crypto, max_per_scan=s.max_published_per_cycle)
    return dataclasses.asdict(run), pairs, active


def _finish_backtest(run_id: int, **values) -> bool:
    """Close a run that is still running. False if it already ended, so a cancel is never overwritten."""
    with rt.sf() as db:
        res = db.execute(update(BacktestRun).where(BacktestRun.id == run_id, BacktestRun.status == "running")
                         .values(finished_at=datetime.now(timezone.utc), **values))
        db.commit()
        return res.rowcount > 0


def _clear_backtest_cache(db, run_id: int) -> None:
    """Remove everything saved beside a run: progress, live trade list and trade charts."""
    db.execute(delete(CacheEntry).where(or_(
        CacheEntry.key.in_([f"backtest.progress.{run_id}", f"backtest.trades.{run_id}"]),
        CacheEntry.key.startswith(f"backtest.chart.{run_id}.", autoescape=True))))


async def _run_backtest(run_id: int, cfg: bt.BTConfig, started: datetime):
    try:
        rep = await bt.run(rt.md, rt.sf, cfg, offload=True,
                           progress=bt.Progress(rt.settings.database_url, run_id, stage="Starting", started=started))

        trades = rep.pop("trades")
        await asyncio.to_thread(_finish_backtest, run_id, status="ok", trades=trades, summary=rep,
                                simulated=rep.get("simulated", False))
    except bt.BacktestCancelled:
        pass        # the cancel request already closed the run
    except Exception as exc:
        logging.getLogger(__name__).exception("backtest %s failed", run_id)
        _finish_backtest(run_id, status="failed", error=str(exc)[:1000])
    finally:
        with rt.sf() as db:
            r = db.get(BacktestRun, run_id)
            ok = r is not None and r.status == "ok"
            # The live trade list is kept for a failed or cancelled run, so what it found stays visible.
            for key in [f"backtest.progress.{run_id}"] + ([f"backtest.trades.{run_id}"] if ok else []):
                row = db.get(CacheEntry, key)
                if row:
                    db.delete(row)
            db.commit()


def _progress(db, r: BacktestRun) -> dict | None:
    """Percent complete, current stage and an ETA for a running backtest."""
    if r.status != "running":
        return None
    row = db.get(CacheEntry, f"backtest.progress.{r.id}")
    pct = float(row.value.get("pct", 0)) if row else 0.0
    stage = row.value.get("stage", "Starting") if row else "Queued"
    start = r.created_at if r.created_at.tzinfo else r.created_at.replace(tzinfo=timezone.utc)
    elapsed = (datetime.now(timezone.utc) - start).total_seconds()
    eta = round(elapsed / pct * (100 - pct)) if pct >= 3 else None
    return {"pct": pct, "stage": stage, "elapsed_s": round(elapsed), "eta_s": eta}


_bt_tasks: set = set()
_bt_runs: dict[int, asyncio.Task] = {}      # run id -> its task, while it runs


def _mark_interrupted_backtests() -> None:
    """A run still marked running at start-up was cut off when the API last stopped."""
    with rt.sf() as db:
        for r in db.scalars(select(BacktestRun).where(BacktestRun.status == "running")):
            r.status, r.finished_at = "failed", datetime.now(timezone.utc)
            r.error = "Interrupted: the backend stopped before this run finished. Start it again."
        db.commit()


def _background(coro) -> None:
    task = asyncio.create_task(coro)
    _bt_tasks.add(task)
    task.add_done_callback(_bt_tasks.discard)


@app.post("/api/backtests", dependencies=[Depends(require_token)])
async def start_backtest(req: BacktestRequest):
    for sym in req.symbols:
        get_inst(sym)
    if req.end <= req.start:
        raise HTTPException(422, "end must be after start")
    start = req.start if req.start.tzinfo else req.start.replace(tzinfo=timezone.utc)
    end = req.end if req.end.tzinfo else req.end.replace(tzinfo=timezone.utc)
    auto, symbols, active = None, [s.upper() for s in req.symbols], None
    if req.auto is not None:
        auto, symbols, active = _auto_backtest(req)
    elif not symbols:
        raise HTTPException(422, "choose at least one instrument")
    cfg = bt.BTConfig(symbols=symbols, start=start, end=end,
                      publish_min_score=req.publish_min_score, step_hours=req.step_hours, folds=req.folds,
                      risk=risk_config(rt.settings, {"risk_per_trade_pct": req.risk_per_trade_pct}
                                       if req.risk_per_trade_pct else None),
                      strategies=(active or _backtest_strategies(req)).to_config(), auto=auto,
                      rules=trade_rules.load(rt.sf).model_dump(), capital=req.capital, lot_size=req.lot_size,
                      exits=req.exits.model_dump() if req.exits and auto is None else None)
    with rt.sf() as db:
        run = BacktestRun(config=req.model_dump(mode="json") | {"symbols": symbols})
        db.add(run)
        db.commit()
        run_id, started = run.id, run.created_at
        _clear_backtest_cache(db, run_id)       # SQLite can reuse the id of a deleted run
        db.commit()
    task = asyncio.create_task(_run_backtest(run_id, cfg, started))
    _bt_runs[run_id] = task

    def done(t: asyncio.Task) -> None:
        if _bt_runs.get(run_id) is t:
            del _bt_runs[run_id]
    task.add_done_callback(done)
    return {"id": run_id, "status": "running"}


@app.post("/api/backtests/{run_id}/cancel", dependencies=[Depends(require_token)])
async def cancel_backtest(run_id: int):
    """Stop a running or queued backtest. The trades it took so far stay visible until it is deleted."""
    with rt.sf() as db:
        if not db.get(BacktestRun, run_id):
            raise HTTPException(404, "Backtest not found")
    if not _finish_backtest(run_id, status="cancelled"):
        raise HTTPException(409, "This backtest is not running")
    # Ends loading and waiting at once; a simulation in the worker process sees the new status and stops itself.
    task = _bt_runs.get(run_id)
    if task:
        task.cancel()
    return {"id": run_id, "status": "cancelled"}


@app.delete("/api/backtests/{run_id}", dependencies=[Depends(require_token)])
def delete_backtest(run_id: int):
    """Delete a finished, failed or cancelled backtest with its trades and charts."""
    with rt.sf() as db:
        r = db.get(BacktestRun, run_id)
        if not r:
            raise HTTPException(404, "Backtest not found")
        if r.status == "running":
            raise HTTPException(409, "This backtest is still running. Cancel it first.")
        _clear_backtest_cache(db, run_id)
        db.delete(r)
        db.commit()
    return {"deleted": run_id}


@app.get("/api/backtests")
def list_backtests():
    with rt.sf() as db:
        rows = db.scalars(select(BacktestRun).order_by(desc(BacktestRun.created_at)).limit(50)).all()
        return [{"id": r.id, "created_at": r.created_at, "finished_at": r.finished_at, "status": r.status,
                 "config": r.config, "published": (r.summary or {}).get("published"),
                 "account": (r.summary or {}).get("account"), "error": r.error,
                 "simulated": r.simulated, "progress": _progress(db, r)} for r in rows]


def live_stats(trades: list[dict]) -> dict:
    """Running totals for the trades a backtest has taken so far."""
    done = [t for t in trades if t.get("triggered")]
    r = [t.get("net_r") or 0 for t in done]
    wins = [x for x in r if x > 0]
    losses = [x for x in r if x < 0]
    eq, peak, dd = 0.0, 0.0, 0.0
    for x in r:
        eq += x
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    return {"candidates": len(trades), "published": sum(1 for t in trades if t.get("published")),
            "triggered": len(done), "wins": len(wins), "losses": len(losses),
            "win_rate": round(100 * len(wins) / len(done), 1) if done else None,
            "net_r": round(sum(r), 2), "avg_r": round(sum(r) / len(done), 2) if done else None,
            "profit_factor": round(sum(wins) / -sum(losses), 2) if losses else None,
            "max_drawdown_r": round(dd, 2)}


@app.get("/api/backtests/{run_id}/live")
def backtest_live(run_id: int):
    """Trades taken so far by a running backtest (each already simulated to its outcome)."""
    with rt.sf() as db:
        r = db.get(BacktestRun, run_id)
        if not r:
            raise HTTPException(404)
        row = db.get(CacheEntry, f"backtest.trades.{run_id}")
        trades = list((row.value or {}).get("trades", [])) if row else []
        status = r.status
    if status != "running":
        trades = list(r.trades or []) if status == "ok" else trades
    trades.sort(key=lambda t: t.get("time", ""))
    return {"status": status, "stats": live_stats(trades), "trades": trades}


@app.get("/api/backtests/{run_id}/chart")
def backtest_chart(run_id: int, symbol: str, time: str):
    """The M15 chart snapshot saved for one backtest trade (candles, key levels, BOS/CHOCH at signal time)."""
    with rt.sf() as db:
        row = db.get(CacheEntry, bt.chart_key(run_id, symbol, time))
        if not row:
            raise HTTPException(404, "No chart saved for this trade. Backtests run before charts were added have none.")
        return row.value


@app.get("/api/backtests/{run_id}")
def get_backtest(run_id: int, include_trades: bool = False):
    with rt.sf() as db:
        r = db.get(BacktestRun, run_id)
        if not r:
            raise HTTPException(404)
        out = {"id": r.id, "status": r.status, "config": r.config, "summary": r.summary, "error": r.error,
               "created_at": r.created_at, "finished_at": r.finished_at, "simulated": r.simulated,
               "progress": _progress(db, r)}
        if include_trades:
            out["trades"] = r.trades
        return out
