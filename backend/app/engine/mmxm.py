"""MMXM continuation: a pullback into a gap after a confirmed reversal, filtered by related markets.

Source: "Advanced MMXM Logic: Continuations" (Afyz, YouTube 3eTG_b5NTgw), its "type 1" continuation.
The video gives the order of events and how many "cracks in correlation" (CIC) each stage needs. It gives
no numbers for stops, sizes or timing, so those are this module's defaults, all editable (MmxmParams).

Sells are handled by mirroring prices (see _flip), so every rule below is written once, for a buy.
"""
from __future__ import annotations

from datetime import timedelta

import numpy as np
import pandas as pd

from ..analysis.indicators import atr as atr_series
from ..data.base import TF_MINUTES, resample

PRESETS = {"swing": ("D1", "H4"), "intraday": ("H4", "H1"), "scalp": ("H1", "M15")}
EXPIRY_H = {"M15": 2, "H1": 4, "H4": 8}
SWING_K = 3          # candles each side of a swing (as analysis.structure on these timeframes)
NAME = "MMXM continuation"

# Related markets per instrument. "-" means the market moves the opposite way and is mirrored first.
PEERS = {
    "EURUSD": "GBPUSD", "GBPUSD": "EURUSD", "AUDUSD": "NZDUSD", "NZDUSD": "AUDUSD",
    "USDCHF": "-EURUSD", "USDJPY": "USDCHF", "USDCAD": "-AUDUSD",
    "EURJPY": "GBPJPY", "GBPJPY": "EURJPY", "AUDJPY": "NZDJPY", "NZDJPY": "AUDJPY",
    "CADJPY": "AUDJPY", "CHFJPY": "EURJPY", "EURGBP": "EURCHF", "EURCHF": "GBPCHF", "GBPCHF": "EURCHF",
    "EURCAD": "GBPCAD", "GBPCAD": "EURCAD", "EURAUD": "GBPAUD", "GBPAUD": "EURAUD",
    "EURNZD": "GBPNZD", "GBPNZD": "EURNZD", "AUDCAD": "NZDCAD", "NZDCAD": "AUDCAD",
    "AUDCHF": "NZDCHF", "NZDCHF": "AUDCHF", "CADCHF": "AUDCHF", "AUDNZD": "AUDCAD",
    "USDNOK": "USDSEK", "USDSEK": "USDNOK", "USDPLN": "USDHUF", "USDHUF": "USDPLN",
    "XAUUSD": "XAGUSD", "XAGUSD": "XAUUSD", "XAUEUR": "XAGUSD", "XAUJPY": "XAGJPY", "XAGJPY": "XAUJPY",
    "USOIL": "UKOIL", "UKOIL": "USOIL", "XPTUSD": "XPDUSD", "XPDUSD": "XPTUSD",
    "XALUSD": "XCUUSD", "XCUUSD": "XALUSD", "XNIUSD": "XCUUSD", "XPBUSD": "XZNUSD", "XZNUSD": "XPBUSD",
    "NAS100": "SPX500, US30", "SPX500": "NAS100, US30", "US30": "SPX500, NAS100",
    "GER40": "UK100", "UK100": "GER40", "JPN225": "NAS100",
    "BTCUSD": "ETHUSD", "ETHUSD": "BTCUSD", "SOLUSD": "ETHUSD, BTCUSD", "XRPUSD": "BTCUSD, ETHUSD",
    "BNBUSD": "BTCUSD, ETHUSD",
}


def parse_peers(text: str) -> list[tuple[str, bool]]:
    """'GBPUSD, -USDCHF' -> [("GBPUSD", False), ("USDCHF", True)]."""
    out = []
    for part in text.split(","):
        p = part.strip().upper()
        if p:
            out.append((p.lstrip("-"), p.startswith("-")))
    return out


def peers_of(symbol: str, params: dict | None = None) -> list[tuple[str, bool]]:
    edits = (params or {}).get("peers") or {}
    return parse_peers(edits.get(symbol, PEERS.get(symbol, "")))


def param_sets(conf: dict) -> list[dict]:
    """Settings of every active copy of this strategy in a StrategySet config."""
    out = []
    if "mmxm_continuation" in (conf.get("builtins") or []):
        out.append((conf.get("builtin_params") or {}).get("mmxm_continuation") or {})
    out += [c.get("base_params") or {} for c in conf.get("custom") or [] if c.get("base") == "mmxm_continuation"]
    return out


def peer_symbols(conf: dict, symbol: str) -> list[str]:
    """Related markets whose candles are needed to evaluate `symbol` under this configuration."""
    return sorted({p for ps in param_sets(conf) for p, _ in peers_of(symbol, ps)} - {symbol})


