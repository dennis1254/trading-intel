# Database schema

PostgreSQL in production (SQLite works for local development and tests). Tables are created by
`Base.metadata.create_all` on startup; Alembic migrations are not set up yet. Definitions:
`backend/app/db/models.py`.

## candles
Completed-candle store for backtesting, filled by `app/data/history.py` on first use of a range. Simulated candles are never stored.

| Column | Type | Notes |
|---|---|---|
| symbol, timeframe, ts | text, text, timestamptz | Composite primary key |
| open, high, low, close, volume | float | |
| provider | text | Source of the candle |

## scan_runs
One row per hourly cycle.

| Column | Type | Notes |
|---|---|---|
| id | int PK | |
| cycle_key | text **unique** | `YYYY-MM-DDTHH` in WAT; idempotency key |
| started_at, finished_at | timestamptz | |
| status | text | running, ok, partial, failed |
| sessions | json | Sessions active at run time |
| instruments_scanned | int | |
| instruments_failed | json | symbol → reason (stale, data error, no provider) |
| published | int | Signals published this cycle |
| message | text | "NO VALID TRADE SETUP…" when nothing qualified |
| simulated | bool | True if any data came from the dev simulator |
| strength | json | Full currency strength report |
| top_opportunities | json | Top 10 ranked instruments |

## instrument_snapshots
Per-instrument scanner row and analysis for a run.

| Column | Type | Notes |
|---|---|---|
| id | int PK | |
| scan_id | FK scan_runs | indexed, cascade delete |
| symbol, category | text | |
| price, change_pct_24h, trend_strength, volatility, rel_volume, strength_diff, opportunity_score | float | |
| direction | text | bullish, bearish, sideways, mixed |
| tags | json | Scanner tags |
| analysis | json | MTF views, key levels, indicators, evaluated setups, event risk |
| data_status | text | ok or the rejection reason |

## signals
Published setups and their theoretical journal outcome.

| Column | Type | Notes |
|---|---|---|
| id | int PK | |
| scan_id | FK scan_runs | |
| dedupe_key | text, indexed | symbol:direction:setup:entry-bucket; blocks duplicates while live |
| created_at | timestamptz | Signal generation time |
| symbol, category, direction, setup_type, order_type | text | |
| entry, entry_zone_low, entry_zone_high, stop, tp1, tp2, tp3 | float | |
| rr | json | R:R at each target |
| score, score_breakdown, classification | float, json, text | |
| entry_timeframe, session | text | |
| expires_at | timestamptz | Signal expiry |
| payload | json | Full setup: justification, levels, position plan, correlation check, AI text |
| simulated | bool | |
| status | text | pending, triggered, tp1, tp2, tp3, stopped, invalidated, expired, closed |
| triggered_at, closed_at | timestamptz | |
| max_tp_hit | int | 0-3 |
| mfe, mae | float | In R |
| outcome_r, outcome_pnl | float | Hypothetical result in R and account currency |
| outcome_reason | text | Why it ended |

Index: `(status, symbol)`.

## signal_events
Lifecycle history: published, triggered, tp1, tp2, tp3, stopped, invalidated, expired, with price
and note.

## notifications
Delivery log. **Unique `(channel, signal_id, kind)`** guarantees each alert is sent once. The
`inapp` rows are the in-platform notification feed.

## executed_trades
Trades the user actually took (manual entry via `POST /api/journal/executed` or the Performance page), kept separate from theoretical signal performance. R is computed from entry, stop and exit; P&L is the broker's figure.

## user_settings
Risk and notification overrides (JSON). Phase 1 reads defaults from environment variables.

## backtest_runs
One row per backtest started from the API or dashboard.

| Column | Type | Notes |
|---|---|---|
| id | int | |
| created_at, finished_at | timestamptz | |
| status | text | running, ok, failed, cancelled |
| config | json | Request (symbols, period, threshold, folds) |
| summary | json | Metrics, breakdowns, walk-forward, limitations |
| trades | json | Every candidate trade with gross/cost/net R |
| error | text | Set when failed |
| simulated | bool | True if any input candles were simulated |

## news_items
Headlines from official and media feeds.

| Column | Type | Notes |
|---|---|---|
| uid | text, unique | Feed GUID or link hash, used to skip duplicates |
| source, title, url, published_at, summary | | As published; the dashboard links to the original |
| currencies, instruments, topics | json | Detected entities |
| analysis | json | impact, horizon, confirmed, official, currency_bias, instrument_bias, explanation |
| analysed_by | text | `rules` or the Claude model name |

## manual_trades
One row per trade you opened by hand, read from MT5 or from your journal. `entry_info` holds what the market looked like at
the entry, and `outcome` how far price went and what auto-trading's exits would have made. Never used to place an order.

## learned_rules
One row per strategy and kind of market that has had a suggestion on the Learning page. Strategy `*` means every strategy:
those come from your own trades (My trades page).

| Column | Type | Notes |
|---|---|---|
| key | text, unique | `strategy\|trait\|value`; trait is all, condition or session |
| active | text | `skip` or `half`: approved by you, applied to new auto-trades. Empty = nothing in force |
| proposed | text | `skip`, `half` or `lift`: waiting for your answer |
| dismissed, dismissed_trades | text, int | What you turned down, and how many trades it rested on |
| notified, notified_at | | The last suggestion announced on Telegram |
| stats | json | The group's record when last learned |
| updated_at, decided_at | timestamptz | |
