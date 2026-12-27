"""Bridge tests against a fake MT5 terminal (the real package is Windows-only)."""
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
from fastapi.testclient import TestClient

from bridge import Bridge, create_app, pick_symbol

EXNESS_STANDARD = ["EURUSDm", "GBPUSDm", "USDJPYm", "XAUUSDm", "XAGUSDm", "USTECm", "US30m", "US500m",
                   "DE30m", "UK100m", "JP225m", "BTCUSDm", "EURUSDm#"]


class FakeMT5:
    TIMEFRAME_M5, TIMEFRAME_M15, TIMEFRAME_M30, TIMEFRAME_H1 = 5, 15, 30, 16385
    TIMEFRAME_H4, TIMEFRAME_D1, TIMEFRAME_W1, TIMEFRAME_MN1 = 16388, 16408, 32769, 49153
    SYMBOL_TRADE_MODE_DISABLED, ACCOUNT_TRADE_MODE_DEMO = 0, 0

    def __init__(self, names, server_offset_h=0.0, stale=None):
        self.names, self.off = names, server_offset_h * 3600
        self.selected = set()
        self.stale = stale or {}   # symbol -> fixed server timestamp of its last tick

    def initialize(self, **kw): return True
    def terminal_info(self): return SimpleNamespace(connected=True)
    def last_error(self): return (1, "ok")
    def symbols_get(self): return [SimpleNamespace(name=n) for n in self.names]
    def symbol_select(self, n, on): self.selected.add(n); return n in self.names
    def account_info(self): return SimpleNamespace(server="Exness-MT5Trial", company="Exness", trade_mode=0)
    def symbol_info(self, n): return SimpleNamespace(trade_mode=4)

    def symbol_info_tick(self, n):
        t = self.stale.get(n, time.time() + self.off)
        return SimpleNamespace(bid=1.1, ask=1.1001, time=int(t), time_msc=int(t * 1000))

    def _bars(self, tf_min, n_bars, end_server):
        dt = np.dtype([("time", "i8"), ("open", "f8"), ("high", "f8"), ("low", "f8"), ("close", "f8"),
                       ("tick_volume", "i8")])
        start = (int(end_server) // (tf_min * 60)) * tf_min * 60 - (n_bars - 1) * tf_min * 60
        rows = [(start + i * tf_min * 60, 1.0, 1.2, 0.9, 1.1, 10) for i in range(n_bars)]
        return np.array(rows, dtype=dt)

    def copy_rates_from_pos(self, n, tf, pos, count):
        tf_min = {16385: 60, 15: 15}[tf]
        now_server = time.time() + self.off
        bars = self._bars(tf_min, count + pos, now_server)   # last bar is the forming one
        return bars[: len(bars) - pos]

    def copy_rates_range(self, n, tf, frm, to):
        self.range_args = (frm, to)
        tf_min = {16385: 60}[tf]
        bars = self._bars(tf_min, 48, to.timestamp())
        return bars[bars["time"] >= frm.timestamp()]


def client(fake, **env):
    b = Bridge(fake, {"BRIDGE_TOKEN": "t", **env})
    b.probe_wait = 0.01
    return TestClient(create_app(b), headers={"X-Bridge-Token": "t"}), b


def test_exness_standard_suffixes_resolve():
    m = {c: pick_symbol(c, EXNESS_STANDARD) for c in
         ["EURUSD", "XAUUSD", "NAS100", "US30", "SPX500", "GER40", "UK100", "JPN225", "BTCUSD"]}
    assert m == {"EURUSD": "EURUSDm", "XAUUSD": "XAUUSDm", "NAS100": "USTECm", "US30": "US30m",
                 "SPX500": "US500m", "GER40": "DE30m", "UK100": "UK100m", "JPN225": "JP225m", "BTCUSD": "BTCUSDm"}


def test_commodities_resolve():
    names = ["USOILm", "UKOILm", "XNGUSDm", "XPTUSDm", "XPDUSDm", "XCUUSDm", "XALUSDm", "XNIUSDm", "XPBUSDm", "XZNUSDm"]
    for n in names:
        assert pick_symbol(n[:-1], names) == n
    assert pick_symbol("USOIL", ["XTIUSD"]) == "XTIUSD" and pick_symbol("UKOIL", ["XBRUSD"]) == "XBRUSD"
    assert pick_symbol("USOIL", ["UKOILm"]) is None


def test_raw_and_cent_accounts_and_unknowns():
    assert pick_symbol("EURUSD", ["EURUSD", "EURUSDc"]) == "EURUSD"      # exact beats suffix
    assert pick_symbol("EURUSD", ["EURUSDc"]) == "EURUSDc"
    assert pick_symbol("GBPUSD", ["EURUSDm"]) is None
    assert pick_symbol("XAUUSD", ["GOLD"]) == "GOLD"
    assert pick_symbol("US30", ["#US30"]) == "#US30"
    assert pick_symbol("USDCNH", ["USDCNHm"]) == "USDCNHm"
    assert pick_symbol("NZDUSD", ["NZDUSDJPY"]) is None                 # not a suffix


def test_auth_required():
    c, _ = client(FakeMT5(EXNESS_STANDARD))
    assert c.get("/health", headers={"X-Bridge-Token": "wrong"}).status_code == 401


def test_candles_completed_only_and_utc_for_utc_server():
    c, _ = client(FakeMT5(EXNESS_STANDARD))
    r = c.get("/candles/EURUSD", params={"tf": "H1", "count": 5}).json()
    assert r["broker_symbol"] == "EURUSDm" and r["server_time"] == "utc"
    times = [datetime.fromisoformat(x["time"]) for x in r["candles"]]
    now = datetime.now(timezone.utc)
    assert len(times) == 5 and all(t + timedelta(hours=1) <= now for t in times)
    assert now - times[-1] < timedelta(hours=2)


def test_server_offset_converted_to_utc():
    c, b = client(FakeMT5(EXNESS_STANDARD, server_offset_h=3), MT5_SERVER_TIMEZONE="+3")
    r = c.get("/candles/EURUSD", params={"tf": "H1", "count": 3}).json()
    last = datetime.fromisoformat(r["candles"][-1]["time"])
    assert timedelta(0) < datetime.now(timezone.utc) - last < timedelta(hours=2)
    q = c.get("/quote/EURUSD").json()
    assert abs((datetime.fromisoformat(q["time"]) - datetime.now(timezone.utc)).total_seconds()) < 5


def test_auto_detects_offset():
    _, b = client(FakeMT5(EXNESS_STANDARD, server_offset_h=0))
    assert b.clock_mode() == "utc"
    _, b = client(FakeMT5(EXNESS_STANDARD, server_offset_h=5.5))
    assert b.clock_mode() == "+5.5"


def test_nyclose_round_trip():
    _, b = client(FakeMT5(EXNESS_STANDARD))
    for utc in (datetime(2026, 1, 15, 12, tzinfo=timezone.utc), datetime(2026, 7, 15, 12, tzinfo=timezone.utc)):
        server = b.to_server(utc, "nyclose")
        assert server.hour == (14 if utc.month == 1 else 15)                  # UTC+2 winter, UTC+3 summer
        assert b.to_utc(server.timestamp(), "nyclose") == utc


def test_history_range_filtered():
    c, _ = client(FakeMT5(EXNESS_STANDARD))
    end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
    start = end - timedelta(hours=10)
    r = c.get("/history/EURUSD", params={"tf": "H1", "start": start.isoformat(), "end": end.isoformat()}).json()
    times = [datetime.fromisoformat(x["time"]) for x in r["candles"]]
    assert times[0] >= start and times[-1] < end and len(times) == 10


def test_missing_symbol_is_404():
    c, _ = client(FakeMT5(EXNESS_STANDARD))
    assert c.get("/quote/USDTRY").status_code == 404
    assert c.get("/symbols", params={"names": "EURUSD,USDTRY"}).json() == {"EURUSD": "EURUSDm", "USDTRY": None}


def test_weekend_stale_tick_is_not_mistaken_for_an_offset():
    # Saturday: EURUSD's last tick is 12.5 h old (Friday close); BTC is live. Server runs on UTC.
    stale = time.time() - 12.5 * 3600 + 30
    names = ["EURUSD", "XAUUSD", "BTCUSD"]
    _, b = client(FakeMT5(names, stale={"EURUSD": stale, "XAUUSD": stale}))
    assert b.clock_mode() == "utc"


def test_no_live_ticks_refuses_instead_of_guessing():
    import pytest
    from fastapi import HTTPException
    stale = time.time() - 12.5 * 3600
    _, b = client(FakeMT5(["EURUSD"], stale={"EURUSD": stale}))
    with pytest.raises(HTTPException) as e:
        b.clock_mode()
    assert e.value.status_code == 503


def test_env_file_loading(tmp_path):
    from bridge import load_env_file
    f = tmp_path / ".env"
    f.write_text('BRIDGE_TOKEN=abc123   # comment\nMT5_SYMBOL_MAP={"NAS100": "USTEC"}\n# x=y\nEMPTY=\nBRIDGE_PORT=9000\n')
    env = {"BRIDGE_PORT": "8765"}
    load_env_file(str(f), env)
    assert env == {"BRIDGE_TOKEN": "abc123", "MT5_SYMBOL_MAP": '{"NAS100": "USTEC"}', "BRIDGE_PORT": "8765"}
