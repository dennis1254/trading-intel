"""MMXM continuation: the rules on hand-built candles, buys and mirrored sells, and the related-market plumbing."""
from datetime import timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from app.engine import backtest, mmxm, setups
from app.engine import strategies as strat
from app.engine.risk import RiskConfig
from app.instruments import INSTRUMENTS

T0 = pd.Timestamp("2026-10-05", tz="UTC")
# H1 (open, high, low, close) after a quiet lead-in around 110, where each candle's range is about 1.
SETUP = [
    (110, 111, 109.5, 110.8), (110.8, 114, 110.5, 113), (113, 113.2, 110, 110.2),      # swing high 114
    (110.2, 110.4, 107, 107.3), (107.3, 107.5, 104, 104.4), (104.4, 105.6, 103.0, 105.2),  # older swing low 103
    (105.2, 106.4, 104.8, 106), (106, 106.6, 105, 105.2), (105.2, 105.6, 104, 104.2),
    (104.2, 104.6, 103.2, 103.5),                                                       # candle 1
    (103.5, 104.4, 102.4, 104.0),                                                       # candle 2: sweeps 103.2 and 103
    (104.0, 106.8, 103.9, 106.6), (106.6, 109.0, 106.0, 108.8),                         # expansion, gap 104.4-106.0
    (108.8, 109.2, 107.0, 107.2), (107.2, 107.4, 105.9, 106.1),                         # pullback into the gap
]
# M15 candles of the last two hours: into the gap, then a sharp turn.
ENTRY = [(107.2, 107.4, 106.9, 107.0), (107.0, 107.1, 106.5, 106.6), (106.6, 106.7, 106.1, 106.2),
         (106.2, 106.25, 105.9, 105.95), (105.95, 107.6, 105.92, 107.5)]


def _df(rows, step, end):
    idx = pd.DatetimeIndex([end - step * (len(rows) - i) for i in range(len(rows))])
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx, dtype=float).assign(volume=1.0)


def _case():
    lead = [(110 + (0.3 if i % 2 else -0.3), 110.6, 109.4, 110 - (0.3 if i % 2 else -0.3)) for i in range(60)]
    end_h1 = T0 + pd.Timedelta(hours=len(lead) + len(SETUP))
    h1 = _df(lead + SETUP, pd.Timedelta(hours=1), end_h1)
    now = end_h1 + pd.Timedelta(minutes=15)
    quiet = [(107.9 + (0.1 if i % 2 else -0.1), 108.1, 107.7, 107.9 - (0.1 if i % 2 else -0.1)) for i in range(61)]
    return h1, _df(quiet + ENTRY, pd.Timedelta(minutes=15), now), now


def _peer(h1, sweep=False):
    """A market that tracks this one but holds its low at the reversal (SMT) and closes candle 2 down (PSP)."""
    p = h1.copy()
    k = len(p) - 5
    p.iloc[k] = [103.9, 104.4, 102.3 if sweep else 103.6, 104.1 if sweep else 103.7, 1]
    p.iloc[-1] = [106.0, 107.4, 105.8, 107.0, 1]                       # PSP in the gap: closes up, this one down
    return p


def _mirror(df):
    return pd.DataFrame({"open": 220 - df["open"], "high": 220 - df["low"], "low": 220 - df["high"],
                         "close": 220 - df["close"], "volume": 1.0}, index=df.index)


def _run(direction="BUY", peer="default", price=None, **params):
    h1, m15, now = _case()
    pr = _peer(h1) if isinstance(peer, str) else peer
    if direction == "SELL":
        h1, m15 = _mirror(h1), _mirror(m15)
        pr = None if pr is None else _mirror(pr)
    ctx = SimpleNamespace(inst=INSTRUMENTS["XAUUSD"], price=price or float(m15["close"].iloc[-1]), spread=0.05,
                          now=now.to_pydatetime(), mtf=SimpleNamespace(indicators={"M15": {"atr": 0.4}}),
                          peers=None if pr is None else {"XAGUSD": {"H1": pr}})
    return mmxm.build(ctx, direction, {"H1": h1, "M15": m15}, params)


