"""Automatic execution of published signals through the MT5 bridge, and management of open trades.

Off by default. Safeguards, in order of evaluation for a new signal:
  1. Execution switched on in Settings, and the kill switch not engaged.
  2. Only real, published, confirmed signals: the setup's entry confirmation has printed (a setup
     still "pending confirmation" is never traded), no simulated data, score >= the strategy's own minimum
     (strategy_min_scores) or else min_score, not yet filled,
     created within the last `max_signal_age_min` minutes, never executed before.
  3. Demo accounts only, unless live trading has been armed (typed confirmation). The bridge
     separately refuses real-money accounts unless MT5_ALLOW_LIVE=yes is set on the bridge PC.
  4. Trading hours: when "only trade in chosen sessions/hours" is on, the time must fall inside a
     ticked session or a custom trading window; and never inside a blackout (recurring weekly
     window or one-off date period). Times are in the executor's time zone (WAT by default).
     These rules only stop new orders; open trades keep being managed.
  4b. Strategy: when auto-trading is limited to chosen strategies (globally or for this pair), the
     signal's strategy must be one of them.
  4c. Overbought/oversold: when "skip overbought buys and oversold sells" is on, a BUY published while H1 RSI
     was overbought, or a SELL while it was oversold, is not traded.
  4d. Learned adjustments you approved (engine/adaptive.py): skip this strategy, or halve its size, in the market
     condition or session of the signal. They only ever reduce risk.
  5. Risk caps: money at risk per trade (risk_pct of the balance, at most max_risk_amount), trades per day, open trades, one trade per instrument, daily loss limit.
  6. A market entry is skipped if price has already moved more than `max_entry_drift_r` R
     away from the planned entry, or if the R:R from the current price is below the setup's minimum.
With "take part of the profit at TP1" on, the bridge places the trade as two MT5 positions with the same stop: a part
with its take-profit at TP1 and the rest at TP2 or TP3. MT5 closes each at its own target, even with this program
stopped. Both belong to one AutoTrade; the part is its AutoTradePart row.
Open trades are managed every minute: breakeven at +N R, exit on a confirmed change of
direction (a CHOCH against the trade on a closed candle of `exit_tf`), cancel unfilled limit
orders at the signal's expiry. Every step is written to the audit log (exec_log).
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, time, timedelta, timezone
from typing import Annotated
from zoneinfo import ZoneInfo

import httpx
import pandas as pd
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, select

from .analysis import structure
from .db.models import AutoTrade, AutoTradePart, ExecLog, ExecState, ExecutedTrade, Signal
from .data.base import DataUnavailable
from .engine import adaptive, claude_picks, exits
from .engine.exits import ExitSettings, strategy_exits
from .engine.sessions import market_open
from .engine.setups import stretched_against
from .engine.strategies import strategy_key, strategy_label
from .instruments import INSTRUMENTS, Category

log = logging.getLogger(__name__)
LIVE_CONFIRMATION = "TRADE REAL MONEY"
WORKING = ("sending", "pending", "open")


_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _hhmm(v: str) -> time:
    h, m = v.split(":")
    return time(int(h), int(m))


class TimeWindow(BaseModel):
    """A weekly window in the executor's time zone. `days` are the days it starts on (Mon=0).
    end before start = runs past midnight into the next day; end equal to start = the whole day."""
    start: str = "00:00"
    end: str = "00:00"
    days: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])
    label: str = Field("", max_length=60)
    model_config = {"extra": "forbid"}

    @field_validator("start", "end")
    @classmethod
    def _time(cls, v: str) -> str:
        v = str(v).strip()
        if len(v) == 4 and v[1] == ":":
            v = "0" + v
        if not _HHMM.match(v):
            raise ValueError(f"time must be HH:MM (24-hour), got {v!r}")
        return v

    @field_validator("days")
    @classmethod
    def _days(cls, v: list[int]) -> list[int]:
        if any(int(d) not in range(7) for d in v):
            raise ValueError("days are 0 (Mon) to 6 (Sun)")
        return sorted({int(d) for d in v})

    def contains(self, local: datetime) -> bool:
        s, e, t, wd = _hhmm(self.start), _hhmm(self.end), local.time(), local.weekday()
        if s == e:
            return wd in self.days
        if s < e:
            return wd in self.days and s <= t < e
        return (wd in self.days and t >= s) or ((wd - 1) % 7 in self.days and t < e)

    def describe(self) -> str:
        days = "every day" if len(self.days) == 7 else "Mon-Fri" if self.days == [0, 1, 2, 3, 4] \
            else ", ".join(DAY_NAMES[d] for d in self.days) or "no days"
        name = f"{self.label} " if self.label else ""
        return f"{name}({self.start}-{self.end}, {days})".strip()


class DatePeriod(BaseModel):
    """A one-off period, e.g. a holiday or a big news day. start/end are YYYY-MM-DDTHH:MM in the executor's time zone."""
    start: str
    end: str
    label: str = Field("", max_length=60)
    model_config = {"extra": "forbid"}

    @field_validator("start", "end")
    @classmethod
    def _dt(cls, v: str) -> str:
        v = str(v).strip()[:16]
        try:
            return datetime.strptime(v, "%Y-%m-%dT%H:%M").strftime("%Y-%m-%dT%H:%M")
        except ValueError:
            raise ValueError(f"date and time must be YYYY-MM-DDTHH:MM, got {v!r}") from None

    @model_validator(mode="after")
    def _order(self):
        if self.end <= self.start:
            raise ValueError(f"blackout period {self.label or self.start} ends before it starts")
        return self

    def contains(self, local: datetime) -> bool:
        return self.start <= local.strftime("%Y-%m-%dT%H:%M") < self.end

    def describe(self) -> str:
        return f"{self.label + ' ' if self.label else ''}({self.start.replace('T', ' ')} to {self.end.replace('T', ' ')})".strip()


