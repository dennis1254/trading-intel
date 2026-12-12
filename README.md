# Trading Intelligence Platform

An analysis and recommendation platform for forex, metals, indices and crypto. It scans
60 instruments (44 forex pairs, 5 metals, 6 indices, 5 crypto) every hour (WAT), ranks currency strength, runs top-down multi-timeframe
price-action analysis, and publishes only setups that score 75/100 or higher, each with an
entry, stop-loss, three targets, position size and a full justification. Every published
signal is monitored and journaled.

**It does not place trades.** Live execution is out of scope for this release and would need
a separate, explicit approval mechanism.

## Status: phase 1 (core engine)

| Area | State |
|---|---|
| Instrument registry (7 majors, 21 crosses, 16 exotics, 5 metals, 6 indices, 5 crypto) | Done |
| Data providers: OANDA v20, Twelve Data, Binance public, with failover and freshness checks | Code done. **Binance tested live.** OANDA and Twelve Data are untested until keys exist |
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
| REST API + interim single-page dashboard with TradingView chart | Done |
| News intelligence, sentiment (COT, funding), backtesting + walk-forward, Next.js dashboard, email/push | Phase 2 |

## Quick start

```bash
cp backend/.env.example backend/.env    # add your keys (see docs/PROVIDERS.md)
docker compose up -d --build            # Postgres + API (port 8000) + worker
open http://localhost:8000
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