def test_buy_setup_entry_stop_and_targets():
    s = _run()
    assert s is not None and s.direction == "BUY" and s.status == "actionable" and s.order_type == "market"
    assert s.entry == pytest.approx(107.5) and s.entry_timeframe == "M15" and s.from_sweep
    assert s.stop == pytest.approx(105.9 - 0.1)                        # pullback low less 2x spread
    # The recent high (109.2) pays under 1.5R, so the whole position aims for the range high at 114.
    assert s.targets[0] == s.targets[2] == pytest.approx(114 - 0.05 * 1.7) and s.min_rr == 1.5
    assert any("swept the older swing low 103" in x for x in s.technical)
    assert s.expiry == s_now() + timedelta(hours=2)


def s_now():
    return _case()[2].to_pydatetime()


def test_sells_are_the_exact_mirror():
    b, s = _run(), _run("SELL")
    assert s.direction == "SELL" and s.stop > s.entry > s.targets[0]
    assert s.entry == pytest.approx(220 - b.entry) and s.stop == pytest.approx(220 - b.stop)
    assert s.targets == pytest.approx([220 - t for t in b.targets])
    assert _run("SELL", peer=None) is None


def test_two_targets_when_the_recent_high_pays():
    s = _run(min_rr=0.8)
    assert s.targets[0] < s.targets[1] == s.targets[2] and s.tp_weights == [0.5, 0.0, 0.5]
    assert _run(min_rr=0.8, targets="range").tp_weights is None
    assert _run(targets="internal") is None                             # 1.5R is not reached at the recent high


def test_related_markets_are_required_and_can_be_switched_off():
    assert _run(peer=None) is None                                      # no data: the rule cannot be checked
    same = _case()[0]
    assert _run(peer=same) is None                                      # moves in lockstep: no crack
    assert _run(peer=same, reversal_cic=0, continuation_cic=0) is not None
    assert _run(peer=None, reversal_cic=0, continuation_cic=0) is not None
    assert _run(peers={"XAUUSD": "XPTUSD"}) is None                     # compared with a market we have no data for


@pytest.mark.parametrize("params", [{"max_pullback": 0.3}, {"displacement_atr": 20},
                                    {"min_expansion_atr": 50}, {"min_range_atr": 20}, {"reversal_within_bars": 3},
                                    {"reversal_cic": 3, "peers": {"XAUUSD": ""}}, {"require_entry_gap": True}])
def test_each_rule_can_reject(params):
    off = {"reversal_cic": 0, "continuation_cic": 0} if "peers" not in params else {}
    assert _run(**off) is not None or off == {}
    assert _run(**{**off, **params}) is None


def test_a_slow_turn_is_consolidation_not_a_v():
    h1, m15, now = _case()
    flat = [(106.0, 106.3, 105.95, 106.1)] * 6                          # six more candles sitting at the gap
    slow = _df([tuple(r) for r in m15[["open", "high", "low", "close"]].to_numpy()[6:-1]] + flat + [ENTRY[-1]],
               pd.Timedelta(minutes=15), now)
    ctx = SimpleNamespace(inst=INSTRUMENTS["XAUUSD"], price=107.5, spread=0.05, now=now.to_pydatetime(),
                          mtf=SimpleNamespace(indicators={"M15": {"atr": 0.4}}), peers=None)
    off = {"reversal_cic": 0, "continuation_cic": 0}
    assert mmxm.build(ctx, "BUY", {"H1": h1, "M15": slow}, off) is not None         # 7 candles: still allowed
    assert mmxm.build(ctx, "BUY", {"H1": h1, "M15": slow}, {**off, "v_max_bars": 4}) is None


def test_wider_stop_at_the_reversal():
    assert _run(stop_at="reversal", min_rr=0.5).stop < 102.4