class ExecSettings(ExitSettings):     # take-profit, TP1 split, break-even and change of direction: engine/exits.py
    enabled: bool = False
    min_score: float = Field(75, ge=0, le=100)
    risk_pct: float = Field(1.0, gt=0, le=20.0)
    max_risk_amount: float = Field(0.0, ge=0)   # most one trade may lose at its stop, in account currency; 0 = no limit
    max_trades_per_day: int = Field(2, ge=1, le=10)
    max_open_trades: int = Field(2, ge=1, le=10)
    daily_loss_pct: float = Field(2.0, gt=0, le=100)
    breakeven_buffer_pips: float = Field(0.0, ge=0, le=50)  # added on top of the spread
    max_signal_age_min: int = Field(20, ge=1, le=240)
    max_entry_drift_r: float = Field(0.25, ge=0, le=1)
    skip_stretched: bool = False    # don't BUY when H1 RSI is overbought or SELL when it is oversold
    # Which pairs may be auto-traded. all_symbols on = every MT5 instrument (see commodities); off = only those in `symbols`.
    # The list is kept when all_symbols is switched back on, so the choice is not lost.
    all_symbols: bool = True
    symbols: list[str] = Field(default_factory=list)
    # With all_symbols on, commodities (oil, gas, platinum, base metals...) are still left out until this is on, so
    # adding them to the platform never started trading them for anyone. With all_symbols off, `symbols` decides.
    commodities: bool = False
    # Which strategies' signals may be auto-traded. all_strategies on = any strategy switched on for signals;
    # off = only those in `strategies` (built-in key or "custom:<name>"). Kept when switched back on.
    all_strategies: bool = True
    strategies: list[str] = Field(default_factory=list)
    # Per-pair choice that replaces the one above for that pair, e.g. {"XAUUSD": ["apa", "custom:Gold scalp"]}.
    # An empty list means no strategy is auto-traded on that pair.
    pair_strategies: dict[str, list[str]] = Field(default_factory=dict)
    # Minimum score per strategy, replacing min_score for its signals, e.g. {"apa": 85, "custom:Gold scalp": 78}.
    # A strategy that is not listed uses min_score. The scanner also publishes a listed strategy's signals from this
    # score when it is below the usual publishing floor (Scanner.publish_min).
    strategy_min_scores: dict[str, Annotated[float, Field(ge=0, le=100)]] = Field(default_factory=dict)
    # When to trade. session_filter on = only inside a ticked market session or one of trade_windows.
    # Blackouts (weekly windows and one-off periods) always block new orders, filter on or off.
    session_filter: bool = False
    sessions: list[str] = Field(default_factory=list)
    trade_windows: list[TimeWindow] = Field(default_factory=list, max_length=20)
    blackouts: list[TimeWindow] = Field(default_factory=list, max_length=20)
    blackout_periods: list[DatePeriod] = Field(default_factory=list, max_length=50)
    # "Use Claude's strategy and settings": trade engine/claude_picks.py instead of the choices above, which are kept for
    # when it is switched off again. claude_risk_pct is the risk per trade while it is on.
    claude_preset: bool = False
    claude_risk_pct: float = Field(1.0, ge=0.1, le=5)
    model_config = {"extra": "forbid"}

    def effective(self) -> "ExecSettings":
        """The settings trading goes by: these, or Claude's on top of them while the preset is on."""
        if not self.claude_preset:
            return self
        return ExecSettings.model_validate({**self.model_dump(), **claude_picks.preset(self.claude_risk_pct)})

    def model_post_init(self, _):
        from .instruments import CORE_SYMBOLS
        seen = []
        for s in self.symbols:
            s = str(s).upper()
            if s in CORE_SYMBOLS and s not in seen:   # MT5 instruments only; unknown names are dropped
                seen.append(s)
        self.symbols = seen
        self.strategies = _strategy_keys(self.strategies)
        pairs = {}
        for sym, keys in self.pair_strategies.items():
            sym = str(sym).upper()
            if sym in CORE_SYMBOLS:
                pairs[sym] = _strategy_keys(keys)
        self.pair_strategies = dict(sorted(pairs.items()))
        self.strategy_min_scores = {k: self.strategy_min_scores[k] for k in _strategy_keys(self.strategy_min_scores)}

    def risk_money(self, balance: float, size: float = 1.0) -> float:
        """Money to risk on one trade: risk_pct of the balance, at most max_risk_amount. `size` (0 to 1) is the
        strategy's or loss-streak rule's smaller size, taken from the limited amount so it still halves it."""
        money = balance * self.risk_pct / 100
        if self.max_risk_amount:
            money = min(money, self.max_risk_amount)
        return round(money * size, 2)

    @field_validator("sessions")
    @classmethod
    def _sessions(cls, v: list[str]) -> list[str]:
        from .engine.sessions import BEST_SESSION_CHOICES
        bad = [x for x in v if x not in BEST_SESSION_CHOICES]
        if bad:
            raise ValueError(f"unknown session {bad[0]!r}; choose from {', '.join(BEST_SESSION_CHOICES)}")
        return [x for x in BEST_SESSION_CHOICES if x in v]

    def time_block(self, now: datetime, tz) -> str | None:
        """Why no new order may be placed at `now`, or None when the time is allowed."""
        from .engine.sessions import active_sessions
        local = now.astimezone(tz)
        stamp = local.strftime("%a %H:%M")
        for p in self.blackout_periods:
            if p.contains(local):
                return f"inside blackout period {p.describe()} at {stamp}"
        for w in self.blackouts:
            if w.contains(local):
                return f"inside blackout {w.describe()} at {stamp}"
        if self.session_filter:
            act = set(active_sessions(now))
            if not (act & set(self.sessions)) and not any(w.contains(local) for w in self.trade_windows):
                chosen = [*self.sessions, *(w.describe() for w in self.trade_windows)]
                return (f"{stamp} is outside your trading hours ({'; '.join(chosen)})" if chosen
                        else "trading hours are on but no session or window is chosen")
        return None

    def symbol_allowed(self, symbol: str) -> bool:
        symbol = symbol.upper()
        if not self.all_symbols:
            return symbol in self.symbols
        inst = INSTRUMENTS.get(symbol)
        return self.commodities or inst is None or inst.category != Category.COMMODITY

    def min_score_for(self, key: str | None) -> float:
        """The score a signal from strategy `key` needs: the strategy's own minimum if set, else min_score."""
        return self.strategy_min_scores.get(key, self.min_score)

    def strategy_block(self, symbol: str, key: str | None) -> str | None:
        """Why a signal from strategy `key` on `symbol` may not be auto-traded, or None when it may."""
        symbol = symbol.upper()
        if symbol in self.pair_strategies:
            allowed, where = self.pair_strategies[symbol], f"your strategy choice for {symbol}"
        elif self.all_strategies:
            return None
        else:
            allowed, where = self.strategies, "the strategies chosen for auto-trading"
        if not allowed:
            return f"no strategy is chosen for auto-trading in {where}"
        if key is None:
            return f"cannot tell which strategy made this signal, and auto-trading is limited to {where}"
        if key not in allowed:
            return f"{strategy_label(key)} is not in {where}"
        return None


