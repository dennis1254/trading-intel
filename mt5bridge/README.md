# MT5 data bridge

Feeds forex, metals and index prices from a MetaTrader 5 terminal to the backend, using the official
`MetaTrader5` Python package. It can also place and manage orders for auto-trading, but only when
`MT5_TRADING=on` is set, and only on demo logins unless `MT5_ALLOW_LIVE=yes` is also set. See
[docs/AUTO_TRADING.md](../docs/AUTO_TRADING.md).

**Status:** connected to a real Exness MT5 demo terminal (Exness-MT5Trial9) on Dec 12, 2026: login,
symbol mapping and quotes worked. That run exposed a weekend server-time bug, fixed in the next
release; re-run the checks after updating.

## Why a bridge

The `MetaTrader5` package only runs on Windows, next to an installed and logged-in MT5 terminal.
The bridge is a small web service on that PC. The backend calls it as the `mt5` provider, the same
way it calls OANDA or Twelve Data.

```
MT5 terminal (Exness demo) <-> bridge.py (Windows, port 8765) <-> backend scanner/worker
```

## 1. Account: use an Exness demo login for the data feed

- In the Exness Personal Area, open a **demo MT5 account** (free, no deposit). Demo prices track the
  live market closely, though spreads can differ slightly from a real account. Using a demo login
  keeps your real-money credentials away from this script.
- Prefer the **Standard** (or Pro / Raw Spread) account type over Standard Cent. Cent accounts quote
  the same prices, but contract sizes differ, and the backend sizes positions in standard lots.
- Note the login number, password and server name (for example `Exness-MT5Trial8`).

## 2. Install on the Windows PC

1. Install the MT5 terminal from Exness and log in to the demo account.
2. In MT5: Tools → Options → Charts → set *Max. bars in chart* to *Unlimited*. This gives backtests
   enough history.
3. Install Python 3.12 or 3.13 (64-bit) from python.org.
4. Copy the `mt5bridge` folder to the PC, then in a terminal:

```bat
cd mt5bridge
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

## 3. Configure and run

Easiest: copy `.env.example` to `.env` in this folder, set `BRIDGE_TOKEN` there, then use
`start-all.cmd` in the repository root (starts everything). Or run the bridge alone:

```bat
set BRIDGE_TOKEN=pick-a-long-random-string
rem Optional. Without these the bridge attaches to the terminal that is already open and logged in.
rem set MT5_LOGIN=12345678
rem set MT5_PASSWORD=...
rem set MT5_SERVER=Exness-MT5Trial8
rem set MT5_PATH=C:\Program Files\MetaTrader 5 EXNESS\terminal64.exe
python bridge.py
```

It listens on `127.0.0.1:8765` by default. Leave the MT5 terminal running. The bridge reconnects if
the terminal restarts. If the PC sleeps or MT5 is closed, scans report the data as unavailable and
publish nothing for those instruments. They never fall back to made-up prices.

### Settings

| Variable | Default | Meaning |
|---|---|---|
| `BRIDGE_TOKEN` | required | Shared secret; the backend sends it as `X-Bridge-Token` |
| `BRIDGE_HOST` / `BRIDGE_PORT` | `127.0.0.1` / `8765` | Use `0.0.0.0` only when the backend runs in Docker on this PC (see below) |
| `MT5_SERVER_TIMEZONE` | `auto` | Broker server clock: `auto`, `utc`, `nyclose` (UTC+2 winter / UTC+3 summer), or a fixed offset such as `+2` |
| `MT5_SYMBOL_MAP` | none | JSON overrides, e.g. `{"NAS100": "USTECm", "GER40": "DE30m"}` . Also for the News Shock market reaction feeds: `{"DXY": "DXYm", "VIX": "VIX.f"}` |
| `MT5_LOGIN`, `MT5_PASSWORD`, `MT5_SERVER`, `MT5_PATH` | none | Only needed to log in from the script |

### Symbol names

The bridge matches each platform symbol to the broker's name automatically. It accepts an exact
name, a known alias, and an account-type suffix. On an Exness Standard account that gives, for
example:

| Platform | Exness Standard |
|---|---|
| EURUSD, XAUUSD, XAGUSD | EURUSDm, XAUUSDm, XAGUSDm |
| USOIL, UKOIL, XNGUSD | USOILm, UKOILm, XNGUSDm |
| XPTUSD, XPDUSD | XPTUSDm, XPDUSDm |
| XCUUSD, XALUSD, XNIUSD, XPBUSD, XZNUSD | XCUUSDm, XALUSDm, XNIUSDm, XPBUSDm, XZNUSDm |
| NAS100 | USTECm |
| US30, SPX500 | US30m, US500m |
| GER40, UK100, JPN225 | DE30m, UK100m, JP225m |

Other account types work the same way (`c` for Cent, or no suffix). Check what was picked with
`/symbols` (below) and fix any mismatch with `MT5_SYMBOL_MAP`. Instruments the account does not
offer return 404, and the backend moves on to the next provider or skips them.

### Server time

MT5 stamps candles in the broker's server time. The bridge converts everything to UTC. In `auto`
mode it watches a symbol whose ticks are moving (Bitcoin first, since it trades at weekends) and
compares its tick time with the real clock. Stale ticks are ignored, because a Friday-close tick
read on Saturday would otherwise look like a 12-hour offset. If no live tick is found the bridge
refuses to serve data instead of guessing. Exness demo servers report UTC, which `/health` shows as
`server_time: "utc"`. You can pin it with `MT5_SERVER_TIMEZONE=utc`.

## 4. Connect the backend

In `backend/.env`:

```
MT5_BRIDGE_URL=http://127.0.0.1:8765          # backend running directly on the same PC
# MT5_BRIDGE_URL=http://host.docker.internal:8765   # backend in Docker Desktop on the same PC
MT5_BRIDGE_TOKEN=the-same-random-string
```

`FX_PROVIDERS` defaults to `["mt5","oanda","twelvedata"]`, so MT5 is used first whenever the URL is set.

- **Docker Desktop on the same PC:** start the bridge with `set BRIDGE_HOST=0.0.0.0`. When Windows
  Firewall asks, allow **Private networks only**. The token still protects every request.
- **Backend on a cloud server:** the bridge must not be exposed to the open internet. Use a private
  tunnel such as Tailscale and point `MT5_BRIDGE_URL` at the PC's tailnet address.

## 5. Checks before trusting it

Replace `TOKEN` with your value:

```bat
curl -H "X-Bridge-Token: TOKEN" http://127.0.0.1:8765/health
curl -H "X-Bridge-Token: TOKEN" "http://127.0.0.1:8765/symbols?names=EURUSD,XAUUSD,NAS100,US30,SPX500,GER40,UK100,JPN225,USDNGN"
curl -H "X-Bridge-Token: TOKEN" http://127.0.0.1:8765/quote/EURUSD
curl -H "X-Bridge-Token: TOKEN" "http://127.0.0.1:8765/candles/XAUUSD?tf=H1&count=3"
```

1. `/health`: `demo_account` is true and `server_time` is `utc` for Exness.
2. `/symbols`: every name maps to a real symbol in your Market Watch.
3. `/quote/EURUSD`: bid/ask match the terminal, and the time is within a few seconds of now in UTC.
4. `/candles`: the last candle's time is the most recent *completed* hour in UTC (WAT minus 1 hour).
5. In the dashboard, Settings shows `mt5` under market data, and the overview no longer lists
   forex instruments as having no provider.

## Tests

```bash
pip install fastapi httpx numpy pytest
pytest -q     # uses a fake terminal; the real package is not needed
```
