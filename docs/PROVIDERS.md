# Data providers: evaluation and integration

Researched December 2026. Prices and limits change, so confirm on each provider's pricing page
before subscribing.

## Load the platform puts on a provider

Per hourly cycle: about 70 instruments × (H1 + D1 + quote) in stage 1, plus 20 shortlisted × 4
timeframes in stage 2, so roughly **250 requests an hour**, bursty at the start of the hour. The
signal monitor adds one request per live signal every 5 minutes.

## Market data comparison

| Provider | Coverage relevant here | Bid/ask (real spread) | History | Limits / cost | Verdict |
|---|---|---|---|---|---|
| **MT5 via bridge** (e.g. Exness demo) | Whatever the broker account offers: Exness covers FX majors/crosses/exotics, XAU/XAG, oil, natural gas, platinum, palladium and base metals, index CFDs (USTEC, US30, US500, DE30, UK100, JP225) | **Yes**, broker prices | Limited by the terminal's bar history | Free with a demo login; needs a Windows PC running MT5 | **First choice where OANDA is unavailable** (e.g. Nigeria). Bridge in `mt5bridge/`. Code done, tested only against a fake terminal so far. |
| **OANDA v20** | All FX majors, crosses and most exotics, XAU/XAG crosses, WTI, Brent, natural gas, platinum, palladium, index CFDs (NAS100, US30, SPX500, DE30, UK100, JP225) | **Yes**, broker prices | Years of M5-monthly candles | Free with a demo (practice) account; generous rate limit | **Best fit** for FX, metals and indices: it is a broker feed, so entries, stops and spreads match what you'd trade. Availability depends on country: Nigeria is not on the OANDA Global Markets eligibility list, so check whether you can open a demo before relying on it. |
| **Twelve Data** | FX majors/crosses/exotics, metals (XAU/XAG USD/EUR), crypto; no index CFDs | No (mid only, spread unknown) | Deep | Free: 8 requests/min, 800/day. Grow from $29/month (55/min, no daily cap), Pro from $99 (610/min, WebSocket) | **Best fallback.** The free tier covers only ~3 full scans a day; Grow ($29) covers hourly scanning. Spread checks fall back to a warning. |
| **Binance public API** | Crypto spot (USDT pairs) | **Yes** | Deep | Free, no key | **Used for crypto.** Tested live. USDT is used as a USD proxy and disclosed. |
| Polygon.io / Massive | FX, crypto, metals | Quotes on paid plans | 2009+ | Currencies plan about $49/month; free tier discontinued | Good data, but costs more than Twelve Data Grow for less relevant coverage (no index CFDs). |
| Finnhub | FX, crypto | No | Varies | Free about 60/min for personal use; next paid tier is far more expensive | Not chosen: forex candle access on the free tier is uncertain, and paid tiers are priced for institutions. |
| Alpha Vantage | FX, crypto | No | Deep daily | Free 25 requests/day; from $49.99/month (75/min) | Free tier is far too small for hourly scanning. |
| Financial Modeling Prep | FX, crypto, indices | No | Deep | Paid tiers | Viable secondary source; not prioritised. |
| FXCM API | FX, CFDs | Yes | Deep | Needs an FXCM account | Possible broker alternative to OANDA where OANDA is unavailable. |
| CoinGecko | Crypto | No | Daily/hourly | Free with low limits | Not needed while Binance works. |

**Recommendation:** OANDA demo (if available to you) + Binance for crypto. If OANDA isn't
available, Twelve Data Grow ($29/month) + Binance. With Twelve Data only, the six index CFDs and
XAUJPY/XAGJPY have no source and are reported as "no provider" rather than guessed.

## How provider routing works

`FX_PROVIDERS` (default `["oanda","twelvedata"]`) and `CRYPTO_PROVIDERS` (default
`["binance","twelvedata"]`) set the order. The first configured provider that lists the instrument
is used; on failure the next is tried. If none covers an instrument, it is skipped with the reason
`no_provider`. Simulated data is only used when `ALLOW_SIMULATED_DATA=true`, and everything it
produces is labelled and never notified.

## Getting keys

### OANDA (recommended for FX, metals, indices)
1. Open a demo (practice) account at oanda.com.
2. In the account area, open *Manage API Access* and generate a personal access token.
3. Find the account ID (format `101-001-1234567-001`) in the account dashboard.
4. Set `OANDA_API_KEY`, `OANDA_ACCOUNT_ID`, `OANDA_ENVIRONMENT=practice`.

Endpoints used: `GET /v3/instruments/{instrument}/candles` (mid prices, completed candles only) and
`GET /v3/accounts/{id}/pricing` (bid/ask, tradeable flag). Daily candles use OANDA's default 17:00
New York alignment.

### Twelve Data (fallback)
1. Sign up at twelvedata.com and copy the API key from the dashboard.
2. Set `TWELVEDATA_API_KEY`. The client throttles itself to 8 requests/min by default; set
   `TWELVEDATA_REQUESTS_PER_MINUTE` to your plan's limit (e.g. 55 on Grow).

Endpoints used: `GET /time_series` (UTC, forming candle dropped) and `GET /price`.

### Binance (crypto)
No key. Uses `https://data-api.binance.vision` (`/api/v3/klines`, `/api/v3/ticker/bookTicker`).

### Crypto futures scanner (Binance USDT-M + Gate.io)
No keys. Every USDT perpetual on a crypto coin from:

- **Binance USDT-M** `https://fapi.binance.com`: `/fapi/v1/exchangeInfo` (perpetual, TRADING, quote USDT,
  underlying type COIN), `/fapi/v1/ticker/24hr` (24h volume), `/fapi/v1/klines`, `/fapi/v1/ticker/bookTicker`.