def test_inverse_market_reads_the_same_after_mirroring():
    h1, m15, now = _case()
    a = _run()
    ctx = SimpleNamespace(inst=INSTRUMENTS["XAUUSD"], price=107.5, spread=0.05, now=now.to_pydatetime(),
                          mtf=SimpleNamespace(indicators={"M15": {"atr": 0.4}}),
                          peers={"USDCHF": {"H1": _mirror(_peer(h1))}})
    b = mmxm.build(ctx, "BUY", {"H1": h1, "M15": m15}, {"peers": {"XAUUSD": "-USDCHF"}})
    assert b is not None and b.entry == a.entry and b.stop == a.stop


def test_missing_candles_give_no_signal():
    h1, _, _ = _case()
    gappy = _peer(h1)
    gappy = gappy.drop(gappy.index[-8:])                                # nothing around the reversal or the gap
    assert _run(peer=gappy) is None


def test_builtin_is_off_validated_and_lists_the_markets_to_load():
    assert "mmxm_continuation" in strat.DEFAULT_OFF and "mmxm_continuation" in setups.SELF_DIRECTED
    assert strat.strategy_key("MMXM continuation") == "mmxm_continuation"
    d = strat.duplicate_builtin("mmxm_continuation", "MMXM gold")
    assert d["direction"] == "both" and d["entry_timeframe"] == "M15" and d["base_params"]["reversal_cic"] == 2
    ok = strat.MmxmParams(peers={"eurusd": "gbpusd, -usdchf"})
    assert ok.peers == {"EURUSD": "GBPUSD, -USDCHF"}
    for bad in ({"EURUSD": "NOPE"}, {"EURUSD": "EURUSD"}, {"NOPE": "EURUSD"}):
        with pytest.raises(ValidationError):
            strat.MmxmParams(peers=bad)
    conf = {"builtins": ["mmxm_continuation"], "builtin_params": {"mmxm_continuation": {"peers": ok.peers}}}
    assert mmxm.peer_symbols(conf, "EURUSD") == ["GBPUSD", "USDCHF"] and mmxm.peer_symbols(conf, "XAUUSD") == ["XAGUSD"]
    assert mmxm.peer_symbols({"builtins": ["sweep_mss"]}, "EURUSD") == []
    for sym in mmxm.PEERS:                                               # the default table only names real instruments
        assert sym in INSTRUMENTS and all(p in INSTRUMENTS and p != sym for p, _ in mmxm.peers_of(sym))


def test_backtest_gives_related_markets_only_up_to_the_signal_time(monkeypatch):
    seen = []

    def spy(ctx, direction, frames, params=None):
        seen.append((ctx.now, ctx.peers))
        return None
    monkeypatch.setitem(setups.BUILDERS, "mmxm_continuation", spy)
    rng = np.random.default_rng(1)

    async def loader(inst, tf, s, e):
        rule = {"W1": "7D", "D1": "1D", "H1": "1h", "M15": "15min"}[tf]
        idx = pd.date_range(s, e, freq=rule, tz="UTC" if s.tzinfo is None else None)
        c = 1.1 + np.cumsum(rng.normal(0, 1e-4, len(idx)))
        return pd.DataFrame({"open": c, "high": c + 2e-4, "low": c - 2e-4, "close": c, "volume": 1.0}, index=idx), "test", False
    import asyncio
    start = pd.Timestamp("2026-10-06", tz="UTC").to_pydatetime()
    cfg = backtest.BTConfig(["EURUSD"], start, start + timedelta(hours=12), risk=RiskConfig(),
                            strategies={"builtins": ["mmxm_continuation"], "custom": []})
    rep = asyncio.run(backtest.run(None, None, cfg, history_loader=loader))
    assert rep["data"]["EURUSD"]["related_markets"] == ["GBPUSD"] and seen
    for now, peers in seen:
        assert set(peers) == {"GBPUSD"}
        assert peers["GBPUSD"]["H1"].index[-1] + timedelta(hours=1) <= now
        assert peers["GBPUSD"]["D1"].index[-1] + timedelta(days=1) <= now
