"""Currency Strength Engine.

Method (documented in docs/ARCHITECTURE.md):
  1. For every FX pair A/B with data, compute the log return over the window and divide
     it by that pair's own recent volatility (std of H1 log returns * sqrt(bars)). This
     volatility-adjusts the move so a 50-pip move in USDTRY and EURCHF are comparable.
  2. Solve the over-determined system  s_A - s_B = r_AB  for all pairs by least squares,
     with the constraint sum(s) = 0. Every currency's strength therefore uses every
     cross it trades in, plus the triangulated strength of its counter-currencies.
     Strength is never taken from a single pair.
  3. Map raw strengths to a 0-100 relative score via z-score -> 50 + 50*tanh(z/2).

The 0-100 score ranks currencies against each other. It is NOT a probability that any
pair will move.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..instruments import STRENGTH_CURRENCIES, Instrument

WINDOWS = {"1H": 1, "4H": 4, "24H": 24, "1W": 120}  # in H1 bars


@dataclass
class StrengthResult:
    window: str
    scores: dict[str, float]          # 0-100 relative score
    raw: dict[str, float]
    coverage: dict[str, int]          # number of pairs that informed each currency

    def ranking(self) -> list[tuple[str, float]]:
        return sorted(self.scores.items(), key=lambda kv: kv[1], reverse=True)


def _pair_return(df: pd.DataFrame, bars: int) -> float | None:
    if len(df) < max(bars + 1, 50):
        return None
    lr = np.log(df["close"]).diff().dropna()
    vol = lr.tail(100).std()
    if not vol or np.isnan(vol):
        return None
    ret = float(np.log(df["close"].iloc[-1] / df["close"].iloc[-1 - bars]))
    return ret / (vol * np.sqrt(bars))


def compute(h1: dict[str, pd.DataFrame], pairs: list[Instrument], window: str, offset: int = 0) -> StrengthResult:
    """offset > 0 evaluates the window ending `offset` bars ago (for momentum/acceleration)."""
    bars = WINDOWS[window]
    rows, rhs, used = [], [], []
    for inst in pairs:
        df = h1.get(inst.symbol)
        if df is None:
            continue
        if offset:
            df = df.iloc[:-offset]
        r = _pair_return(df, bars)
        if r is None:
            continue
        rows.append((inst.base, inst.quote))
        rhs.append(r)
        used.append(inst)

    currencies = sorted({c for pair in rows for c in pair} & set(STRENGTH_CURRENCIES))
    coverage = {c: sum(1 for b, q in rows if c in (b, q)) for c in currencies}
    if len(currencies) < 3:
        return StrengthResult(window, {}, {}, coverage)

    ix = {c: i for i, c in enumerate(currencies)}
    A = np.zeros((len(rows) + 1, len(currencies)))
    b = np.zeros(len(rows) + 1)
    for k, ((base, quote), r) in enumerate(zip(rows, rhs)):
        if base in ix:
            A[k, ix[base]] = 1
        if quote in ix:
            A[k, ix[quote]] = -1
        b[k] = r
    A[-1, :] = 1  # sum-to-zero constraint
    s, *_ = np.linalg.lstsq(A, b, rcond=None)

    std = s.std() or 1.0
    z = (s - s.mean()) / std
    scores = {c: round(float(50 + 50 * np.tanh(z[ix[c]] / 2)), 1) for c in currencies}
    raw = {c: round(float(s[ix[c]]), 4) for c in currencies}
    return StrengthResult(window, scores, raw, coverage)


def full_report(h1: dict[str, pd.DataFrame], pairs: list[Instrument]) -> dict:
    """Strength for all windows plus emerging / weakening / acceleration / divergence."""
    now = {w: compute(h1, pairs, w) for w in WINDOWS}
    prev_1h = compute(h1, pairs, "1H", offset=1)
    prev_4h = compute(h1, pairs, "4H", offset=4)
    cur4, cur1 = now["4H"].scores, now["1H"].scores

    table = []
    for c, score in now["24H"].ranking():
        d4 = cur4.get(c, 50) - prev_4h.scores.get(c, 50)
        accel = (cur1.get(c, 50) - prev_1h.scores.get(c, 50))
        table.append({
            "currency": c, "score_24h": score, "score_4h": cur4.get(c), "score_1h": cur1.get(c),
            "score_1w": now["1W"].scores.get(c), "change_4h": round(d4, 1), "acceleration_1h": round(accel, 1),
            "pairs_used": now["24H"].coverage.get(c, 0),
            "low_coverage": now["24H"].coverage.get(c, 0) < 2,
            # Divergence: short-term direction disagrees with the daily picture.
            "divergence": bool((score - 50) * (cur4.get(c, 50) - 50) < 0 and abs(cur4.get(c, 50) - 50) > 10),
        })
    ranking = [r["currency"] for r in table]
    return {
        "disclaimer": "Relative strength score (0-100) ranks currencies against each other; it is not a probability.",
        "strongest": ranking[0] if ranking else None,
        "weakest": ranking[-1] if ranking else None,
        "table": table,
        "emerging": [r["currency"] for r in table if r["change_4h"] >= 10],
        "weakening": [r["currency"] for r in table if r["change_4h"] <= -10],
        "heatmap": {w: res.scores for w, res in now.items()},
    }


def differential(report: dict, inst: Instrument, window: str = "24H") -> float | None:
    """Base minus quote strength, -100..100. Positive favours BUY."""
    scores = report.get("heatmap", {}).get(window, {})
    if inst.base in scores and inst.quote in scores:
        return round(scores[inst.base] - scores[inst.quote], 1)
    return None


def combinations(report: dict, pairs: list[Instrument], min_diff: float = 30) -> list[dict]:
    """Strong-vs-weak pairings. Candidates only: technical confirmation is still required."""
    out = []
    for inst in pairs:
        d = differential(report, inst)
        if d is None or abs(d) < min_diff:
            continue
        out.append({"symbol": inst.symbol, "bias": "BUY" if d > 0 else "SELL", "differential": d,
                    "note": "Currency-strength candidate only; requires structure, level and entry confirmation."})
    return sorted(out, key=lambda x: -abs(x["differential"]))
