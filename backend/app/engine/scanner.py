"""Hourly scan cycle: data -> validation -> scanner -> strength -> MTF -> setups -> score -> publish."""
from __future__ import annotations

import asyncio
import dataclasses
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..analysis import indicators, levels as levels_mod
from ..analysis.mtf import analyse_frames
from ..analysis.structure import analyse as analyse_structure
from ..config import Settings
from ..data.base import DataUnavailable, Quote, resample
from ..data.calendar import Calendar
from ..data.news import news_alignment
from ..data.service import MarketData, check_fresh, check_quote
from ..db.models import InstrumentSnapshot, ScanRun, Signal, SignalEvent
from ..instruments import INSTRUMENTS, Instrument, core_instruments, fx_pairs
from . import claude_picks
from . import risk as risk_mod
from . import sessions, strength
from . import strategies as strategies_mod
from .setups import Context, Setup, generate, market_condition

log = logging.getLogger(__name__)
WAT = ZoneInfo("Africa/Lagos")
NO_SETUP_MESSAGE = "NO VALID TRADE SETUP. WAIT FOR BETTER MARKET CONDITIONS."


def _confirmed(sig) -> bool:
    """A published signal whose setup had its entry confirmation (status actionable)."""
    return (sig.payload or {}).get("status", "actionable") == "actionable"


def _idea(x) -> tuple:
    """Same instrument, direction and strategy: a later confirmed setup replaces an unconfirmed one."""
    return (x.symbol, x.direction, x.setup_type)


@dataclass
class InstState:
    inst: Instrument
    frames: dict[str, pd.DataFrame] = field(default_factory=dict)
    quote: object | None = None
    provider: str | None = None
    simulated: bool = False
    status: str = "ok"
    row: dict = field(default_factory=dict)


def cycle_key(now: datetime) -> str:
    return now.astimezone(WAT).strftime("%Y-%m-%dT%H")


def risk_config(settings: Settings, overrides: dict | None = None) -> risk_mod.RiskConfig:
    base = {k: getattr(settings, k) for k in risk_mod.RiskConfig.__dataclass_fields__ if hasattr(settings, k)}
    base.update(overrides or {})
    return risk_mod.RiskConfig(**base)


