"""MT5 data bridge: serves candles and quotes from a running MetaTrader 5 terminal over HTTP.

Runs on the Windows PC where the MT5 terminal is installed and logged in (a demo login is
enough). Uses only the official `MetaTrader5` Python package. Data endpoints are read-only;
order endpoints (/trade/..., see trading.py) stay switched off unless MT5_TRADING=on is set.
The trading-intel backend calls it as the "mt5" data provider.

Times: MT5 stamps bars and ticks in the broker's *server* time. The bridge converts every
timestamp to UTC before returning it (see ServerClock). Exness servers run on UTC.

Run:  set BRIDGE_TOKEN=...  then  python bridge.py
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Header, HTTPException, Query

log = logging.getLogger("mt5bridge")

TF_MINUTES = {"M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440, "W1": 10080, "MN1": 43200}
NY = ZoneInfo("America/New_York")

# Broker naming differs. Each canonical symbol lists the base names brokers commonly use;
# account-type suffixes (Exness: "m" Standard, "c" Standard Cent, ...) are matched on top.
ALIASES: dict[str, list[str]] = {
    "XAUUSD": ["XAUUSD", "GOLD"], "XAGUSD": ["XAGUSD", "SILVER"],
    "USOIL": ["USOIL", "XTIUSD", "WTI", "WTIUSD"], "UKOIL": ["UKOIL", "XBRUSD", "BRENT", "BRENTUSD"],
    "XNGUSD": ["XNGUSD", "NATGAS", "NGAS"], "XPTUSD": ["XPTUSD", "PLATINUM"], "XPDUSD": ["XPDUSD", "PALLADIUM"],
    "NAS100": ["USTEC", "NAS100", "US100", "NDX100", "NQ100"],
    "US30": ["US30", "DJ30", "WS30", "DOW30"],
    "SPX500": ["US500", "SPX500", "SP500"],
    "GER40": ["DE30", "DE40", "GER40", "GER30", "DAX40"],
    "UK100": ["UK100", "FTSE100"],
    "JPN225": ["JP225", "JPN225", "NIKKEI225"],
    "BTCUSD": ["BTCUSD"], "ETHUSD": ["ETHUSD"],
    # Market reaction feeds for News Shock Retest (only if the broker offers them)
    "DXY": ["DXY", "USDX", "USDIDX"], "US10Y": ["US10Y", "UST10Y", "US10YR", "TNOTE"], "VIX": ["VIX", "USVIX", "VOLX"],
}
SUFFIX = re.compile(r"^[a-z0-9]{0,4}$|^[._#-][A-Za-z0-9]{0,6}$|^(cash|Cash|\.cash)$")


def load_env_file(path: str, env: dict) -> None:
    """Read KEY=VALUE lines from a .env file into env, without overriding variables already set."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8-sig") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip().strip('"').strip("'")
            if key.strip() and value:
                env.setdefault(key.strip(), value)


def load_mt5():  # separated so tests can inject a fake terminal
    import MetaTrader5  # type: ignore  # Windows-only official package
    return MetaTrader5


