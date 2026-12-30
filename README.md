# Trading Intelligence Platform

An analysis and recommendation platform for forex, metals, indices and crypto. It scans
70 instruments (44 forex pairs, 5 metals, 10 commodities, 6 indices, 5 crypto) every hour (WAT), ranks currency strength, runs top-down multi-timeframe
price-action analysis, and publishes only setups that score 75/100 or higher (80 for crypto, from backtest calibration), each with an
entry, stop-loss, three targets, position size and a full justification. Every published
signal is monitored and journaled.

**It does not place trades.** Live execution is out of scope for this release and would need
a separate, explicit approval mechanism.

## Status: phase 2 (news, sentiment, backtesting, dashboard)

| Area | State |
|---|---|
| Instrument registry (7 majors, 21 crosses, 16 exotics, 5 metals, 10 commodities, 6 indices, 5 crypto) | Done |
| Data providers: MT5 bridge (e.g. Exness), OANDA v20, Twelve Data, Binance public, with failover and freshness checks | Code done. **Binance tested live.** MT5 bridge tested against a simulated terminal only (setup: `mt5bridge/README.md`). OANDA and Twelve Data are untested until keys exist |
| Indicators (EMA 20/50/100/200, RSI, MACD, ATR, ADX, relative volume) | Done, unit-tested |
| Market structure (swings, HH/HL/LH/LL, BOS, CHOCH, liquidity sweeps, FVGs, order blocks, equal highs/lows) | Done, unit-tested |
| Key levels (D1/H4/H1 S/R clusters, supply/demand, PDH/PDL, PWH/PWL, Asian range, liquidity pools, round numbers) | Done |
| Currency strength engine (21 currencies, least-squares across all crosses, 1H/4H/24H/1W) | Done, unit-tested |
| Session intelligence (Asian/London/NY/overlap, DST-aware, WAT display) | Done, unit-tested |
| Setup generator (sweep + MSS, zone pullback, breakout-retest) + 100-point scoring | Done |
| Risk engine (position sizing with quote conversion, correlation exposure, daily budget) | Done, unit-tested |
| Hourly scheduler (WAT cron, idempotent cycle keys) + 5-minute signal monitor | Done |
| Journal (entry, TP1-3, SL, invalidation, expiry, MFE/MAE, hypothetical R) | Done, unit-tested |
| Telegram + in-app notifications with duplicate suppression | Code done. **Telegram untested until a bot token exists** |
| Economic calendar event-risk gating (Fair Economy weekly feed) | Done, tested live |
| Claude-written rationale (optional, never sets prices) | Code done, untested until an API key exists |
| REST API | Done |
| News intelligence: Fed, ECB, BoE (official) + CoinDesk (media) feeds, confirmed vs unconfirmed, keyword rules or Claude assessment, priced-in check, feeds into the fundamental score | Done, feeds tested live. BoJ blocked by this environment's network; FXStreet/CNBC refuse automated access (not bypassed). Claude assessment untested until a key exists |
| Sentiment: CFTC COT, crypto Fear & Greed, Binance funding/open interest | COT and Fear & Greed tested live. Binance futures refuses this server's location |
| Historical candle store + backtester (same engine as live, completed candles only, costs, walk-forward) | Done, run on 6 months of live crypto data (see docs/BACKTEST_RESULTS.md) |
| Next.js dashboard: overview, scanner, instrument, signals, news, performance (theoretical vs executed), backtests, settings | Done, checked in a browser against the live API |
| Trade insights: why each trade won or lost, and changes that would have improved the results, with their effect on win rate and average R | Done, tested on a 6-month crypto backtest |
| Learning: what each strategy earns in each market condition, suggested changes to auto-trading that wait for your approval, and a replay of whether adapting would have helped | Done, see docs/AUTO_TRADING.md |
| My trades: reads and analyses the trades you open by hand in MT5, compares them with auto-trading, suggests changes, and makes a strategy from them if they show an edge. Everything waits for your approval | Done, tested with sample trades on real crypto prices. Not yet run against a real MT5 account. See docs/AUTO_TRADING.md |
| Executed-trade journal (manual entry, kept apart from theoretical results) | Done |
| Email and push notifications, settings editing in the UI, Alembic migrations, Redis | Not started. Redis is not used yet |

## Quick start

**Windows with MT5 (Exness):** fill in `mt5bridge\.env` and `backend\.env`, then double-click `start-all.cmd`.

**Docker:**

```bash
cp backend/.env.example backend/.env    # add your keys (see docs/PROVIDERS.md)
docker compose up -d --build            # Postgres + API (8000) + worker + dashboard (3000)
open http://localhost:3000
```

Without Docker:

```bash
cd backend
pip install -r requirements-dev.txt
pytest
uvicorn app.api.main:app --reload       # API + dashboard
python -m app.worker                    # scheduler (hourly scan + monitor)
```

## Docs

- [Architecture and methodology](docs/ARCHITECTURE.md)
- [Database schema](docs/SCHEMA.md)
- [Data provider evaluation and API integration](docs/PROVIDERS.md)
- [Deployment](docs/DEPLOY.md)
- [Testing](docs/TESTING.md)

## Ground rules the code enforces

- No invented prices, levels or news: every number comes from provider candles or calendar data.
- Stale or missing data means no signal for that instrument, and the reason is shown.
- No trade without a stop-loss; minimum 1:2 reward-to-risk at TP1.
- Scores measure setup quality, not win probability.
- Simulated data (development only) is labelled everywhere and never notified.