class Scanner:
    def __init__(self, settings: Settings, md: MarketData, calendar: Calendar, session_factory, notifier=None,
                 ai=None, news=None, futures=None):
        self.s = settings
        self.futures = futures   # data.futures.FuturesUniverse, or None
        self.md = md
        self.calendar = calendar
        self.sf = session_factory
        self.notifier = notifier
        self.ai = ai
        self.news = news

    # ---------------------------------------------------------------- stage 1
    async def _stage1(self, st: InstState, now: datetime) -> None:
        inst = st.inst
        if not self.md.chain(inst):
            st.status = "no_provider"
            return
        if not sessions.market_open(inst, now):
            st.status = "market_closed"
            await self._closed_snapshot(st)
            return
        try:
            h1, d1 = await asyncio.gather(self.md.candles(inst, "H1", 600), self.md.candles(inst, "D1", 300))
            q = await self.md.quote(inst)
        except DataUnavailable as exc:
            st.status = f"data_error: {exc}"[:200]
            return
        for cs in (h1, d1):
            stale = check_fresh(cs, now, True, weekend_gap=not inst.trades_24_7)
            if stale:
                st.status = f"stale: {stale}"
                return
        qs = check_quote(q, now)
        if qs:
            st.status = f"stale: {qs}"
            return
        st.frames = {"H1": h1.df, "D1": d1.df}
        st.quote, st.provider, st.simulated = q, h1.provider, h1.simulated or d1.simulated

    async def _closed_snapshot(self, st: InstState) -> None:
        """Market closed: load the last completed candles for display and currency strength only.

        Nothing from a closed market is ever turned into a setup. The price shown is the last real
        quote (or the last candle close if the provider has none), and the row is tagged.
        """
        inst = st.inst
        try:
            h1, d1 = await asyncio.gather(self.md.candles(inst, "H1", 600), self.md.candles(inst, "D1", 300))
        except DataUnavailable:
            return   # keep status market_closed with no data
        try:
            q = await self.md.quote(inst)
        except DataUnavailable:
            last = h1.df.index[-1].to_pydatetime()
            close = float(h1.df["close"].iloc[-1])
            q = Quote(inst.symbol, close, close, last, h1.provider, tradeable=False)
        st.frames = {"H1": h1.df, "D1": d1.df}
        st.quote, st.provider, st.simulated = q, h1.provider, h1.simulated or d1.simulated

    def _scanner_row(self, st: InstState, report: dict, now: datetime) -> dict:
        inst, h1, d1 = st.inst, st.frames["H1"], st.frames["D1"]
        price = st.quote.mid
        ind_h1, ind_d1 = indicators.summary(h1), indicators.summary(d1)
        s_h1, s_d1 = analyse_structure(h1), analyse_structure(d1)
        chg = (price / float(h1["close"].iloc[-25]) - 1) * 100 if len(h1) > 25 else None
        vol_pct = (ind_d1["atr"] / price * 100) if ind_d1["atr"] else None
        diff = strength.differential(report, inst) if inst.is_fx else self._asset_diff(report, inst)
        tags = []
        direction = s_d1.trend if s_d1.trend == s_h1.trend else s_h1.trend if s_d1.trend == "ranging" else "mixed"
        adx = ind_h1.get("adx") or 0
        if direction in ("bullish", "bearish") and adx >= 25:
            tags.append("trending")
        tags.append({"bullish": "bullish", "bearish": "bearish"}.get(direction, "sideways"))
        if (ind_h1.get("atr_ratio") or 1) > 1.8:
            tags.append("unusual volatility")
        if ind_h1.get("macd_hist") and ind_h1["atr"] and abs(ind_h1["macd_hist"]) > 0.25 * ind_h1["atr"]:
            tags.append("strong momentum")
        last_ev = next((e for e in reversed(s_h1.events) if e.idx >= len(h1) - 3), None)
        if last_ev and last_ev.kind == "BOS":
            tags.append("potential breakout")
        if last_ev and last_ev.kind in ("CHOCH", "SWEEP"):
            tags.append("potential reversal")
        if self.calendar.risk_for(inst, now):
            tags.append("news event risk")
        suit = sessions.suitability(inst, now)
        # Preliminary opportunity score (0-100) used only to shortlist for deep analysis.
        align = 1.0 if s_d1.trend == s_h1.trend and s_d1.trend != "ranging" else 0.4 if direction != "mixed" else 0.0
        diff_term = min(abs(diff) / 60, 1.0) if diff is not None else 0.3
        diff_ok = diff is None or direction == "mixed" or (diff > 0) == (direction == "bullish")
        vr = ind_h1.get("atr_ratio") or 1.0
        vol_term = 1.0 if 0.7 <= vr <= 1.8 else 0.5
        pre = 100 * (0.35 * align + 0.2 * min(adx / 40, 1) + 0.2 * (diff_term if diff_ok else 0)
                     + 0.15 * suit["score"] + 0.10 * vol_term)
        return {
            "symbol": inst.symbol, "category": inst.category.value, "price": price,
            "spread_pips": round(st.quote.spread / inst.pip_size, 1) if st.quote.spread else None,
            "change_pct_24h": None if chg is None else round(chg, 3), "direction": direction,
            "trend_strength": round(max(s_h1.strength, min(adx / 50, 1)), 2),
            "volatility_pct": None if vol_pct is None else round(vol_pct, 3),
            "rel_volume": ind_h1.get("rel_volume"), "strength_diff": diff,
            "condition": market_condition({"H1": ind_h1}), "structure_h1": s_h1.trend, "structure_d1": s_d1.trend, "rsi_h1": ind_h1.get("rsi"),
            "best_sessions": suit["best_sessions"], "session_score": suit["score"],
            "tags": tags, "pre_score": round(pre, 1), "provider": st.provider, "simulated": st.simulated,
        }

    def min_score(self, inst: Instrument) -> float:
        return self.s.publish_min_score_crypto if inst.is_crypto else self.s.publish_min_score

    def publish_min(self, inst: Instrument, s: Setup) -> float:
        """The score this setup needs to be published. A minimum score set for its strategy under Auto-trading
        lowers the usual floor, so its signals can be traded; a higher one only limits trading, and the signal is
        still published. Exchange futures are never auto-traded, so they keep the usual floor."""
        floor = self.min_score(inst)
        if inst.is_exchange_futures:
            return floor
        return min(floor, getattr(self, "_strategy_scores", {}).get(strategies_mod.strategy_key(s.setup_type, {"strategy": s.strategy}), floor))

    def _pick(self, inst: Instrument, setups: list[Setup]) -> Setup | None:
        """One idea per instrument: the best-scoring setup that may be published, else the best one (for display).
        Without this a 70 from a strategy that needs 75 would hide a 60 from a strategy that needs 55."""
        ok = [s for s in setups if s.rejected_reason is None and s.score >= self.publish_min(inst, s)]
        if getattr(self, "_claude", False):     # auto-trading uses only Claude's strategies: never hide one of theirs
            ok.sort(key=lambda s: s.strategy not in claude_picks.KEYS)
        return ok[0] if ok else setups[0] if setups else None

    @staticmethod
    def _asset_diff(report: dict, inst: Instrument) -> float | None:
        """Metals/indices/crypto: a weak quote currency favours BUY."""
        q = report.get("heatmap", {}).get("24H", {}).get(inst.quote)
        return None if q is None else round(50 - q, 1)

    # ---------------------------------------------------------------- stage 2
    async def _stage2(self, st: InstState, now: datetime) -> None:
        inst = st.inst
        try:
            w1, mn1, m15, m5 = await asyncio.gather(
                self.md.candles(inst, "W1", 200), self.md.candles(inst, "MN1", 120),
                self.md.candles(inst, "M15", 500), self.md.candles(inst, "M5", 300))
        except DataUnavailable as exc:
            st.status = f"data_error(stage2): {exc}"[:200]
            return
        for cs in (m15, m5):
            stale = check_fresh(cs, now, True, weekend_gap=not inst.trades_24_7)
            if stale:
                st.status = f"stale: {stale}"
                return
        st.frames.update({"W1": w1.df, "MN1": mn1.df, "M15": m15.df, "M5": m5.df,
                          "H4": resample(st.frames["H1"], "H4", "H1"), "M30": resample(m15.df, "M30", "M15")})

    async def _related_markets(self, active, shortlist: list[InstState], ok: dict[str, InstState]) -> dict | None:
        """H1 and D1 candles of the markets MMXM continuation compares the shortlist with. Most were loaded by
        this scan already; the rest are fetched. A market without data is left out (no signal from it)."""
        from .mmxm import peer_symbols
        conf = active.to_config()
        need = {p for st in shortlist if st.status == "ok" for p in peer_symbols(conf, st.inst.symbol)}
        out = {p: {"H1": ok[p].frames["H1"], "D1": ok[p].frames["D1"]} for p in need if p in ok}

        async def fetch(p: str) -> None:
            try:
                h1, d1 = await asyncio.gather(self.md.candles(INSTRUMENTS[p], "H1", 600),
                                              self.md.candles(INSTRUMENTS[p], "D1", 300))
                out[p] = {"H1": h1.df, "D1": d1.df}
            except (DataUnavailable, KeyError) as exc:
                log.info("related market %s unavailable: %s", p, exc)
        await asyncio.gather(*(fetch(p) for p in need - set(out)))
        return out or None

    def _evaluate(self, st: InstState, report: dict, now: datetime, cfg: risk_mod.RiskConfig,
                  strategies=None) -> tuple[dict, list[Setup]]:
        inst = st.inst
        mtf = analyse_frames(st.frames)
        atr_d1 = mtf.indicators.get("D1", {}).get("atr") or float((st.frames["D1"]["high"] - st.frames["D1"]["low"]).mean())
        lvls = levels_mod.detect(inst, st.frames, mtf.structures, atr_d1, now)
        spread = st.quote.spread if st.quote.spread > 0 else None
        news_ctx = None
        if self.news is not None and mtf.bias != "neutral":
            items = self.news.recent(hours=24, symbol=inst.symbol)
            news_ctx = news_alignment(items, inst.symbol, "BUY" if mtf.bias == "bullish" else "SELL", now,
                                      st.frames["H1"]["close"], mtf.indicators.get("H1", {}).get("atr"))
        ctx = Context(inst=inst, mtf=mtf, levels=lvls, price=st.quote.mid, spread=spread, now=now,
                      session_label=sessions.session_label(now),
                      session_score=st.row.get("session_score", 0.5),
                      strength_diff=st.row.get("strength_diff"),
                      event_risk=self.calendar.risk_for(inst, now) if self.calendar.fetched_at else None,
                      calendar=(self.calendar.risk_for(inst, now, before_min=72 * 60, after_min=120)
                                if self.calendar.fetched_at else None),
                      cfg=cfg, simulated=st.simulated, news=news_ctx, rules=getattr(self, "_rules", None),
                      reaction=getattr(self, "_reaction", None),
                      peers=getattr(self, "_peers", None))
        setups = generate(ctx, st.frames, strategies)
        analysis = {"mtf": mtf.to_dict(), "levels": [lv.to_dict() for lv in lvls[:20]],
                    "indicators": mtf.indicators, "setups": [s.to_dict() for s in setups],
                    "event_risk": ctx.event_risk, "news": news_ctx}
        return analysis, setups

    # ---------------------------------------------------------------- run
    async def run(self, now: datetime | None = None, force: bool = False, symbols: list[str] | None = None,
                  setup_symbols: set[str] | None = None) -> dict:
        """setup_symbols: if given, only these may produce setups; the rest are analysed for display."""
        now = now or datetime.now(timezone.utc)
        key = cycle_key(now) + ("-manual-" + now.strftime("%M%S") if force else "")
        with self.sf() as db:
            run = ScanRun(cycle_key=key, sessions=sessions.active_sessions(now))
            db.add(run)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                log.info("scan %s already ran: skipping (idempotent)", key)
                return {"skipped": True, "cycle_key": key}
            run_id = run.id

        if self.calendar.fetched_at is None or (datetime.now(WAT) - self.calendar.fetched_at).total_seconds() > 3600:
            if self.s.calendar_provider:
                await self.calendar.refresh()
        if self.news is not None:
            try:
                await self.news.refresh()
            except Exception:
                log.exception("news refresh failed")

        cfg = risk_config(self.s)
        active = strategies_mod.load_active(self.sf)
        from . import trade_rules
        self._rules = trade_rules.load(self.sf)
        from ..execution import load_settings
        trading = load_settings(self.sf)
        self._strategy_scores, self._claude = trading.strategy_min_scores, trading.claude_preset
        # News Shock Retest's market reaction: DXY / US10Y / VIX from the MT5 broker, fetched once per scan.
        self._reaction = None
        if "news_shock_retest" in active.builtins or any(c.base == "news_shock_retest" for c in active.custom):
            from ..data import reaction as reaction_mod
            try:
                self._reaction = await reaction_mod.live(self.md)
            except Exception:
                log.exception("market reaction feeds failed")
        fut_cfg = None
        if symbols:
            insts = [INSTRUMENTS[s] for s in symbols]
        else:
            insts = core_instruments()
            if self.futures is not None:
                from ..data import futures as futures_mod
                fut_cfg = futures_mod.load_settings(self.sf)
                try:
                    await self.futures.refresh()
                except Exception:
                    log.exception("futures universe refresh failed; using the last list")
                insts += [INSTRUMENTS[s] for s in self.futures.scan_symbols(fut_cfg)]
        states = {i.symbol: InstState(i) for i in insts}
        await asyncio.gather(*(self._stage1(st, now) for st in states.values()))
        # Instruments with data: tradeable ones plus closed markets shown from their last close.
        have = {k: v for k, v in states.items() if v.frames}
        ok = {k: v for k, v in states.items() if v.status == "ok"
              and (setup_symbols is None or k in setup_symbols)}

        report = strength.full_report({k: v.frames["H1"] for k, v in have.items() if v.inst.is_fx},
                                      [i for i in fx_pairs() if i.symbol in have])
        fx_closed = not any(v.inst.is_fx for v in ok.values()) and any(v.inst.is_fx for v in have.values())
        if fx_closed and report:
            last = max(v.frames["H1"].index[-1] for v in have.values() if v.inst.is_fx)
            report["as_of"] = last.isoformat()
            report["note"] = "Forex market closed: strength from the last completed candles before the close."
        for st in have.values():
            st.row = self._scanner_row(st, report, now)
            if st.status == "market_closed":
                st.row["tags"] = ["market closed"] + st.row["tags"]

        combos = {c["symbol"] for c in strength.combinations(report, [i for i in fx_pairs() if i.symbol in ok])[:5]}
        # Exchange futures get their own shortlist, so hundreds of coins never crowd forex out of deep analysis.
        ranked = sorted((v for v in ok.values() if not v.inst.is_exchange_futures), key=lambda s: -s.row["pre_score"])
        shortlist = ranked[: self.s.shortlist_size] + [ok[c] for c in combos if ok[c] not in ranked[: self.s.shortlist_size]]
        # Daily strategies trade a few fixed instruments, which need not be among the hour's strongest.
        fixed = {sym for k in claude_picks.KEYS if k in active.builtins for sym in claude_picks.SYMBOLS[k]}
        shortlist += [ok[c] for c in claude_picks.ALL_SYMBOLS if c in fixed and c in ok and ok[c] not in shortlist]
        fut_n = fut_cfg.shortlist_size if fut_cfg is not None else 10
        shortlist += sorted((v for v in ok.values() if v.inst.is_exchange_futures),
                            key=lambda s: -s.row["pre_score"])[:fut_n]
        await asyncio.gather(*(self._stage2(st, now) for st in shortlist))

        self._peers = await self._related_markets(active, shortlist, ok)
        all_setups: list[tuple[InstState, Setup]] = []
        analyses: dict[str, dict] = {}
        for st in shortlist:
            if st.status != "ok":
                continue
            try:
                analyses[st.inst.symbol], setups = self._evaluate(st, report, now, cfg, active)
            except Exception as exc:  # isolate per-instrument failures
                log.exception("evaluation failed for %s", st.inst.symbol)
                st.status = f"analysis_error: {exc}"[:200]
                continue
            pick = self._pick(st.inst, setups)
            if pick is not None:
                all_setups.append((st, pick))

        published = self._select_and_persist(run_id, states, analyses, all_setups, report, now, cfg)

        if self.notifier:
            await self.notifier.flush(self.sf)

        any_sim = any(st.simulated for st in ok.values())
        with self.sf() as db:
            run = db.get(ScanRun, run_id)
            run.finished_at = datetime.now(timezone.utc)
            failed = {k: v.status for k, v in states.items() if v.status not in ("ok", "market_closed")}
            run.instruments_scanned = len(ok)
            run.instruments_failed = failed
            run.status = "ok" if not failed else ("partial" if ok else "failed")
            run.published = len(published)
            run.simulated = any_sim
            run.strength = report
            run.message = None if published else NO_SETUP_MESSAGE
            top = sorted([st.row | {"setup_score": next((s.score for t, s in all_setups if t is st), None)}
                          for st in ok.values()],
                         key=lambda r: -(r["setup_score"] or r["pre_score"] * 0.7))[:10]
            run.top_opportunities = top
            db.commit()
        log.info("scan %s done: %d ok, %d failed, %d published", key, len(ok), len(failed), len(published))
        return {"cycle_key": key, "scan_id": run_id, "scanned": len(ok), "failed": failed,
                "published": published, "message": None if published else NO_SETUP_MESSAGE,
                "simulated": any_sim}

    def _select_and_persist(self, run_id, states, analyses, all_setups, report, now, cfg) -> list[dict]:
        published: list[dict] = []
        prices = {k: v.quote.mid for k, v in states.items() if v.quote is not None}
        with self.sf() as db:
            for sym, st in states.items():
                if st.status != "ok" and st.status != "market_closed" and not st.row:
                    db.add(InstrumentSnapshot(scan_id=run_id, symbol=sym, category=st.inst.category.value,
                                              data_status=st.status))
                    continue
                if not st.row:
                    continue
                r = st.row
                db.add(InstrumentSnapshot(
                    scan_id=run_id, symbol=sym, category=r["category"], price=r["price"],
                    change_pct_24h=r["change_pct_24h"], direction=r["direction"], trend_strength=r["trend_strength"],
                    volatility=r["volatility_pct"], rel_volume=r["rel_volume"], strength_diff=r["strength_diff"],
                    opportunity_score=r["pre_score"], tags=r["tags"],
                    analysis={"row": r, **analyses.get(sym, {})}, data_status=st.status))

            active = [{"symbol": s.symbol, "direction": s.direction} for s in db.scalars(
                select(Signal).where(Signal.status.in_(["pending", "triggered"]), Signal.simulated.is_(False)))]
            open_sigs = list(db.scalars(select(Signal).where(Signal.status.in_(["pending", "triggered"]))))
            active_keys = {x.dedupe_key for x in open_sigs}
            # Keys/ideas of signals whose entry confirmation had printed when they were published.
            confirmed_keys = {x.dedupe_key for x in open_sigs if _confirmed(x)}
            confirmed_ideas = {_idea(x) for x in open_sigs if _confirmed(x)}

            candidates = sorted([(st, s) for st, s in all_setups
                                 if s.rejected_reason is None and s.score >= self.publish_min(st.inst, s)],
                                key=lambda x: -x[1].score)
            for st, s in candidates:
                if len(published) >= self.s.max_published_per_cycle:
                    break
                confirmed = s.status == "actionable"
                if confirmed and s.dedupe_key in confirmed_keys:
                    continue  # same confirmed idea already live: no duplicate signal or alert
                if not confirmed and (s.dedupe_key in active_keys or _idea(s) in confirmed_ideas):
                    continue  # still waiting for confirmation, and already published (or already confirmed)
                corr = risk_mod.correlation_check({"symbol": s.symbol, "direction": s.direction}, active, cfg)
                if not corr["ok"]:
                    s.warnings.append(corr["message"])
                try:
                    plan_cfg = cfg if s.size_mult == 1 else dataclasses.replace(
                        cfg, risk_per_trade_pct=cfg.risk_per_trade_pct * s.size_mult)
                    plan = risk_mod.position_plan(st.inst, s.entry, s.stop, s.targets, plan_cfg, prices)
                except ValueError as exc:
                    s.warnings.append(f"Position sizing unavailable: {exc}")
                    plan = None
                if s.score < self.min_score(st.inst):
                    s.classification = "Below the usual minimum"
                    s.warnings.append(f"Score {s.score:g} is under the usual {self.min_score(st.inst):g}: published because "
                                      f"this strategy's own minimum is {self.publish_min(st.inst, s):g}.")
                payload = s.to_dict() | {"position": plan.to_dict() if plan else None, "correlation": corr,
                                         "levels": analyses.get(s.symbol, {}).get("levels", [])[:8],
                                         "provider": st.provider,
                                         "market_condition": market_condition(
                                             analyses.get(s.symbol, {}).get("indicators") or {}),
                                         "min_rr_required": s.min_rr if s.min_rr is not None else cfg.min_rr}
                if self.ai is not None and not s.simulated:
                    payload["ai_summary"] = self.ai.summarise_sync(payload)
                sig = Signal(
                    scan_id=run_id, dedupe_key=s.dedupe_key, symbol=s.symbol, category=st.inst.category.value,
                    direction=s.direction, setup_type=s.setup_type, order_type=s.order_type, entry=s.entry,
                    entry_zone_low=s.entry_zone[0], entry_zone_high=s.entry_zone[1], stop=s.stop,
                    tp1=s.targets[0], tp2=s.targets[1], tp3=s.targets[2], rr=s.rr, score=s.score,
                    score_breakdown=s.score_breakdown, classification=s.classification,
                    entry_timeframe=s.entry_timeframe, session=s.session, expires_at=s.expiry,
                    payload=payload, simulated=s.simulated,
                    status="pending" if s.order_type != "market" else "triggered",
                    triggered_at=now if s.order_type == "market" else None)
                sig.events.append(SignalEvent(kind="published", price=s.current_price,
                                              note=f"score {s.score} ({s.classification})"))
                db.add(sig)
                db.flush()
                active.append({"symbol": s.symbol, "direction": s.direction})
                active_keys.add(s.dedupe_key)
                if confirmed:
                    confirmed_keys.add(s.dedupe_key)
                    confirmed_ideas.add(_idea(s))
                    # The same idea published earlier while it still needed confirmation is replaced by this one.
                    for old in open_sigs:
                        if old.status == "pending" and not _confirmed(old) and _idea(old) == _idea(s):
                            old.status, old.closed_at = "expired", now
                            old.outcome_reason = f"Replaced by the confirmed setup (signal #{sig.id})."
                            old.events.append(SignalEvent(kind="expired", price=s.current_price,
                                                          note=old.outcome_reason))
                if self.notifier and not s.simulated:
                    self.notifier.queue(sig.id, "published")
                published.append(payload | {"signal_id": sig.id})
            db.commit()
        return published
