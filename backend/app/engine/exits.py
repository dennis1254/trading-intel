"""How auto-trading takes profit and leaves a trade: one set of rules for live orders and for backtests.

With `partial_tp1` on, `partial_tp1_pct` % of the position closes at TP1 and the rest at `take_profit` (TP2 or
TP3). For that part TP1 is never further than `tp1_max_r` R from the entry: a signal whose TP1 is further away has
the part closed at that distance instead. The rest keeps the signal's own target.

The position is not split, and closes whole at its one target, when
  * the strategy has "auto-trading follows this strategy's exits" on (its own target is used), or
  * the rest's target is not at least MIN_GAP_R further than the part's, e.g. TP1 was moved in front of a
    higher-timeframe block (that is then the target for everything), or all the signal's targets are the same price
    inside the TP1 limit.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from pydantic import BaseModel, Field, field_validator, model_validator

MIN_GAP_R = 0.1


class ExitSettings(BaseModel):
    """The auto-trading settings that decide where a trade is closed."""
    take_profit: str = Field("tp2", pattern="^(tp1|tp2|tp3)$")
    partial_tp1: bool = False
    partial_tp1_pct: float = Field(50, ge=1, le=99)         # % of the position closed at TP1
    tp1_max_r: float = Field(2.0, ge=0, le=20)              # furthest TP1 for that part, in R; 0 = no limit
    breakeven_at_r: float = Field(1.0, ge=0, le=5)          # 0 = off
    exit_on_choch: bool = True
    exit_tf: str = Field("M15", pattern="^(M15|M30|H1|H4)$")
    model_config = {"extra": "forbid"}

    @field_validator("exit_tf", mode="before")
    @classmethod
    def _no_m5(cls, v):
        """The M5 exit was removed: settings saved with it use M15."""
        return "M15" if v == "M5" else v

    @model_validator(mode="after")
    def _rest_target(self):
        if self.partial_tp1 and self.take_profit == "tp1":
            raise ValueError("with part of the position closed at TP1, the rest must close at TP2 or TP3")
        return self


@dataclass
class Targets:
    final: float                    # take-profit for the whole position, or for the rest when it is split
    part: float | None = None       # take-profit for the part closed first; None = not split
    capped: bool = False            # the part closes nearer than the signal's TP1 because of tp1_max_r


def targets(cfg: ExitSettings, direction: str, entry: float, stop: float, tps: list[float],
            tp1_blocked: bool = False, plan: dict | None = None) -> Targets:
    """tp1_blocked: trade rules moved TP1 in front of a higher-timeframe block, so nothing aims beyond it.
    plan: strategy_exits(), when auto-trading follows the strategy's own exits."""
    final = tps[0] if tp1_blocked else tps[int((plan["tp"] if plan else cfg.take_profit)[2]) - 1]
    risk = abs(entry - stop)
    if plan or not cfg.partial_tp1 or not risk:
        return Targets(final)
    sign = 1 if direction == "BUY" else -1
    part, capped = tps[0], False
    if cfg.tp1_max_r and (tps[0] - entry) * sign > cfg.tp1_max_r * risk * (1 + 1e-9):
        part, capped = round(entry + sign * cfg.tp1_max_r * risk, 10), True
    if (final - part) * sign < MIN_GAP_R * risk:
        return Targets(final)
    return Targets(final, part, capped)


def _utc(d: datetime | None) -> datetime | None:
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


def strategy_exits(payload: dict, entry: float, stop: float, tps: list[float]) -> dict:
    """A strategy's own exits, for a signal whose strategy has "auto-trading follows this strategy's exits" on.

    MT5 gets one take-profit, so it goes where the last of the position closes (the last target with a share,
    TP3 when the strategy closes in thirds). The stop moves to break-even at the strategy's own trigger (be_r), or
    when TP1 is reached if the strategy closes part of the position there. The strategy's time stop applies too."""
    w = list(payload.get("tp_weights") or [1 / 3, 1 / 3, 1 / 3])
    last = max((i for i, x in enumerate(w) if x and x > 0), default=2)
    be = payload.get("be_r")
    risk = abs(entry - stop)
    if be is None and last > 0 and w[0] and risk and tps[last] != tps[0]:
        be = round(abs(tps[0] - entry) / risk, 4)       # part closes at TP1, then the stop goes to break-even
    cb = payload.get("close_by")
    if isinstance(cb, str):
        cb = datetime.fromisoformat(cb)
    return {"tp": f"tp{last + 1}", "be_r": be, "close_by": _utc(cb),
            "close_reason": payload.get("close_reason") or "strategy time stop",
            "exit_rule": payload.get("exit_rule"), "fixed_exits": bool(payload.get("fixed_exits"))}