- **Gate.io** `https://api.gateio.ws/api/v4`: `/futures/usdt/contracts` (status trading, not delisting),
  `/futures/usdt/tickers` (24h volume, best bid/ask), `/futures/usdt/candlesticks`. Weekly and monthly
  candles are built from daily ones, because Gate's 7d/30d buckets are not calendar weeks/months.

Symbols are the exchange's own: `1000PEPEUSDT` (Binance), `PEPE_USDT` (Gate). Settings → Crypto futures
scanner switches each exchange on or off and picks the exchange for coins listed on both (one listing per
coin; prices of the two are never mixed). Defaults: both on, Binance preferred, coins under $1M 24h volume
skipped (set 0 to scan everything), BTC/ETH/SOL/XRP/BNB skipped because they are already scanned as spot,
and the 10 best futures get full multi-timeframe analysis each hour, separate from the forex shortlist.

Rate limits: Binance allows 2,400 weight/min per IP; we use at most `BINANCE_FUTURES_WEIGHT_PER_MINUTE`
(1,800) and follow the `X-MBX-USED-WEIGHT-1M` header. Gate allows 200 requests/10 s per endpoint; we use
`GATE_REQUESTS_PER_10S` (150). Quotes for all contracts come from one cached bulk request. A full scan of
~500 coins takes about 2-3 minutes. Binance answers HTTP 451 from restricted countries; the Settings page
then shows "refuses requests from your location" and Gate keeps working.

Futures signals are published and sent to Telegram like other crypto (crypto score threshold), but are never
auto-traded: auto-trading runs through the MT5 broker.

### Telegram
1. In Telegram, message **@BotFather**, send `/newbot`, choose a name and username, and copy the
   token.
2. Send any message to your new bot, then open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser and copy `message.chat.id`.
3. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`, then call `POST /api/notify/test` with your
   `X-API-Token` header to confirm.

### Claude API (optional)
Create a key at console.anthropic.com under *API Keys* (billed separately from a claude.ai
subscription). Set `ANTHROPIC_API_KEY`. Default model `claude-opus-5-5` with low effort; it writes one
short rationale per published signal.

## Calendar and news

Phase 1 uses the public weekly JSON calendar from Fair Economy (the Forex Factory calendar feed:
`nfs.faireconomy.media/ff_calendar_thisweek.json`) for event times, impact, forecast and previous
values. It has no actual results and covers the current week only. Review its terms before any
commercial use. Licensed replacements for phase 2: Trading Economics (calendar with actuals), and
for headlines FinancialJuice, FXStreet or a news API with a commercial licence. Reuters and
Bloomberg require enterprise contracts. No paywall or authentication is bypassed.

News RSS feeds read (`backend/app/data/news.py`), all published by their owners for RSS readers:

| Source | Feeds | Treated as |
|---|---|---|
| Federal Reserve | monetary-policy releases (falls back to all press releases), speeches and testimony | official |
| ECB, Bank of England, Bank of Japan | press releases | official |
| FXStreet, CoinDesk | news | media |
| Investing.com | Forex, Economic indicators, Commodities, Crypto (`/rss/news_1`, `_95`, `_11`, `_301`) | media |
| Myfxbook | latest forex news (`/rss/latest-forex-news`) | media |

Media feeds can be turned off together (`NEWS_MEDIA_FEEDS=false`) or one by one
(`NEWS_DISABLED_FEEDS=["Myfxbook"]`). Their RSS is offered for personal reading; check each
publisher's terms before any commercial or redistributed use. Some publishers block automated
readers from some networks; a blocked feed shows in the News page banner and is skipped, never
worked around. ForexFactory publishes no news feed and forbids scraping its site, so only its
calendar export (above) is used.

## Sentiment

- **CFTC Commitments of Traders** (official, weekly): `publicreporting.cftc.gov` Socrata API.
  If the dashboard says the CFTC refused the request (HTTP 403) or is rate-limiting (429), create a
  free app token: sign up / sign in at publicreporting.cftc.gov, open your profile's
  *Developer Settings*, choose *Create New App Token*, and put the token in `CFTC_APP_TOKEN` in
  `backend/.env`. The platform sends it as `X-App-Token`. Until COT can be fetched again, the last
  report fetched successfully is shown with its report date (COT only changes once a week).
- **Crypto Fear & Greed** (alternative.me): a daily index; the card shows today's value, the value
  seven days earlier, and when it was last updated.
- **Binance funding and open interest**: unavailable where Binance restricts its futures API; this is
  reported, never worked around.

## Charting

The dashboard embeds TradingView's free Advanced Chart widget (permitted embed; no private API).
Symbols map to `OANDA:EURUSD` / `BINANCE:BTCUSDT`. Webhook alerts from TradingView into the platform
are a phase 2 item.

## Integration status

| Integration | Status |
|---|---|
| MT5 bridge (Exness) | Code done; tested against a simulated terminal only. Run the checks in mt5bridge/README.md |
| Binance public market data | **Tested live** (Dec 12, 2026) |
| Binance USDT-M + Gate.io futures | Implemented and tested against recorded responses; **not yet tested live** (blocked from the build machine) |
| Fair Economy calendar | **Tested live** (Dec 12, 2026) |
| OANDA v20 | Implemented, **not yet tested** (no key) |
| Twelve Data | Implemented, **not yet tested** (no key) |
| Telegram | Implemented, **not yet tested** (no bot token) |
| Claude API | Implemented, **not yet tested** (no key) |
