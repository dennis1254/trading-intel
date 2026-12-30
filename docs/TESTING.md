# Testing

```bash
cd backend
pip install -r requirements-dev.txt
pytest -q
```

## What is covered (40 backend tests + 9 bridge tests)

| Area | Tests |
|---|---|
| Indicators | EMA definition, RSI extremes, ATR on constant ranges |
| Market structure | Uptrend/downtrend detection with HH/HL labels and BOS, swing confirmation (no look-ahead), FVG detection |
| Resampling | Partial higher-timeframe bucket is dropped |
| Freshness | Stale candles rejected while open, not flagged when the market is closed |
| Sessions | London/NY DST shift in WAT, weekend closure for FX, 24/7 crypto, overlap detection |
| Currency strength | Recovers a known GBP > EUR > USD > JPY ordering from constructed crosses; scores in 0-100 |
| Risk | EURUSD and USDJPY lot sizes, XAUUSD never exceeding risk, correlated USD exposure flagged and offsetting exposure allowed, daily budget |
| Auto-trading exits | TP1 split, 2R limit, both parts managed as one trade, minimum lots, switching TP1 on a running trade, the same rules in backtests |
| Auto-trading backtest | Limits in time order across pairs, WAT day, daily loss with open trades, risk on the current balance, minimum lot, losing-streak rule, TP1 part banked, resting orders, break-even, end of day, skipped signals with reasons, API pairs and overrides |
| Monitor/journal | Full TP1-TP3 win (3R), break-even after TP1, stop-first on ambiguous candles, missed entry invalidated, expiry |
| Pipeline | Scan idempotency per hour slot, simulated data labelled and never notified, "no valid setup" message |
| Notifications | Duplicate suppression, message format (prices, R:R, score) |
| Registry | 7 majors, 21 crosses, 16 exotics, 5 metals, 10 commodities, 6 indices, 5 crypto |
| Backtesting | No look-ahead (only candles closed before t), cost in R for EURUSD and crypto, walk-forward fold selection, metrics, end-to-end simulated run |
| News | RSS/Atom parsing, XML entity-expansion rejected, BoE hike reads GBP bullish, admin items give no bias, rumour flagged unconfirmed, oil not used for CAD tone, priced-in detection |
| Journal | Executed-trade R multiple |
| Trade insights | Cause of each result from its path, losing groups suggested with win rate and average R, profitable groups never suggested, noise rarely called strong, nearer targets that win more but earn less listed as ones to avoid, API for signals, orders and backtests |
| Thresholds | Crypto publishes at 80, other assets at 75 |
| MT5 provider | Bridge responses mapped to quotes/candles, 404 symbol becomes DataUnavailable |
| MT5 bridge (`mt5bridge/tests`, fake terminal) | Exness Standard/Cent/raw symbol matching, auth, completed candles only, server-time detection and UTC conversion (incl. UTC+2/+3 DST scheme), history range |
| Trades opened by hand (`test_manual.py`) | What is picked up and left out, R with and without a stop, the comparison, suggestions needing both sides to lose, when a strategy is made and for which pairs, no approval without a backtest |

The dashboard has no unit tests; `npm run build` and `npm run lint` pass, and every page was
loaded in Chromium against the live API with no console errors.

Synthetic candles in tests are fixtures only. The running application never uses them; the dev
simulator is off by default and labels everything it touches.

## Live checks done so far

- Full crypto scan against live Binance data (Dec 12, 2026): 5 instruments scanned, MTF analysis,
  levels and setups evaluated; best setup scored 64, so the run correctly published nothing and
  stored "NO VALID TRADE SETUP".
- Calendar feed parsed live (103 events, 23 high impact for the week).
- All read API endpoints and the dashboard served against that scan.

## Checks to run once keys are added

1. `GET /api/status`: `providers_configured` lists `oanda` or `twelvedata`, and
   `instruments_without_provider` is empty (or only lists what the provider lacks).
2. `POST /api/notify/test` delivers a Telegram message.
3. `POST /api/scan` during a London or New York session: no `stale` or `data_error` failures in
   `/api/status` → `last_scan.failed`.
4. Compare a few scanner prices and key levels with the broker chart.

## Not yet tested

OANDA, Twelve Data, Telegram delivery and the Claude rationale have not been run against the real
services. The Docker images were not built in the development environment (no Docker daemon there).