class Bridge:
    def __init__(self, mt5, env: dict | None = None):
        self.mt5 = mt5
        self.env = env if env is not None else dict(os.environ)
        self.lock = threading.Lock()   # the MT5 package is not thread-safe
        self.overrides: dict[str, str] = json.loads(self.env.get("MT5_SYMBOL_MAP") or "{}")
        self.tz_mode = (self.env.get("MT5_SERVER_TIMEZONE") or "auto").strip()
        self._resolved: dict[str, str | None] = {}
        self._clock: tuple[float, str] | None = None   # (checked_at, mode)
        self.connected = False
        self.probe_wait = 1.0

    # ------------------------------------------------------------------ terminal
    def connect(self) -> None:
        kw = {}
        if self.env.get("MT5_PATH"):
            kw["path"] = self.env["MT5_PATH"]
        if self.env.get("MT5_LOGIN"):
            kw.update(login=int(self.env["MT5_LOGIN"]), password=self.env.get("MT5_PASSWORD", ""),
                      server=self.env.get("MT5_SERVER", ""))
        if not self.mt5.initialize(**kw):
            raise RuntimeError(f"MT5 initialize failed: {self.mt5.last_error()}")
        self.connected = True

    def ensure(self) -> None:
        if not self.connected or self.mt5.terminal_info() is None:
            self.connected = False
            self.connect()

    # ------------------------------------------------------------------ symbols
    def resolve(self, canonical: str) -> str | None:
        canonical = canonical.upper()
        if canonical in self.overrides:
            return self.overrides[canonical]
        if canonical in self._resolved:
            return self._resolved[canonical]
        names = [s.name for s in (self.mt5.symbols_get() or [])]
        found = pick_symbol(canonical, names)
        self._resolved[canonical] = found
        return found

    def _select(self, name: str) -> None:
        if not self.mt5.symbol_select(name, True):
            raise HTTPException(502, f"MT5 could not select {name}: {self.mt5.last_error()}")

    # ------------------------------------------------------------------ server time
    def clock_mode(self) -> str:
        """'utc', 'nyclose' (UTC+2 winter / UTC+3 summer, the usual MT5 broker scheme) or '+H'."""
        if self.tz_mode != "auto":
            return self.tz_mode.lower()
        if self._clock and time.time() - self._clock[0] < 600:
            return self._clock[1]
        offset = self._detect_offset()
        now = datetime.now(timezone.utc)
        ny_close = 7 * 3600 + int(now.astimezone(NY).utcoffset().total_seconds())
        mode = "utc" if offset == 0 else "nyclose" if offset == ny_close else f"{offset / 3600:+g}"
        self._clock = (time.time(), mode)
        return mode

    def _detect_offset(self) -> int:
        """Offset of the server clock from UTC, from a tick that is provably live.

        A tick's timestamp alone cannot tell a server offset from a stale tick (at weekends the
        last EURUSD tick is many hours old). So a probe only counts if its tick time moves
        between two reads a few seconds apart. 24/7 symbols are probed first.
        """
        probes = [self.resolve(s) for s in ("BTCUSD", "ETHUSD", "EURUSD", "GBPUSD", "USDJPY", "XAUUSD")]
        for name in dict.fromkeys(filter(None, probes)):
            self.mt5.symbol_select(name, True)
            first = self.mt5.symbol_info_tick(name)
            if first is None or not first.time:
                continue
            for _ in range(6):
                time.sleep(self.probe_wait)
                tick = self.mt5.symbol_info_tick(name)
                if tick is not None and _tick_ms(tick) > _tick_ms(first):
                    diff = _tick_ms(tick) / 1000 - time.time()
                    rounded = round(diff / 1800) * 1800
                    if abs(diff - rounded) < 120 and -12 * 3600 <= rounded <= 14 * 3600:
                        return int(rounded)
                    break
        raise HTTPException(503, "Cannot detect the broker server time offset (no live ticks). "
                                 "Set MT5_SERVER_TIMEZONE to utc, nyclose or an offset like +2.")

    def to_utc(self, server_ts: float, mode: str) -> datetime:
        naive = datetime.fromtimestamp(server_ts, timezone.utc).replace(tzinfo=None)
        if mode == "utc":
            return naive.replace(tzinfo=timezone.utc)
        if mode == "nyclose":
            return (naive - timedelta(hours=7)).replace(tzinfo=NY).astimezone(timezone.utc)
        return (naive - timedelta(hours=float(mode))).replace(tzinfo=timezone.utc)

    def to_server(self, utc: datetime, mode: str) -> datetime:
        """UTC -> server wall time, returned tz-aware as UTC so MT5 reads the right epoch."""
        if mode == "utc":
            naive = utc.replace(tzinfo=None)
        elif mode == "nyclose":
            naive = utc.astimezone(NY).replace(tzinfo=None) + timedelta(hours=7)
        else:
            naive = utc.replace(tzinfo=None) + timedelta(hours=float(mode))
        return naive.replace(tzinfo=timezone.utc)

    # ------------------------------------------------------------------ data
    def _tf(self, tf: str):
        if tf not in TF_MINUTES:
            raise HTTPException(422, f"unsupported timeframe {tf}")
        return getattr(self.mt5, f"TIMEFRAME_{tf}")

    def _rows(self, rates, tf: str, mode: str) -> list[dict]:
        now = datetime.now(timezone.utc)
        out = []
        for r in rates if rates is not None else []:
            t = self.to_utc(float(r["time"]), mode)
            if tf == "MN1":
                close = (t.replace(day=28) + timedelta(days=4)).replace(day=1)
            else:
                close = t + timedelta(minutes=TF_MINUTES[tf])
            if close > now:
                continue   # still forming
            out.append({"time": t.isoformat(), "open": float(r["open"]), "high": float(r["high"]),
                        "low": float(r["low"]), "close": float(r["close"]), "volume": float(r["tick_volume"])})
        return out

    def _need(self, canonical: str) -> str:
        name = self.resolve(canonical)
        if not name:
            raise HTTPException(404, f"{canonical} is not offered by this MT5 account")
        return name

    def candles(self, canonical: str, tf: str, count: int) -> dict:
        with self.lock:
            self.ensure()
            name = self._need(canonical)
            self._select(name)
            mode = self.clock_mode()
            # Position 0 is the forming bar; start at 1 for completed bars only.
            rates = self.mt5.copy_rates_from_pos(name, self._tf(tf), 1, count)
            if rates is None or len(rates) == 0:
                time.sleep(1.0)   # first request for a symbol can trigger a history download
                rates = self.mt5.copy_rates_from_pos(name, self._tf(tf), 1, count)
            rows = self._rows(rates, tf, mode)
        if not rows:
            raise HTTPException(502, f"no candles for {name} {tf}: {self.mt5.last_error()}")
        return {"symbol": canonical, "broker_symbol": name, "timeframe": tf, "server_time": mode, "candles": rows}

    def history(self, canonical: str, tf: str, start: datetime, end: datetime) -> dict:
        with self.lock:
            self.ensure()
            name = self._need(canonical)
            self._select(name)
            mode = self.clock_mode()
            rates = self.mt5.copy_rates_range(name, self._tf(tf), self.to_server(start, mode), self.to_server(end, mode))
            rows = [r for r in self._rows(rates, tf, mode) if start <= datetime.fromisoformat(r["time"]) < end]
        if not rows:
            raise HTTPException(502, f"no history for {name} {tf}: {self.mt5.last_error()}")
        return {"symbol": canonical, "broker_symbol": name, "timeframe": tf, "server_time": mode, "candles": rows}

    def quote(self, canonical: str) -> dict:
        with self.lock:
            self.ensure()
            name = self._need(canonical)
            self._select(name)
            mode = self.clock_mode()
            tick = self.mt5.symbol_info_tick(name)
            info = self.mt5.symbol_info(name)
        if tick is None or not tick.bid or not tick.ask:
            raise HTTPException(502, f"no tick for {name}: {self.mt5.last_error()}")
        ts = tick.time_msc / 1000 if getattr(tick, "time_msc", 0) else tick.time
        tradeable = info is not None and info.trade_mode != getattr(self.mt5, "SYMBOL_TRADE_MODE_DISABLED", 0)
        return {"symbol": canonical, "broker_symbol": name, "bid": float(tick.bid), "ask": float(tick.ask),
                "time": self.to_utc(ts, mode).isoformat(), "tradeable": bool(tradeable)}

    def health(self) -> dict:
        with self.lock:
            self.ensure()
            acc = self.mt5.account_info()
            term = self.mt5.terminal_info()
            demo = acc is not None and acc.trade_mode == getattr(self.mt5, "ACCOUNT_TRADE_MODE_DEMO", 0)
            try:
                mode = self.clock_mode()
            except HTTPException as exc:
                mode = f"unknown: {exc.detail}"
        return {"connected": True, "server": getattr(acc, "server", None), "company": getattr(acc, "company", None),
                "demo_account": demo, "terminal_connected": bool(getattr(term, "connected", False)),
                "server_time": mode}