def _flip(df: pd.DataFrame) -> pd.DataFrame:
    """Mirror prices, so a sell reads as a buy."""
    return pd.DataFrame({"open": -df["open"], "high": -df["low"], "low": -df["high"], "close": -df["close"]},
                        index=df.index)


def _frame(frames: dict, tf: str) -> pd.DataFrame | None:
    """A related market's candles on `tf`. H4 is built from H1, as everywhere else in the engine."""
    if frames.get(tf) is not None:
        return frames[tf]
    h1 = frames.get("H1")
    return resample(h1.assign(volume=0.0), "H4", "H1") if tf == "H4" and h1 is not None and len(h1) else None


def _aligned(df: pd.DataFrame, index: pd.DatetimeIndex) -> dict[str, np.ndarray]:
    """The related market on this market's candle times; NaN where it has no candle (counts as no signal)."""
    r = df[~df.index.duplicated()].reindex(index)
    return {c: r[c].to_numpy(dtype=float) for c in ("open", "high", "low", "close")}


def _psp(o, c, peer, k: int) -> bool:
    """Precision swing point: the two markets close candle k in opposite directions."""
    mine, other = c[k] - o[k], peer["close"][k] - peer["open"][k]
    return bool(mine * other < 0)            # False for NaN


def _smt(low, peer, a: int, b: int) -> bool:
    """One market makes a lower low from candle a to candle b and the other does not."""
    if np.isnan(peer["low"][a]) or np.isnan(peer["low"][b]):
        return False
    return bool((low[b] < low[a]) != (peer["low"][b] < peer["low"][a]))


def reversal_cic(o, l, c, i: int, ref: int | None, peers: dict) -> list[str]:  # noqa: E741
    """Cracks in correlation at the reversal candle i. ref: the older swing low it swept, if any."""
    found = []
    for name, p in peers.items():
        if ref is not None and _smt(l, p, ref, i):
            found.append(f"SMT with {name} at the swept low")
        if _smt(l, p, i - 1, i):
            found.append(f"SMT with {name} on the reversal candle")
        if _psp(o, c, p, i) or _psp(o, c, p, i - 1):
            found.append(f"PSP with {name}")
    return found


def continuation_cic(o, l, c, g: int, bottom_top: tuple[float, float], first: int, peers: dict) -> list[str]:  # noqa: E741
    """Cracks in correlation at or in the gap whose middle candle is g, from candle `first` (the candle
    that first reached the gap) to the last closed candle."""
    found, n = [], len(l)
    if first >= n:
        return found                       # only the unfinished candle has reached the gap: nothing to compare yet
    for name, p in peers.items():
        p_top, p_bottom = p["low"][g + 1], p["high"][g - 1]
        if p_top > p_bottom and not np.isnan(p["low"][g + 2:]).any() and not (p["low"][g + 2:] <= p_top).any():
            found.append(f"SMT fill: {name} has not reached its own gap")
        if any(_smt(l, p, k - 1, k) for k in range(max(first, g + 2), n) if l[k - 1] <= bottom_top[1]):
            found.append(f"SMT with {name} inside the gap")
        if any(_psp(o, c, p, k) for k in range(first, n)):
            found.append(f"PSP with {name} in the gap")
    return found


