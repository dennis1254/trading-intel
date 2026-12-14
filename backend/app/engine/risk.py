"""Deterministic risk management. No AI involvement.

Position size = (balance * risk%) / (stop distance in price * contract size * quote->account rate).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

from ..instruments import INSTRUMENTS, Instrument


@dataclass
class RiskConfig:
    account_balance: float = 5_000.0
    account_currency: str = "USD"
    risk_per_trade_pct: float = 1.0
    max_daily_loss_pct: float = 2.0
    max_trades_per_day: int = 2
    min_rr: float = 2.0
    preferred_rr: float = 3.0
    max_currency_exposure_multiple: float = 1.5
    max_spread_to_stop_ratio: float = 0.15


@dataclass
class PositionPlan:
    lots: float
    units: float
    risk_amount: float
    stop_distance: float
    stop_distance_pips: float
    pip_value_per_lot: float
    potential_profit: list[float]
    rr: list[float]
    quote_to_account: float
    notes: list[str]

    def to_dict(self) -> dict:
        return asdict(self)


def conversion_rate(from_ccy: str, to_ccy: str, prices: dict[str, float]) -> float | None:
    """Rate to convert an amount in from_ccy into to_ccy using available mid prices."""
    if from_ccy == to_ccy:
        return 1.0
    direct, inverse = f"{from_ccy}{to_ccy}", f"{to_ccy}{from_ccy}"
    if direct in prices:
        return prices[direct]
    if inverse in prices and prices[inverse]:
        return 1.0 / prices[inverse]
    # Triangulate via USD.
    if "USD" not in (from_ccy, to_ccy):
        a = conversion_rate(from_ccy, "USD", prices)
        b = conversion_rate("USD", to_ccy, prices)
        if a and b:
            return a * b
    return None


def rr(entry: float, stop: float, target: float) -> float:
    risk = abs(entry - stop)
    return round(abs(target - entry) / risk, 2) if risk else 0.0


def position_plan(inst: Instrument, entry: float, stop: float, targets: list[float],
                  cfg: RiskConfig, prices: dict[str, float], lot_step: float = 0.01) -> PositionPlan:
    if stop == entry:
        raise ValueError("stop-loss equals entry")
    notes: list[str] = []
    rate = conversion_rate(inst.quote, cfg.account_currency, prices)
    if rate is None:
        raise ValueError(f"cannot convert {inst.quote} to {cfg.account_currency}: missing price")
    risk_amount = cfg.account_balance * cfg.risk_per_trade_pct / 100
    dist = abs(entry - stop)
    value_per_lot_per_unit_move = inst.contract_size * rate  # account ccy per 1.0 price move per lot
    raw_lots = risk_amount / (dist * value_per_lot_per_unit_move)
    lots = max(int(raw_lots / lot_step + 1e-6) * lot_step, 0.0)  # round DOWN (float-safe): never exceed risk
    if lots == 0:
        notes.append(f"Stop too wide for configured risk: minimum {lot_step} lot would risk more than "
                     f"{cfg.risk_per_trade_pct}% of balance.")
    actual_risk = lots * dist * value_per_lot_per_unit_move
    profits = [round(lots * abs(t - entry) * value_per_lot_per_unit_move, 2) for t in targets]
    notes.append("Contract size assumes common retail CFD specs; confirm with your broker.")
    return PositionPlan(
        lots=round(lots, 2), units=round(lots * inst.contract_size, 4), risk_amount=round(actual_risk, 2),
        stop_distance=dist, stop_distance_pips=round(dist / inst.pip_size, 1),
        pip_value_per_lot=round(inst.pip_size * value_per_lot_per_unit_move, 4),
        potential_profit=profits, rr=[rr(entry, stop, t) for t in targets],
        quote_to_account=rate, notes=notes,
    )


def currency_exposure(signals: list[dict]) -> dict[str, float]:
    """Net exposure per currency in units of 'R' (one standard risk).

    BUY EURUSD = +1 EUR, -1 USD. Metals/indices/crypto count their base as its own asset
    and the quote currency normally.
    """
    exp: dict[str, float] = {}
    for s in signals:
        inst = INSTRUMENTS.get(s["symbol"])
        if not inst:
            continue
        sign = 1 if s["direction"] == "BUY" else -1
        exp[inst.base] = exp.get(inst.base, 0) + sign
        exp[inst.quote] = exp.get(inst.quote, 0) - sign
    return exp


def correlation_check(candidate: dict, active: list[dict], cfg: RiskConfig) -> dict:
    """Would adding this signal over-concentrate exposure to one currency?"""
    before = currency_exposure(active)
    after = currency_exposure(active + [candidate])
    breaches = {c: v for c, v in after.items() if abs(v) > cfg.max_currency_exposure_multiple
                and abs(v) > abs(before.get(c, 0))}
    cand = INSTRUMENTS.get(candidate["symbol"])
    overlapping = [s["symbol"] for s in active if cand is not None and s["symbol"] in INSTRUMENTS
                   and set(INSTRUMENTS[s["symbol"]].currencies) & set(cand.currencies)]
    return {
        "ok": not breaches,
        "breaches": breaches,
        "overlapping_signals": overlapping,
        "message": (f"Adds to existing exposure in {', '.join(breaches)}; treat as one combined risk or skip."
                    if breaches else "No excessive currency concentration."),
    }


def daily_budget(cfg: RiskConfig, realised_pnl_today: float, trades_today: int) -> dict:
    max_loss = cfg.account_balance * cfg.max_daily_loss_pct / 100
    remaining = max_loss + min(realised_pnl_today, 0)
    return {
        "max_daily_loss": round(max_loss, 2),
        "remaining_loss_budget": round(max(remaining, 0), 2),
        "trades_today": trades_today,
        "max_trades_per_day": cfg.max_trades_per_day,
        "can_trade": remaining > 0 and trades_today < cfg.max_trades_per_day,
    }