def _tick_ms(tick) -> int:
    return int(getattr(tick, "time_msc", 0) or tick.time * 1000)


def pick_symbol(canonical: str, names: list[str]) -> str | None:
    """Exact name first, then a known alias, each allowing an account-type suffix/prefix."""
    bases = ALIASES.get(canonical, [canonical])
    best: tuple[int, int, str] | None = None
    for name in names:
        for rank, base in enumerate(bases):
            if name.upper() == base:
                key = (0, rank, name)
            elif name.upper().startswith(base) and SUFFIX.match(name[len(base):]):
                key = (1, rank, name)
            elif name.upper().endswith(base) and len(name) - len(base) <= 1 and not name[0].isalnum():
                key = (2, rank, name)   # e.g. "#US30"
            else:
                continue
            if best is None or key < best:
                best = key
    return best[2] if best else None


# ---------------------------------------------------------------------- HTTP app
def create_app(bridge: Bridge) -> FastAPI:
    token = bridge.env.get("BRIDGE_TOKEN")
    if not token:
        raise RuntimeError("Set BRIDGE_TOKEN before starting the bridge.")

    def auth(x_bridge_token: str | None = Header(default=None)):
        if x_bridge_token != token:
            raise HTTPException(401, "bad bridge token")

    app = FastAPI(title="MT5 data bridge", dependencies=[Depends(auth)])

    @app.get("/health")
    def health():
        return bridge.health()

    @app.get("/symbols")
    def symbols(names: str):
        with bridge.lock:
            bridge.ensure()
            return {n: bridge.resolve(n) for n in names.upper().split(",") if n}

    @app.get("/quote/{symbol}")
    def quote(symbol: str):
        return bridge.quote(symbol)

    @app.get("/candles/{symbol}")
    def candles(symbol: str, tf: str, count: int = Query(500, ge=1, le=5000)):
        return bridge.candles(symbol, tf, count)

    @app.get("/history/{symbol}")
    def history(symbol: str, tf: str, start: datetime, end: datetime):
        s = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
        e = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
        return bridge.history(symbol, tf, s, e)

    from trading import Trader, router
    bridge.trader = Trader(bridge)
    app.include_router(router(bridge.trader))
    return app


if __name__ == "__main__":  # pragma: no cover
    import uvicorn
    logging.basicConfig(level=logging.INFO)
    load_env_file(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"), os.environ)
    b = Bridge(load_mt5())
    b.connect()
    uvicorn.run(create_app(b), host=os.environ.get("BRIDGE_HOST", "127.0.0.1"),
                port=int(os.environ.get("BRIDGE_PORT", "8765")))