def _strategy_keys(keys) -> list[str]:
    """Known built-in keys and custom:<name> ids, de-duplicated, order kept; anything else is dropped."""
    from .engine.strategies import BUILTIN, CUSTOM_PREFIX
    out = []
    for k in keys or []:
        k = str(k).strip()
        if (k in BUILTIN or (k.startswith(CUSTOM_PREFIX) and len(k) > len(CUSTOM_PREFIX))) and k not in out:
            out.append(k)
    return out


def load_settings(session_factory) -> ExecSettings:
    """The auto-trading settings in force (see ExecSettings.effective), read only."""
    with session_factory() as db:
        st = db.get(ExecState, 1)
        saved = ExecSettings.model_validate({**ExecSettings().model_dump(), **((st.settings if st else None) or {})})
    return saved.effective()


class BridgeError(Exception):
    pass


class BridgeTrader:
    def __init__(self, url: str | None, token: str | None):
        self.url = url.rstrip("/") if url else None
        self.client = httpx.AsyncClient(timeout=30, headers={"X-Bridge-Token": token or ""}) if url else None

    @property
    def configured(self) -> bool:
        return self.client is not None

    async def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        if not self.client:
            raise BridgeError("MT5 bridge not configured (MT5_BRIDGE_URL in backend/.env)")
        try:
            r = await self.client.request(method, f"{self.url}/trade{path}", json=body)
        except httpx.HTTPError as exc:
            raise BridgeError(f"MT5 bridge unreachable: {exc}") from exc
        if r.status_code != 200:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise BridgeError(f"bridge HTTP {r.status_code}: {str(detail)[:300]}")
        return r.json()

    async def account(self) -> dict: return await self._call("GET", "/account")
    async def positions(self) -> dict: return await self._call("GET", "/positions")
    async def closed(self, ticket: int) -> dict: return await self._call("GET", f"/closed/{ticket}")
    async def order(self, body: dict) -> dict: return await self._call("POST", "/order", body)
    async def modify(self, ticket: int, sl: float) -> dict: return await self._call("POST", f"/positions/{ticket}/modify", {"sl": sl})
    async def set_tp(self, ticket: int, tp: float) -> dict: return await self._call("POST", f"/positions/{ticket}/modify", {"tp": tp})
    async def close(self, ticket: int) -> dict: return await self._call("POST", f"/positions/{ticket}/close")
    async def cancel(self, ticket: int) -> dict: return await self._call("POST", f"/orders/{ticket}/cancel")

    async def aclose(self) -> None:
        if self.client:
            await self.client.aclose()


def _utc(d: datetime | None) -> datetime | None:
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