def find(s: pd.DataFrame, e: pd.DataFrame, peers: dict[str, pd.DataFrame], tfs: tuple[str, str], p: dict) -> dict | None:
    """The latest complete buy setup on closed candles, or None. s: setup timeframe, e: entry timeframe
    (already mirrored for a sell). peers: related markets on the setup timeframe, mirrored the same way."""
    stf, etf = tfs
    n, m = len(s), len(e)
    if n < 40 or m < 40:
        return None
    o, h, l, c = (s[x].to_numpy(dtype=float) for x in ("open", "high", "low", "close"))  # noqa: E741
    a_s, a_e = atr_series(s).to_numpy(), float(atr_series(e).iloc[-1])
    if not a_e > 0:
        return None
    # Cheapest test first: has the entry timeframe just closed up at all?
    within = p["trigger_within"]
    if not (e["close"].to_numpy(float)[-within:] > e["open"].to_numpy(float)[-within:]).any():
        return None
    pl = {name: _aligned(df, s.index) for name, df in peers.items()}
    highs = [k for k in range(SWING_K, n - SWING_K) if h[k] == h[k - SWING_K:k + SWING_K + 1].max()]
    lows = [k for k in range(SWING_K, n - SWING_K) if l[k] == l[k - SWING_K:k + SWING_K + 1].min()]
    e_t, e_low, e_high, e_close = e.index, e["low"].to_numpy(float), e["high"].to_numpy(float), e["close"].to_numpy(float)
    s_len, e_len = pd.Timedelta(minutes=TF_MINUTES[stf]), pd.Timedelta(minutes=TF_MINUTES[etf])

    for i in range(n - 3, max(n - 1 - p["reversal_within_bars"], SWING_K + 2), -1):
        # 1. Reversal: candle 2 sweeps candle 1's low, closes back above it, and the low has held since.
        if not (l[i] < l[i - 1] < c[i]) or l[i + 1:].min() <= l[i] or not a_s[i] > 0:
            continue
        # ... at a key level: an older swing low it swept, or an older gap it traded into.
        ref = next((k for k in reversed(lows) if k + SWING_K < i and l[i] < l[k] < c[i]
                    and l[k + 1:i].min() >= l[k]), None)
        gap_level = None
        if ref is None:
            gap_level = next(((h[k - 1], l[k + 1]) for k in range(i - 2, max(1, i - 100), -1)
                              if h[k - 1] < l[k + 1] and h[k - 1] <= l[i] <= l[k + 1]
                              and l[k + 2:i].min(initial=np.inf) > h[k - 1]), None)
        if ref is None and (gap_level is None or p["require_sweep"]):
            continue
        rev = reversal_cic(o, l, c, i, ref, pl)
        if len(rev) < p["reversal_cic"]:
            continue
        # The opposing side of the range: the latest swing high far enough above the reversal low.
        opp = next((k for k in reversed(highs) if k + SWING_K <= i and h[k] - l[i] >= p["min_range_atr"] * a_s[i]), None)
        if opp is None:
            continue
        draw = float(h[opp])
        # 2. Expansion away from the low that leaves a gap (middle candle g).
        for g in range(n - 2, i, -1):
            bottom, top = h[g - 1], l[g + 1]
            if not top > bottom:
                continue
            made = s.index[g + 1] + s_len                      # the gap exists from this close
            start = int(e_t.searchsorted(made))
            if start >= m:
                continue
            # 3. First pullback into the gap, no close through it, and not deeper than allowed.
            into = np.flatnonzero(e_low[start:] <= top)
            if not len(into):
                continue
            tap = start + int(into[0])
            j = tap + int(np.argmin(e_low[tap:]))
            pull = float(e_low[j])
            if e_close[tap:].min() < bottom or pull <= l[i]:
                continue
            leg_high = float(max(h[i:g + 2].max(), e_high[start:tap + 1].max()))
            if leg_high >= draw or leg_high - l[i] < p["min_expansion_atr"] * a_s[i]:
                continue                                        # target already reached, or no real expansion
            depth = (leg_high - pull) / (leg_high - l[i])
            if depth > p["max_pullback"]:
                continue
            # 5. V-shape: the turn came quickly after price reached the gap (no consolidation at the level).
            trig = _trigger(e, j, a_e, p)
            if trig is None:
                continue
            bars = trig["i"] - tap
            if bars > p["v_max_bars"]:
                continue
            if p["require_entry_gap"] and not any(e_low[k + 1] > e_high[k - 1] for k in range(j + 1, m - 1)):
                continue
            # 4. Related markets at or in the gap, on closed setup candles.
            first = n if e_t[tap] >= s.index[-1] + s_len else int(s.index.searchsorted(e_t[tap], side="right")) - 1
            cont = continuation_cic(o, l, c, g, (bottom, top), max(first, g + 2), pl)
            if len(cont) < p["continuation_cic"]:
                continue
            if not p["allow_psp_alone"] and cont and all(x.startswith("PSP") for x in cont):
                continue
            return {"rev_low": float(l[i]), "rev_time": s.index[i], "swept": None if ref is None else float(l[ref]),
                    "gap_level": gap_level, "rev_cic": rev, "gap": (float(bottom), float(top)), "gap_time": s.index[g],
                    "leg_high": leg_high, "draw": draw, "pull": pull, "pull_time": e_t[j], "depth": depth,
                    "cont_cic": cont, "close": float(e_close[trig["i"]]), "level": trig["level"],
                    "trigger_time": e_t[trig["i"]] + e_len, "bars": bars, "size": trig["size"]}
    return None


def _trigger(e: pd.DataFrame, low_i: int, a: float, p: dict) -> dict | None:
    """Change in the state of delivery on the entry timeframe: a close above the open of the last run of down
    candles into the low (candle low_i), with displacement, on one of the candles of the past hour."""
    o, l, c = (e[x].to_numpy(dtype=float) for x in ("open", "low", "close"))  # noqa: E741
    m = len(e)
    k = low_i if c[low_i] < o[low_i] else low_i - 1
    if k < 1:
        return None
    level = o[low_i]
    while k >= 0 and c[k] < o[k]:                                # the unbroken run of down closes
        level = o[k]
        k -= 1
    i = next((q for q in range(low_i, m) if c[q] > level), None)
    if i is None or i < m - p["trigger_within"]:
        return None
    size = (c[i] - l[low_i]) / a
    if size < p["displacement_atr"]:
        return None
    return {"i": i, "level": float(level), "size": float(size)}


