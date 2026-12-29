"""Trade-management rules you can switch on and tune (Settings page, key settings.trade_rules).

1. Take-profit before higher-timeframe blocks. If an unmitigated opposing order block on H4, D1
   or W1 lies between the entry and TP1, TP1 is moved just in front of it, because price often
   reverses there. The normal minimum R:R is then ignored for that trade; only `block_min_rr`
   (default 0.5) must still be met, so a target a few pips away is not taken.
2. Close currency pairs before the end of the trading day. Spot FX rolls over at 17:00 New York
   time (DST-aware). Open trades on the chosen categories are closed `eod_minutes_before` minutes
   before it, unfilled orders are cancelled, and no new trade is opened in the last
   `eod_no_new_minutes` minutes.
3. Overbought / oversold levels on H1 RSI(14), and how many score points buying overbought or
   selling oversold costs. Auto-trading's "skip overbought buys and oversold sells" uses the same levels.

4. Confirmed setups only (off by default). A setup still waiting for its entry confirmation, or held back by
   high-impact news in the next 2 hours, is not published as a signal. A later scan publishes it if it is
   confirmed by then. Auto-trading and backtests never trade unconfirmed setups, with this on or off.

The same rules apply in live scans, the signal monitor, auto-trading and backtests.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

from pydantic import BaseModel, Field

from ..instruments import Instrument
from .sessions import NY

KEY = "settings.trade_rules"
BLOCK_TFS = ("H4", "D1", "W1")
FX_CATEGORIES = ("major", "minor", "exotic")


class TradeRules(BaseModel):
    block_tp: bool = True
    block_timeframes: list[str] = Field(default_factory=lambda: list(BLOCK_TFS))
    block_min_rr: float = Field(0.5, ge=0, le=5, description="lowest R:R still accepted when TP1 is moved before a block")
    block_buffer_r: float = Field(0.05, ge=0, le=1, description="how far in front of the block, as a share of the risk")
    eod_close: bool = True
    eod_categories: list[str] = Field(default_factory=lambda: list(FX_CATEGORIES))
    eod_minutes_before: int = Field(15, ge=0, le=240, description="close this many minutes before 17:00 New York")
    eod_no_new_minutes: int = Field(60, ge=0, le=720, description="no new trades this many minutes before the close")
    # The limits keep both levels clear of the 45-55 band the score treats as normal for either direction.
    rsi_overbought: float = Field(70, ge=55, le=95, description="H1 RSI at or above this is overbought")
    rsi_oversold: float = Field(30, ge=5, le=45, description="H1 RSI at or below this is oversold")
    stretched_penalty: float = Field(5, ge=0, le=20, description="points taken off for buying overbought or selling oversold")
    confirmed_only: bool = Field(False, description="publish a setup only once its entry confirmation has printed")
    model_config = {"extra": "forbid"}

    def model_post_init(self, _):
        self.block_timeframes = [tf for tf in self.block_timeframes if tf in BLOCK_TFS]
        self.eod_categories = [c for c in self.eod_categories if c in ("major", "minor", "exotic", "metal", "commodity", "index", "crypto",
                                                                     "binance_futures", "gate_futures")]

    def rsi_state(self, rsi: float | None) -> str | None:
        """"overbought", "oversold" or "neutral"; None when the RSI is unknown."""
        if rsi is None:
            return None
        return "overbought" if rsi >= self.rsi_overbought else "oversold" if rsi <= self.rsi_oversold else "neutral"

    # ------------------------------------------------------------ end of day
    def eod_applies(self, inst: Instrument) -> bool:
        return self.eod_close and inst.category.value in self.eod_categories

    def close_by(self, inst: Instrument, t: datetime) -> datetime | None:
        """When a trade opened at t must be closed: before the next 17:00 New York roll-over."""
        if not self.eod_applies(inst):
            return None
        return day_end(t) - timedelta(minutes=self.eod_minutes_before)

    def too_late_to_open(self, inst: Instrument, t: datetime) -> bool:
        if not self.eod_applies(inst):
            return False
        return day_end(t) - t <= timedelta(minutes=max(self.eod_no_new_minutes, self.eod_minutes_before))


def day_end(t: datetime) -> datetime:
    """The next 17:00 New York time after t (the FX trading day's end), as an aware datetime."""
    ny = t.astimezone(NY)
    end = datetime.combine(ny.date(), time(17, 0), NY)
    if ny >= end:
        end = datetime.combine(ny.date() + timedelta(days=1), time(17, 0), NY)
    return end.astimezone(timezone.utc)


def block_cap(structures: dict, direction: str, entry: float, stop: float, tp1: float,
              rules: TradeRules) -> tuple[float, str] | None:
    """If an opposing H4/D1/W1 order block sits between entry and TP1, return (new TP1, source)."""
    sign = 1 if direction == "BUY" else -1
    risk = abs(entry - stop)
    best: tuple[float, str] | None = None
    for tf in rules.block_timeframes:
        st = structures.get(tf)
        if st is None:
            continue
        for z in st.order_blocks:
            if z.mitigated or z.kind != ("bearish_ob" if sign > 0 else "bullish_ob"):
                continue
            near = z.bottom if sign > 0 else z.top          # the edge price reaches first
            dist = (near - entry) * sign
            if dist <= 0 or (tp1 - near) * sign <= 0:       # behind the entry, or beyond TP1
                continue
            if best is None or dist < (best[0] - entry) * sign:
                best = (near, f"{tf} {'supply' if sign > 0 else 'demand'} order block ({z.time[:16]})")
    if best is None:
        return None
    near, src = best
    front = near - sign * rules.block_buffer_r * risk
    return round(front, 10), f"Just before the {src}"


def load(session_factory) -> TradeRules:
    from ..db.models import CacheEntry
    with session_factory() as db:
        row = db.get(CacheEntry, KEY)
        value = dict(row.value) if row and row.value else {}
    try:
        return TradeRules.model_validate(value)
    except Exception:   # an invalid stored value falls back to the defaults, never half-applied
        return TradeRules()


def save(session_factory, rules: TradeRules) -> None:
    from ..db.models import CacheEntry
    with session_factory() as db:
        db.merge(CacheEntry(key=KEY, value=rules.model_dump(), updated_at=datetime.now(timezone.utc)))
        db.commit()