class Executor:
    def __init__(self, sf, trader: BridgeTrader, md=None, notifier=None, tz: str = "Africa/Lagos"):
        self.sf, self.trader, self.md, self.notifier = sf, trader, md, notifier
        self.tz = ZoneInfo(tz)
        self._checked: dict[int, int] = {}
        self._plans: dict[int, dict | None] = {}      # trade id -> strategy_exits() or None (auto-trading settings)
        self._why: str | None = None          # reason given to closes found during a kill   # trade id -> last exit_tf candle checked for a CHOCH

    # ------------------------------------------------------------ state & audit
    def state(self, db) -> ExecState:
        st = db.get(ExecState, 1)
        if st is None:
            st = ExecState(id=1, settings=ExecSettings().model_dump())
            db.add(st)
            db.flush()
        return st

    def settings(self) -> ExecSettings:
        """The settings in force: the saved ones, or Claude's while that preset is on."""
        return self.saved_settings().effective()

    def saved_settings(self) -> ExecSettings:
        with self.sf() as db:
            st = self.state(db)
            db.commit()
            return ExecSettings.model_validate({**ExecSettings().model_dump(), **(st.settings or {})})

    def audit(self, action: str, message: str, ok: bool = True, symbol=None, signal_id=None, trade_id=None, **detail):
        with self.sf() as db:
            db.add(ExecLog(action=action, ok=ok, symbol=symbol, signal_id=signal_id, trade_id=trade_id,
                           message=message, detail=detail))
            db.commit()
        (log.info if ok else log.warning)("exec %s %s: %s", action, symbol or "", message)

    async def _notify(self, text: str) -> None:
        if self.notifier is not None and getattr(self.notifier, "telegram_enabled", False):
            try:
                await self.notifier.send_telegram(text)
            except Exception:   # never let a notification failure affect trading
                log.exception("telegram notify failed")

    def _day_start(self, now: datetime) -> datetime:
        local = now.astimezone(self.tz)
        return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)

    # ------------------------------------------------------------ new signals
    async def on_published(self, published: list[dict], now: datetime | None = None) -> list[dict]:
        cfg = self.settings()
        if not cfg.enabled or not published:
            return []
        out = []
        for p in published:
            if p.get("signal_id"):
                out.append(await self.execute(p["signal_id"], now))
        return out

    async def execute(self, signal_id: int, now: datetime | None = None) -> dict:
        now = now or datetime.now(timezone.utc)
        cfg = self.settings()

        def skip(reason: str, ok: bool = True, **kw) -> dict:
            self.audit("skip", reason, ok=ok, symbol=kw.pop("symbol", None), signal_id=signal_id, **kw)
            return {"signal_id": signal_id, "status": "skipped", "reason": reason}

        with self.sf() as db:
            st = self.state(db)
            killed, armed = st.killed, st.live_armed
            sig = db.get(Signal, signal_id)
            if sig is None:
                return skip("signal not found", ok=False)
            sym = sig.symbol
            if db.scalar(select(AutoTrade.id).where(AutoTrade.signal_id == signal_id)):
                return {"signal_id": signal_id, "status": "skipped", "reason": "already executed"}
            data = {c: getattr(sig, c) for c in ("direction", "order_type", "entry", "stop", "tp1", "tp2", "tp3",
                                                 "score", "status", "simulated", "created_at", "expires_at")}
            pl = sig.payload or {}
            data["tp_capped"] = pl.get("tp_capped")
            data["confirmed"] = pl.get("status") == "actionable"
            data["min_rr"] = pl.get("min_rr_required", pl.get("min_rr"))
            data["strategy"] = strategy_key(sig.setup_type, pl)
            data["rsi_h1"], data["rsi_state"] = pl.get("rsi_h1"), pl.get("rsi_state")
            data["size_mult"] = float(pl.get("size_mult") or 1.0)
            data["loss_streak"] = pl.get("loss_streak")
            data["condition"], data["session"] = pl.get("market_condition"), sig.session
            data["plan"] = (strategy_exits(pl, sig.entry, sig.stop, [sig.tp1, sig.tp2, sig.tp3])
                            if pl.get("follow_exits") else None)
            day = self._day_start(now)
            # Profit already taken at TP1 today by trades that are still open.
            banked = db.scalar(select(func.sum(AutoTradePart.profit)).join(AutoTrade, AutoTradePart.trade_id == AutoTrade.id)
                               .where(AutoTrade.status == "open", AutoTradePart.closed_at >= day)) or 0.0
            today = db.scalars(select(AutoTrade).where(AutoTrade.created_at >= day,
                                                       AutoTrade.status.notin_(("rejected",)))).all()
            working = db.scalars(select(AutoTrade).where(AutoTrade.status.in_(WORKING))).all()
            closed_today = db.scalars(select(AutoTrade).where(AutoTrade.closed_at >= day)
                                      .order_by(AutoTrade.closed_at.desc())).all()
            profits_today = [t.profit or 0 for t in closed_today]     # most recent first
            realised = sum(profits_today) + banked
            db.commit()

        if not cfg.enabled:
            return skip("auto-execution is switched off", symbol=sym)
        if killed:
            return skip("kill switch is engaged", symbol=sym)
        if data["simulated"]:
            return skip("signal came from simulated data; never executed", ok=False, symbol=sym)
        _inst = INSTRUMENTS.get(sym)
        if _inst is not None and _inst.is_exchange_futures:
            return skip("exchange futures signals are alerts only: auto-trading runs through your MT5 broker", symbol=sym)
        if not cfg.symbol_allowed(sym):
            if cfg.all_symbols:
                return skip(f"{sym} is a commodity: tick Include commodities under Settings to auto-trade it", symbol=sym)
            return skip(f"{sym} is not on the list of pairs eligible for auto-trading", symbol=sym)
        why = cfg.strategy_block(sym, data["strategy"])
        if why:
            return skip(why, symbol=sym)
        blocked = cfg.time_block(now, self.tz)
        if blocked:
            return skip(blocked, symbol=sym)
        if not data["confirmed"]:
            return skip("setup is still waiting for its entry confirmation; auto-trading only takes confirmed "
                        "setups (a later scan publishes it again once confirmation prints)", symbol=sym)
        # A market signal is published as "triggered" (it fills at once); a limit or stop signal is "pending" until filled.
        fresh = "triggered" if data["order_type"] == "market" else "pending"
        if data["status"] != fresh:
            return skip(f"signal is {data['status']}, not {fresh}", symbol=sym)
        need = cfg.min_score_for(data["strategy"])
        if data["score"] < need:
            whose = f" for {strategy_label(data['strategy'])}" if data["strategy"] in cfg.strategy_min_scores else ""
            return skip(f"score {data['score']} below the execution minimum {need:g}{whose}", symbol=sym)
        if cfg.skip_stretched:
            if data["rsi_state"] is None:
                return skip("H1 RSI is unknown for this signal, and auto-trading skips overbought buys and "
                            "oversold sells", symbol=sym)
            if stretched_against(data["direction"], data["rsi_state"]):
                return skip(f"{sym} is {data['rsi_state']} (H1 RSI {data['rsi_h1']:.0f}): auto-trading skips "
                            f"{data['direction']} signals here", symbol=sym)
        learned = adaptive.check(self.sf, data["strategy"], data["condition"], data["session"])
        if learned and learned[0] == adaptive.SKIP:
            return skip(f"learned adjustment you approved: {learned[1]}", symbol=sym)
        age = now - _utc(data["created_at"])
        if age > timedelta(minutes=cfg.max_signal_age_min):
            return skip(f"signal is {int(age.total_seconds() // 60)} min old (max {cfg.max_signal_age_min})", symbol=sym)
        if _utc(data["expires_at"]) <= now:
            return skip("signal has expired", symbol=sym)
        if not data["stop"]:
            return skip("signal has no stop-loss; never executed", ok=False, symbol=sym)
        if len(today) >= cfg.max_trades_per_day:
            return skip(f"daily trade limit reached ({cfg.max_trades_per_day})", symbol=sym)
        if len(working) >= cfg.max_open_trades:
            return skip(f"open trade limit reached ({cfg.max_open_trades})", symbol=sym)
        if any(t.symbol == sym for t in working):
            return skip(f"already have a working {sym} trade", symbol=sym)

        try:
            acc = await self.trader.account()
            live_pos = (await self.trader.positions())["positions"]
        except BridgeError as exc:
            return skip(f"bridge unavailable: {exc}", ok=False, symbol=sym)
        if not acc.get("demo") and not armed:
            return skip("account is real-money and live trading is not armed", ok=False, symbol=sym)
        if not acc.get("trading_enabled_on_bridge"):
            return skip("trading is switched off on the bridge (MT5_TRADING=on in mt5bridge/.env)", ok=False, symbol=sym)
        floating = sum(p["profit"] + p.get("swap", 0) for p in live_pos)
        limit = acc["balance"] * cfg.daily_loss_pct / 100
        if realised + floating <= -limit:
            return skip(f"daily loss limit reached ({realised + floating:.2f} vs -{limit:.2f})", symbol=sym)

        d = data
        sign = 1 if d["direction"] == "BUY" else -1
        risk_dist = abs(d["entry"] - d["stop"])
        # TP1 was moved in front of an H4/D1/W1 block (trade rules): aim there, not beyond the block.
        aim = exits.targets(cfg, d["direction"], d["entry"], d["stop"], [d["tp1"], d["tp2"], d["tp3"]],
                            bool(d.get("tp_capped")), d.get("plan"))
        tp = aim.final
        kind = d["order_type"] if d["order_type"] in ("limit", "stop") else "market"
        inst = INSTRUMENTS.get(sym)
        if kind == "market" and self.md is not None and inst is not None:
            try:
                q = await self.md.quote(inst)
                px = q.ask if sign > 0 else q.bid
                drift = (px - d["entry"]) * sign / risk_dist if risk_dist else 0
                if drift > cfg.max_entry_drift_r:
                    return skip(f"price already {drift:.2f}R past the planned entry (max {cfg.max_entry_drift_r}R)", symbol=sym)
                if (px - d["stop"]) * sign <= 0:
                    return skip("price is already beyond the stop-loss", symbol=sym)
                # TP1 R:R from the price the order will actually fill at, not from the planned entry:
                # the same minimum the setup had to meet when it was published.
                rr_now = (d["tp1"] - px) * sign / ((px - d["stop"]) * sign)
                if d.get("min_rr") and rr_now < d["min_rr"]:
                    return skip(f"TP1 R:R at the current price is 1:{rr_now:.2f}, below the setup's minimum "
                                f"1:{d['min_rr']:g}", symbol=sym)
            except Exception as exc:
                return skip(f"no fresh quote: {exc}", ok=False, symbol=sym)

        size = min(max(d.get("size_mult") or 1.0, 0.0), 1.0)
        rule = d.get("loss_streak") or {}
        if rule.get("after") and rule.get("action") in ("half_size", "stop"):
            streak = 0
            for pr in profits_today:
                if pr < 0:
                    streak += 1
                else:
                    break
            if streak >= rule["after"]:
                if rule["action"] == "stop":
                    return skip(f"{streak} losses in a row today: this strategy stops for the day", symbol=sym)
                size *= 0.5
        if learned:
            size *= adaptive.SIZE[learned[0]]
        risk_money = cfg.risk_money(acc["balance"], size)
        client_id = f"s{signal_id}"
        with self.sf() as db:
            t = AutoTrade(signal_id=signal_id, client_id=client_id, created_at=now, symbol=sym, direction=d["direction"], kind=kind,
                          account="demo" if acc.get("demo") else "live", entry=d["entry"], stop=d["stop"],
                          current_stop=d["stop"], tp=tp, risk_money=risk_money, expires_at=d["expires_at"])
            db.add(t)
            db.commit()
            tid = t.id
        body = {"symbol": sym, "side": d["direction"], "kind": kind, "sl": d["stop"], "tp": tp,
                "risk_money": risk_money, "client_id": client_id}
        if cfg.max_risk_amount:
            body["max_risk_money"] = cfg.max_risk_amount
        if kind != "market":
            body["price"] = d["entry"]
        if aim.part is not None:
            body |= {"tp1": aim.part, "tp1_pct": cfg.partial_tp1_pct}
        try:
            res = await self.trader.order(body)
        except BridgeError as exc:
            with self.sf() as db:
                t = db.get(AutoTrade, tid)
                t.status, t.error = "rejected", str(exc)
                db.commit()
            self.audit("order_rejected", str(exc), ok=False, symbol=sym, signal_id=signal_id, trade_id=tid, request=body)
            await self._notify(f"⚠️ Auto-trade {sym} {d['direction']} was refused: {exc}")
            return {"signal_id": signal_id, "status": "rejected", "reason": str(exc)}
        with self.sf() as db:
            t = db.get(AutoTrade, tid)
            t.volume = res.get("volume")
            t.risk_money = res.get("risk_money") or risk_money
            if kind == "market":
                t.status, t.position_ticket, t.opened_at = "open", res.get("position") or res.get("order"), now
                t.entry = res.get("price") or t.entry
                self._journal_open(db, t)
            else:
                t.status, t.order_ticket = "pending", res.get("order")
            split = res.get("split")
            if split:
                db.add(AutoTradePart(trade_id=tid, tp=aim.part, signal_tp=d["tp1"],
                                     limit_tp=aim.part if aim.capped else None, volume=split["volume"],
                                     ticket=split.get("position") or split.get("order")))
            db.commit()
            vol, entry, status = t.volume, t.entry, t.status
        tp_text = f"TP {tp}"
        if split:
            tp_text = (f"TP {aim.part:.6g} for {split['volume']} lots"
                       f"{f' (TP1 limited to {cfg.tp1_max_r:g}R)' if aim.capped else ''}, then {tp} for the rest")
        elif aim.part is not None:
            tp_text += " for the whole position, not split at TP1: " + (
                res.get("split_note") or "the MT5 bridge is an older version; update and restart it")
        if learned:
            tp_text += f". Half size, a learned adjustment you approved: {learned[1]}"
        self.audit("order_placed", f"{kind} {d['direction']} {vol} lots at {entry}, SL {d['stop']}, {tp_text}",
                   symbol=sym, signal_id=signal_id, trade_id=tid, response=res, account=acc.get("server"),
                   demo=acc.get("demo"))
        await self._notify(f"🤖 Auto-trade {'(DEMO) ' if acc.get('demo') else '(LIVE) '}{sym} {d['direction']} "
                           f"{kind}: {vol} lots at {entry}, SL {d['stop']}, {tp_text}, risk {t.risk_money}")
        return {"signal_id": signal_id, "status": status, "trade_id": tid}

    def _journal_open(self, db, t: AutoTrade) -> None:
        ex = ExecutedTrade(signal_id=t.signal_id, symbol=t.symbol, direction=t.direction, opened_at=t.opened_at,
                           entry=t.entry, stop=t.stop, lots=t.volume or 0,
                           notes=f"Auto-executed on MT5 {t.account} account, ticket {t.position_ticket}")
        db.add(ex)
        db.flush()
        t.executed_id = ex.id

    # ------------------------------------------------------------ management
    async def manage(self, now: datetime | None = None) -> list[dict]:
        """Every minute: track fills and closes, cancel expired orders, breakeven, change-of-direction exits."""
        now = now or datetime.now(timezone.utc)
        with self.sf() as db:
            trades = db.scalars(select(AutoTrade).where(AutoTrade.status.in_(("pending", "open")))).all()
            ids = [t.id for t in trades]
            db.commit()
        if not ids:
            return []
        cfg = self.settings()
        try:
            book = await self.trader.positions()
        except BridgeError as exc:
            self.audit("manage_failed", f"cannot read positions: {exc}", ok=False)
            return []
        pos_by_comment = {p["comment"]: p for p in book["positions"]}
        pos_by_ticket = {p["ticket"]: p for p in book["positions"]}
        orders = {o["ticket"]: o for o in book["orders"]}
        events = []
        for tid in ids:
            with self.sf() as db:
                t = db.get(AutoTrade, tid)
                snap = {c: getattr(t, c) for c in ("status", "kind", "client_id", "order_ticket", "position_ticket", "symbol",
                                                   "direction", "entry", "stop", "current_stop", "expires_at",
                                                   "opened_at", "breakeven_at", "signal_id", "created_at", "volume")}
                part = db.scalar(select(AutoTradePart).where(AutoTradePart.trade_id == tid))
                snap["part"] = {c: getattr(part, c) for c in ("tp", "volume", "ticket", "closed_at", "exit_price",
                                                              "profit")} if part else None
                db.commit()
            try:
                pos = pos_by_ticket.get(snap["position_ticket"]) or pos_by_comment.get(f"ti:{snap['client_id']}")
                part = snap["part"] and (pos_by_ticket.get(snap["part"]["ticket"])
                                         or pos_by_comment.get(f"ti:{snap['client_id']}:tp1"))
                # Its orders still waiting to fill, the TP1 part first: if a cancel fails halfway, the main order
                # is still there and the next minute tries again.
                waiting = [n for n in (snap["part"] and snap["part"]["ticket"], snap["order_ticket"]) if n in orders]
                if snap["status"] == "pending":
                    ev = await self._manage_pending(tid, snap, pos, part, waiting, now)
                else:
                    ev = await self._manage_open(tid, snap, pos, part, waiting, cfg, now)
            except BridgeError as exc:
                self.audit("manage_failed", str(exc), ok=False, symbol=snap["symbol"], trade_id=tid)
                ev = None
            if ev:
                events.append(ev)
        return events

    async def _manage_pending(self, tid, s, pos, part, waiting, now):
        filled = pos or part
        if filled:   # the limit or stop order filled
            with self.sf() as db:
                t = db.get(AutoTrade, tid)
                t.status, t.entry = "open", filled["price_open"]
                t.position_ticket = pos["ticket"] if pos else s["order_ticket"]     # MT5 names a position after its order
                if not s["part"]:
                    t.volume = pos["volume"]
                t.opened_at = datetime.fromisoformat(filled["opened"]) if filled.get("opened") else now
                self._journal_open(db, t)
                db.commit()
            self.audit("filled", f"{s['kind']} order filled at {filled['price_open']}", symbol=s["symbol"], trade_id=tid,
                       signal_id=s["signal_id"])
            return {"trade_id": tid, "event": "filled"}
        if s["order_ticket"] not in waiting:
            await self._leave([], waiting)
            self._set(tid, status="cancelled", closed_at=now, close_reason="order no longer in MT5 (removed outside the platform)")
            self.audit("order_gone", "pending order disappeared from MT5", ok=False, symbol=s["symbol"], trade_id=tid)
            return {"trade_id": tid, "event": "cancelled"}
        if s["expires_at"] and _utc(s["expires_at"]) <= now:
            await self._leave([], waiting)
            self._set(tid, status="expired", closed_at=now, close_reason="signal expired before the order filled")
            self.audit("cancelled", f"{s['kind']} order cancelled at signal expiry", symbol=s["symbol"], trade_id=tid)
            return {"trade_id": tid, "event": "expired"}
        return None

    async def _leave(self, live: list[dict], waiting: list[int]) -> None:
        """Cancel a trade's unfilled orders and close its open positions."""
        for ticket in waiting:
            await self.trader.cancel(ticket)
        for p in live:
            await self.trader.close(p["ticket"])

    async def _part_result(self, tid: int, s: dict) -> dict | None:
        """The TP1 part's result once MT5 has closed it (saved the first time), else None."""
        part = s["part"]
        if part is None:
            return None
        if part["closed_at"] is None:
            res = await self.trader.closed(part["ticket"])
            if not res.get("closed"):
                return None
            part |= {"closed_at": datetime.fromisoformat(res["closed_at"]) if res.get("closed_at") else datetime.now(timezone.utc),
                     "exit_price": res.get("exit_price"), "profit": res.get("profit")}
            with self.sf() as db:
                row = db.scalar(select(AutoTradePart).where(AutoTradePart.trade_id == tid))
                row.closed_at, row.exit_price, row.profit = part["closed_at"], part["exit_price"], part["profit"]
                db.commit()
        sign = 1 if s["direction"] == "BUY" else -1
        near = abs(s["entry"] - s["stop"]) * 0.1
        return part | {"at_tp1": part["exit_price"] is not None and (part["exit_price"] - part["tp"]) * sign >= -near}

    async def _part_closed(self, tid: int, s: dict) -> dict | None:
        """The TP1 part has left MT5 while the rest is still open: record it. Never stops the rest being managed."""
        try:
            done = await self._part_result(tid, s)
        except BridgeError as exc:
            self.audit("manage_failed", str(exc), ok=False, symbol=s["symbol"], trade_id=tid)
            return None
        if done is None:
            return None
        what = "TP1 reached" if done["at_tp1"] else "part of the position closed in MT5"
        text = f"{what}: {done['volume']} lots closed at {done['exit_price']}, P/L {done['profit']}. The rest stays open."
        self.audit("tp1_part", text, symbol=s["symbol"], trade_id=tid, signal_id=s["signal_id"])
        await self._notify(f"🎯 Auto-trade {s['symbol']}: {text}")
        return {"trade_id": tid, "event": "tp1_part", "profit": done["profit"]}

    def _plan(self, tid: int, signal_id: int | None) -> dict | None:
        """The strategy's own exits for this trade, if its strategy has auto-trading follow them."""
        if tid not in self._plans:
            plan = None
            if signal_id:
                with self.sf() as db:
                    sig = db.get(Signal, signal_id)
                    if sig is not None and (sig.payload or {}).get("follow_exits"):
                        plan = strategy_exits(sig.payload, sig.entry, sig.stop, [sig.tp1, sig.tp2, sig.tp3])
                    db.commit()
            self._plans[tid] = plan
        return self._plans[tid]

    async def _manage_open(self, tid, s, pos, part, waiting, cfg: ExecSettings, now):
        live = [p for p in (pos, part) if p]
        if not live and not waiting:
            return await self._record_close(tid, s, now)
        ev = None
        if s["part"] and not part and s["part"]["closed_at"] is None and s["part"]["ticket"] not in waiting:
            ev = await self._part_closed(tid, s)
        if waiting and (not live or (s["expires_at"] and _utc(s["expires_at"]) <= now)):
            await self._leave([], waiting)      # one half filled and the other never did
            self.audit("cancelled", f"unfilled half of the {s['kind']} order cancelled", symbol=s["symbol"], trade_id=tid)
            waiting = []
        if not live:
            return ev
        plan = self._plan(tid, s["signal_id"])
        sign = 1 if s["direction"] == "BUY" else -1
        risk = abs(s["entry"] - s["stop"])
        price = live[0]["price_current"]
        # 0) end of the trading day (trade rules)
        inst = INSTRUMENTS.get(s["symbol"])
        start = s["opened_at"] or s.get("created_at")
        own = bool(plan and plan["fixed_exits"])         # closed only by the strategy's own rules
        if not own and cfg.claude_preset:
            cfg = self.saved_settings()     # a trade opened before Claude's preset was switched on keeps your exits
        if inst is not None and start is not None and not own:
            from .engine import trade_rules
            cb = trade_rules.load(self.sf).close_by(inst, _utc(start))
            if cb is not None and now >= cb:
                reason = "closed before the end of the trading day (17:00 New York)"
                await self._leave(live, waiting)
                self.audit("exit_eod", reason, symbol=s["symbol"], trade_id=tid, price=price)
                await self._notify(f"🕔 Auto-trade {s['symbol']} {reason}.")
                return await self._record_close(tid, s, now, reason=reason)
        # 0b) the strategy's own time stop (when auto-trading follows the strategy's exits)
        if plan and plan["close_by"] is not None and now >= plan["close_by"]:
            reason = plan["close_reason"]
            await self._leave(live, waiting)
            self.audit("exit_time", reason, symbol=s["symbol"], trade_id=tid, price=price)
            await self._notify(f"⏱ Auto-trade {s['symbol']} closed: {reason}")
            return await self._record_close(tid, s, now, reason=reason)
        # 0c) the strategy's own exit rule, once per hour while the market is open
        if plan and plan["exit_rule"] == claude_picks.EXIT_RULE and self.md is not None and inst is not None \
                and s["opened_at"] and market_open(inst, now) and self._checked.get(tid) != int(now.timestamp()) // 3600:
            try:
                d1 = await self.md.candles(inst, "D1", 40)
            except DataUnavailable as exc:      # the stop is at the broker; look again next minute
                log.warning("exit rule for %s not checked: %s", s["symbol"], exc)
                return ev
            if any(_utc(s["opened_at"]) < x <= now for x in claude_picks.rule_exits(d1.df)):
                await self._leave(live, waiting)
                self.audit("exit_rule", claude_picks.EXIT_REASON, symbol=s["symbol"], trade_id=tid, price=price)
                await self._notify(f"✅ Auto-trade {s['symbol']} closed: {claude_picks.EXIT_REASON}")
                return await self._record_close(tid, s, now, reason=claude_picks.EXIT_REASON)
            self._checked[tid] = int(now.timestamp()) // 3600
        # 1) change of direction
        tf_s = {"M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400}[cfg.exit_tf]
        bucket = int(now.timestamp()) // tf_s     # check once per newly closed candle
        if cfg.exit_on_choch and not own and self.md is not None and s["opened_at"] and self._checked.get(tid) != bucket:
            self._checked[tid] = bucket
            reason = await self._direction_change(s, cfg.exit_tf)
            if reason:
                try:
                    await self._leave(live, waiting)
                except BridgeError:
                    self._checked.pop(tid, None)       # try again next minute, not at the next candle
                    raise
                self.audit("exit_choch", reason, symbol=s["symbol"], trade_id=tid, price=price)
                await self._notify(f"↩️ Auto-trade {s['symbol']} closed early: {reason}")
                return await self._record_close(tid, s, now, reason=reason)
        # 2) breakeven: at the strategy's own trigger when auto-trading follows its exits, else the setting
        be_at = (plan["be_r"] or 0) if plan else cfg.breakeven_at_r
        if be_at > 0 and not s["breakeven_at"] and risk > 0:
            r_now = (price - s["entry"]) * sign / risk
            if r_now >= be_at:
                inst = INSTRUMENTS.get(s["symbol"])
                pip = inst.pip_size if inst else 0.0
                spread = 0.0
                if self.md is not None and inst is not None:
                    try:
                        q = await self.md.quote(inst)
                        spread = q.ask - q.bid
                    except Exception:
                        pass
                new_sl = s["entry"] + sign * (spread + cfg.breakeven_buffer_pips * pip)
                behind = [p for p in live if (p.get("sl") or s["current_stop"]) is None
                          or (new_sl - (p.get("sl") or s["current_stop"])) * sign > 0]
                if behind:
                    for p in behind:
                        await self.trader.modify(p["ticket"], new_sl)
                    self._set(tid, current_stop=new_sl, breakeven_at=now)
                    self.audit("breakeven", f"stop moved to {new_sl:.6g} at +{r_now:.2f}R", symbol=s["symbol"], trade_id=tid)
                    await self._notify(f"🛡 Auto-trade {s['symbol']}: stop moved to breakeven ({new_sl:.6g}).")
                    return {"trade_id": tid, "event": "breakeven"}
                self._set(tid, breakeven_at=now)
        return ev

    async def _direction_change(self, s, tf: str) -> str | None:
        inst = INSTRUMENTS.get(s["symbol"])
        if inst is None:
            return None
        cs = await self.md.candles(inst, tf, 300)   # completed candles only
        st = structure.analyse(cs.df)
        against = "bearish" if s["direction"] == "BUY" else "bullish"
        opened = _utc(s["opened_at"])
        for e in reversed(st.events):
            if e.kind == "CHOCH" and e.direction == against and pd.Timestamp(e.time).to_pydatetime() >= opened:
                return f"{tf} CHOCH {against} at {e.level:.6g} (closed candle {e.time})"
        return None

    async def _record_close(self, tid, s, now, reason: str | None = None):
        self._plans.pop(tid, None)
        res = await self.trader.closed(s["position_ticket"]) if s["position_ticket"] else {"closed": False}
        part = await self._part_result(tid, s)
        exit_px, profit = res.get("exit_price"), res.get("profit")
        if part and exit_px is None:            # only the TP1 part ever filled, or the rest has no result yet
            exit_px = part["exit_price"]
        reason = reason or self._why
        if reason is None:
            if exit_px is not None and s["current_stop"] is not None and abs(exit_px - s["current_stop"]) <= abs(s["entry"] - s["stop"]) * 0.1:
                reason = "stop-loss" + (" (breakeven)" if s["breakeven_at"] else "")
            else:
                reason = "take-profit or closed in MT5"
        if part:
            if part["at_tp1"]:
                share = f"{part['volume'] / s['volume'] * 100:.0f}% " if s["volume"] else "part "
                reason = f"{share}closed at TP1; the rest: {reason}"
            # One result for the whole trade: total profit, and the average exit price by lots.
            profit = round((profit or 0) + (part["profit"] or 0), 2)
            rest = (s["volume"] or 0) - part["volume"]
            if res.get("closed") and res.get("exit_price") is not None and part["exit_price"] is not None and rest > 0:
                exit_px = round((res["exit_price"] * rest + part["exit_price"] * part["volume"]) / s["volume"], 6)
        closed_at = datetime.fromisoformat(res["closed_at"]) if res.get("closed_at") else now
        with self.sf() as db:
            t = db.get(AutoTrade, tid)
            t.status, t.closed_at, t.exit_price, t.profit, t.close_reason = "closed", closed_at, exit_px, profit, reason
            if t.executed_id:
                ex = db.get(ExecutedTrade, t.executed_id)
                ex.closed_at, ex.exit_price, ex.pnl = closed_at, exit_px, profit
            db.commit()
        self.audit("closed", f"{reason}; P/L {profit}", symbol=s["symbol"], trade_id=tid, result=res)
        return {"trade_id": tid, "event": "closed", "profit": profit}

    async def set_tp1(self, tid: int, use: str) -> float:
        """On an open trade, close the TP1 part at the signal's own TP1 ("signal") or at the R limit ("limit")."""
        with self.sf() as db:
            t = db.get(AutoTrade, tid)
            part = db.scalar(select(AutoTradePart).where(AutoTradePart.trade_id == tid))
            if t is None:
                raise LookupError("trade not found")
            if t.status != "open":
                raise ValueError(f"TP1 can be changed while the trade is open; this one is {t.status}")
            if part is None or part.limit_tp is None:
                raise ValueError("this trade's TP1 is not limited, so there is nothing to switch")
            if part.closed_at is not None:
                raise ValueError("the TP1 part has already closed")
            tp, ticket, old, sym = part.signal_tp if use == "signal" else part.limit_tp, part.ticket, part.tp, t.symbol
            db.commit()
        if tp == old:
            return tp
        await self.trader.set_tp(ticket, tp)
        with self.sf() as db:
            db.scalar(select(AutoTradePart).where(AutoTradePart.trade_id == tid)).tp = tp
            db.commit()
        to = "the signal's own TP1" if use == "signal" else "back to the TP1 limit"
        self.audit("tp1_changed", f"TP1 moved from {old:.6g} to {tp:.6g} by you ({to})",
                   symbol=sym, trade_id=tid)
        return tp

    def _set(self, tid: int, **kw) -> None:
        with self.sf() as db:
            t = db.get(AutoTrade, tid)
            for k, v in kw.items():
                setattr(t, k, v)
            db.commit()

    # ------------------------------------------------------------ kill switch
    async def kill(self, now: datetime | None = None) -> dict:
        now = now or datetime.now(timezone.utc)
        with self.sf() as db:
            st = self.state(db)
            st.killed, st.killed_at = True, now
            db.commit()
        self.audit("kill", "kill switch engaged: no new orders; closing platform trades")
        closed, errors = [], []
        try:
            book = await self.trader.positions()
        except BridgeError as exc:
            self.audit("kill_failed", f"could not reach the bridge to close trades: {exc}", ok=False)
            return {"killed": True, "closed": [], "errors": [str(exc)]}
        for o in book["orders"]:
            try:
                await self.trader.cancel(o["ticket"])
                closed.append(o["ticket"])
            except BridgeError as exc:
                errors.append(str(exc))
        for p in book["positions"]:
            try:
                await self.trader.close(p["ticket"])
                closed.append(p["ticket"])
            except BridgeError as exc:
                errors.append(str(exc))
        with self.sf() as db:
            for t in db.scalars(select(AutoTrade).where(AutoTrade.status == "pending")).all():
                t.status, t.closed_at, t.close_reason = "cancelled", now, "kill switch"
            db.commit()
        self._why = "kill switch"
        try:
            await self.manage(now)   # records the closes with their P/L
        finally:
            self._why = None
        self.audit("kill_done", f"cancelled/closed {len(closed)}; errors {len(errors)}", ok=not errors, errors=errors)
        await self._notify(f"🛑 Kill switch: {len(closed)} orders/positions cancelled or closed.")
        return {"killed": True, "closed": closed, "errors": errors}

    def resume(self) -> None:
        with self.sf() as db:
            st = self.state(db)
            st.killed, st.killed_at = False, None
            db.commit()
        self.audit("resume", "kill switch released")

    def arm_live(self, arm: bool, confirmation: str | None, now: datetime | None = None) -> None:
        if arm and (confirmation or "").strip() != LIVE_CONFIRMATION:
            raise ValueError(f'type "{LIVE_CONFIRMATION}" to arm live trading')
        with self.sf() as db:
            st = self.state(db)
            st.live_armed, st.live_armed_at = arm, (now or datetime.now(timezone.utc)) if arm else None
            db.commit()
        self.audit("live_armed" if arm else "live_disarmed",
                   "live (real-money) execution armed" if arm else "live execution disarmed")

    def rename_strategy(self, old: str, new: str) -> None:
        """A custom strategy was renamed: carry it over in the auto-trading strategy choice and minimum scores."""
        cfg = self.saved_settings()
        sub = lambda keys: [new if k == old else k for k in keys]   # noqa: E731
        changes = {"strategies": sub(cfg.strategies),
                   "pair_strategies": {p: sub(ks) for p, ks in cfg.pair_strategies.items()},
                   "strategy_min_scores": {new if k == old else k: v for k, v in cfg.strategy_min_scores.items()}}
        if any(v != getattr(cfg, k) for k, v in changes.items()):
            self.update_settings(changes)
        adaptive.rename_strategy(self.sf, old, new)

    def update_settings(self, changes: dict) -> ExecSettings:
        cur = self.saved_settings().model_dump()
        new = ExecSettings.model_validate({**cur, **changes})
        with self.sf() as db:
            self.state(db).settings = new.model_dump()
            db.commit()
        diff = {k: [cur[k], v] for k, v in new.model_dump().items() if cur.get(k) != v}
        if diff:
            self.audit("settings", "settings changed: " + ", ".join(f"{k} {a} -> {b}" for k, (a, b) in diff.items()), changes=diff)
        return new