def build(ctx, direction: str, frames, params: dict | None = None):
    """Setup builder with the signature every built-in has."""
    from .setups import Setup, _buffer
    from .strategies import MmxmParams
    p = {**MmxmParams().model_dump(), **(params or {})}
    stf, etf = PRESETS[p["preset"]]
    p["trigger_within"] = max(1, 60 // TF_MINUTES[etf])          # one hourly scan
    s, e = frames.get(stf), frames.get(etf)
    if s is None or e is None:
        return None
    sign = 1 if direction == "BUY" else -1
    wanted = peers_of(ctx.inst.symbol, p)
    data, names = ctx.peers or {}, {}
    if p["reversal_cic"] or p["continuation_cic"]:
        for name, inverse in wanted:
            df = _frame(data.get(name) or {}, stf)
            if df is not None and len(df):
                names[name] = _flip(df) if inverse != (sign < 0) else df
        if not names:
            return None                                          # the related-market rule cannot be checked
    if sign < 0:
        s, e = _flip(s), _flip(e)
    hit = find(s, e, names, (stf, etf), p)
    if hit is None:
        return None

    px = lambda v: round(sign * v, 10)                           # noqa: E731  back to real prices
    ref = hit["pull"] if p["stop_at"] == "pullback" else hit["rev_low"]
    a = ctx.mtf.indicators.get(etf, {}).get("atr") or 0
    stop = px(ref) - sign * max(p["stop_buffer_atr"] * a, _buffer(ctx, etf))
    close = px(hit["close"])
    at_market = (ctx.price - close) * sign <= 0
    entry = ctx.price if at_market else close
    internal, final = px(hit["leg_high"]), px(hit["draw"])
    if (entry - stop) * sign <= 0 or (final - entry) * sign <= 0:
        return None
    risk = abs(entry - stop)
    front = lambda t: round(t - sign * min(0.05 * risk, abs(t - entry) * 0.05), 10)   # noqa: E731  fill first
    t1, t2 = front(internal), front(final)
    src1, src2 = f"Recent {'high' if sign > 0 else 'low'} before the pullback (internal draw)", \
        f"Opposing side of the {stf} range"
    if p["targets"] == "range" or (t1 - entry) * sign / risk < p["min_rr"]:
        # The first target alone would not pay for the risk: the whole position goes for the range.
        if p["targets"] == "internal":
            return None
        targets, sources, weights = [t2, t2, t2], [src2] + ["Same as TP1 (single target)"] * 2, None
    elif p["targets"] == "internal":
        targets, sources, weights = [t1, t1, t1], [src1] + ["Same as TP1 (single target)"] * 2, None
    else:
        targets, sources = [t1, t2, t2], [src1, src2, "Same as TP2"]
        weights = [p["tp1_close"], 0.0, 1 - p["tp1_close"]]

    up = sign > 0
    low, high = ("low", "high") if up else ("high", "low")
    gap = sorted((px(hit["gap"][0]), px(hit["gap"][1])))
    if hit["swept"] is not None:
        where = f"swept the older swing {low} {px(hit['swept']):.5g}"
    else:
        z = sorted(px(v) for v in hit["gap_level"])
        where = f"traded into the older gap {z[0]:.5g}-{z[1]:.5g}"
    stamp = lambda t: t.isoformat()[:16]                         # noqa: E731
    lines = [
        f"{stf} reversal at {px(hit['rev_low']):.5g} ({stamp(hit['rev_time'])} UTC): {where} and closed back inside",
        f"Related markets at the reversal: {'; '.join(hit['rev_cic']) or 'not required'}",
        f"{stf} expansion left a gap {gap[0]:.5g}-{gap[1]:.5g}; price pulled back into it to {px(hit['pull']):.5g} "
        f"({hit['depth']:.0%} of the move)",
        f"Related markets at the gap: {'; '.join(hit['cont_cic']) or 'not required'}",
        f"{etf} V-shaped turn: closed {'above' if up else 'below'} {px(hit['level']):.5g} {hit['bars']} candle(s) after "
        f"reaching the gap, {hit['size']:.1f}x ATR off the {low}",
    ]
    return Setup(
        ctx.inst.symbol, direction, NAME, "market" if at_market else "limit", "actionable",
        entry, (min(entry, close), max(entry, close)), stop, targets, sources, etf, ctx.price,
        technical=lines,
        confirmation=f"Confirmed: {etf} closed back through the last opposing candles out of the {stf} gap.",
        invalidation=f"Price beyond {px(ref):.5g} (the {'pullback' if p['stop_at'] == 'pullback' else 'reversal'} {low}).",
        expiry=ctx.now + timedelta(hours=EXPIRY_H[etf]),
        min_rr=p["min_rr"], tp_weights=weights, from_sweep=hit["swept"] is not None,
    )
