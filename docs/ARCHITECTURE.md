# Architecture and methodology

## Components

```
                ┌──────────────────────── worker (python -m app.worker) ───────────────────────┐
                │  APScheduler, tz=Africa/Lagos                                                 │
                │   • hourly scan  (minute :01 WAT)  → Scanner.run()                            │
                │   • every 5 min  → run_monitor()  (signal lifecycle + journal)                │
                └───────────────┬───────────────────────────────────────────────┬──────────────┘
                                │                                               │
   OANDA v20 ─┐                 ▼                                               ▼
   Twelve Data├─► MarketData (routing, failover, freshness) ──► analysis ──► engine ──► PostgreSQL
   Binance   ─┘                                              indicators    strength      │
   Fair Economy calendar ──────────────────────────────────► structure     setups        │
                                                             levels, mtf   scoring       │
                                                                           risk          │
                                                                           monitor       │
                                    Claude API (rationale only) ◄──────────┘             │
                                    Telegram / in-app ◄── Notifier (idempotent) ◄────────┤
                                                                                         ▼
                                 FastAPI (app.api.main) ── REST + dashboard ── browser
```

| Module | Responsibility |
|---|---|
| `app/instruments.py` | Instrument registry, provider symbols, contract specs |
| `app/data/providers.py` | OANDA, Twelve Data, Binance adapters; SimulatedProvider (dev only) |
| `app/data/service.py` | Provider chain per asset class, failover, freshness validation |
| `app/data/calendar.py` | Scheduled economic events, event-risk window per instrument |
| `app/analysis/indicators.py` | EMA, RSI, MACD, ATR, ADX, relative volume |
| `app/analysis/structure.py` | Swings, HH/HL/LH/LL, BOS, CHOCH, sweeps, FVGs, order blocks, equal highs/lows |
| `app/analysis/levels.py` | Key levels with reason, confirmation and invalidation text |
| `app/analysis/mtf.py` | Top-down bias across MN1/W1/D1/H4 and conflicts with lower timeframes |
| `app/engine/strength.py` | Currency strength meter |
| `app/engine/sessions.py` | Sessions, DST, market hours, session suitability |
| `app/engine/setups.py` | Setup builders, hard gates, 100-point scoring |
| `app/engine/risk.py` | Position sizing, correlation exposure, daily budget |
| `app/engine/scanner.py` | The hourly cycle, ranking, publishing, persistence |
| `app/engine/monitor.py` | Lifecycle tracking, MFE/MAE, hypothetical outcome |
| `app/engine/ai.py` | Claude rationale from computed facts |
| `app/notify/telegram.py` | Message formatting and de-duplicated delivery |
| `app/api/main.py` | REST API and dashboard |

## Hourly cycle

1. **Idempotency.** The run claims a cycle key `YYYY-MM-DDTHH` (WAT) with a unique constraint. A
   second run in the same hour slot exits immediately. Manual runs get their own key.
2. **Session gate.** In an active session the full universe is scanned. Outside sessions and at
   weekends only 24/7 crypto is scanned.
3. **Stage 1 (all instruments):** H1 (600 bars), D1 (300 bars) and a live quote. Each instrument is
   rejected for the cycle if the market is closed, data is missing, the last completed candle is
   older than 2 bars + 10 minutes, or the quote is older than 3 minutes. The reason is stored.
4. **Currency strength** from H1 of every FX pair that passed.
5. **Scanner row** per instrument: price, 24h change, direction, trend strength, ATR volatility,
   relative volume, strength differential, tags (trending, bullish, bearish, sideways, unusual
   volatility, strong momentum, potential breakout or reversal, news event risk) and a preliminary
   opportunity score used only to shortlist.
6. **Stage 2 (top 15 + the 5 strongest currency-strength pairings):** W1, MN1, M15, M5 are fetched;
   H4 is resampled from H1 and M30 from M15 (the last partial bucket is dropped).
7. **MTF analysis, key levels, setup generation, scoring** (below).
8. **Publish** at most 5 setups scoring ≥ 75 with no failed gate, skipping any idea that is already
   live (same instrument, direction, type and entry bucket). Correlated exposure adds a warning.
9. **Notify** (Telegram + in-app) once per signal per event.
10. If nothing qualifies, the run stores `NO VALID TRADE SETUP. WAIT FOR BETTER MARKET CONDITIONS.`

## Top-down bias

Each timeframe gets a structure trend (from the last swings and the last BOS/CHOCH) and an EMA
stack reading. Bias = weighted average over MN1 (0.5), W1 (1.0), D1 (2.0), H4 (1.5), where
structure counts 70% and EMAs 30% (price action over indicators). Bias is bullish ≥ 0.35, bearish
≤ −0.35, otherwise neutral. **A neutral bias produces no setups.** Conflicts (D1 vs H4, H4 vs H1,
W1 vs D1) are reported on every setup.

## Setup types

All three require a non-neutral bias and trade in its direction.

| Setup | Preconditions | Entry | Stop | Status |
|---|---|---|---|---|
| Liquidity sweep + market structure shift | M15 sweep of a swing level, then an M15 CHOCH in the bias direction within 16 bars | Limit at the FVG or order block left by the displacement, else retest of the CHOCH level | Beyond the sweep extreme + buffer | Actionable |
| Trend pullback to demand/supply | Unmitigated H4, H1, M30 or M15 order block or FVG in the bias direction within 1 ATR of price; highest timeframe first | Close of the candle pattern (market if price is there or better) | Beyond the zone and the pattern + buffer | Actionable only after a bullish (demand) or bearish (supply) candle pattern closes at the zone on M15 or higher, else pending confirmation |
| Breakout and retest | H1 BOS in the bias direction within 10 bars, price within 0.6 ATR of the broken level | Limit at the level | Beyond the prior swing + buffer | Pending confirmation |

Buffer = max(0.1 × ATR of the entry timeframe, 2 × spread, 1 pip).

**Targets** are the nearest opposing real levels (S/R clusters, supply/demand, previous day/week
highs and lows, Asian range, equal highs/lows) at least 2R away for TP1 and at least 0.5R apart.
Targets sit slightly in front of the level. If fewer than three real levels exist, the rest are
R-multiple projections, labelled as such.

**Hard gates** (any failure rejects the setup; it is never scored around):

- TP1 reward-to-risk below the configured minimum (default 1:2).
- Price already more than 0.5R beyond the entry (do not chase).
- Spread above 15% of the stop distance, or above the instrument's spread limit.

High-impact news in the next 2 hours downgrades an actionable setup to pending and adds a warning.

## Scoring (100 points)

| Criterion | Max | How points are earned |
|---|---:|---|
| Higher-timeframe alignment | 20 | D1 trend 8, H4 trend 7, W1 trend 5 (half if ranging but EMAs aligned) |
| Market structure | 15 | Entry-TF trend 5, latest entry-TF BOS/CHOCH in direction 5, H1 trend 5 |
| Support/resistance and liquidity | 15 | Anchored on a detected zone 6, liquidity sweep 4 (2 if only on H1), clear path to TP1 with no major opposing level 5 |
| Entry confirmation | 15 | Confirmed 15, pending 6 |
| Risk-to-reward (TP2) | 15 | ≥4R 15, ≥3R 13, ≥2.5R 11, ≥2R 9 |
| Momentum and volatility | 7 | MACD histogram aligned 3, ATR 0.7-1.8× its median 4 |
| Overbought / oversold | 3, down to -5 | H1 RSI(14), overbought at 70+ and oversold at 30 or less (levels and penalty adjustable under Settings → Trade rules). BUY into overbought or SELL into oversold: -5 plus a warning. BUY from oversold, SELL from overbought, or RSI with room to run (BUY 45-70, SELL 30-55): 3. Otherwise 1 |
| Fundamentals and news | 10 | Currency strength differential up to 4 (unknown 1.5); event risk 3: no high-impact event for related currencies within 2 h (unknown 1.5); news alignment 3: supports 3, neutral or none 1.5, opposes 0 plus a warning |

Classification: 90+ Excellent, 80-89 High quality, 75-79 Qualified, 60-74 Moderate (not
published), below 60 Avoid. The score is a quality rating, not a probability. Calibration against
outcomes uses backtests by score band (docs/BACKTEST_RESULTS.md) and the journal's live results.

News alignment uses recent items mentioning the instrument's currencies. Items whose move since
publication already exceeds 1.5× H1 ATR in the news direction count as priced in and are ignored;
unconfirmed items carry 30% weight.

## Currency strength

For every FX pair A/B: volatility-adjusted log return over the window (return divided by the pair's
own H1 return standard deviation × √bars). Then solve `s_A − s_B = r_AB` for all pairs at once by
least squares with Σs = 0. Each currency's strength therefore uses every cross it trades in plus the
triangulated strength of its counterparts, never one pair. Raw strengths map to 0-100 with
`50 + 50·tanh(z/2)`. Outputs: ranking, strongest/weakest, 1H/4H/24H/1W scores, 4H change (emerging
or weakening), 1H acceleration, divergence (daily vs 4H disagreement) and a coverage count. Exotic
currencies with one pair are flagged as low coverage.

Strong-vs-weak pairings (differential ≥ 30) are added to the deep-analysis shortlist but never
trigger a trade on their own.

## Risk engine

`lots = floor((balance × risk%) / (stop distance × contract size × quote→account rate), 0.01)`.
Quote conversion uses live mids (direct, inverse, or triangulated through USD). Rounding is always
down so actual risk never exceeds the configured risk. Correlation control nets exposure per
currency in R units across live signals (BUY EURUSD = +1 EUR, −1 USD) and warns when a new signal
pushes a currency beyond 1.5R. Daily budget: max loss 2% and max 2 trades per day by default, applied
to the user's executed trades.

## Monitoring and journal

Every 5 minutes, completed candles since the last check are walked forward (M5 for the first 24 h,
then M15, then H1). Events: triggered, TP1, TP2, TP3, stopped, invalidated (stop breached or TP1
reached before entry), expired (M15 setups 4 h, H1 setups 12 h). MFE and MAE are tracked in R.

Hypothetical outcome convention: one third closes at each TP, the stop moves to break-even after
TP1, a candle touching both stop and target counts as stopped, and a trade open for 5 days is closed
at the last price. This is theoretical signal performance and is reported separately from executed
trades (`executed_trades` table).

## Trade insights

`engine/insights.py`, shown on the **Trade insights** page (`GET /api/insights`), on closed signals and on backtest
trades. It uses recorded trades only: no AI key is needed, and it never changes a setting.

**Why one trade won or lost** is read from its path. A stop-out that never reached +0.3R "went against the entry almost
at once", one that was at +1R or more first "gave it back", and one that ended level before costs was lost to costs.
Orders (auto-trades and the executed-trade journal) have no recorded price path, so they are explained by their exit
reason, next to how the same signal did on its own. Weak and strong score components, the session, the market condition
and the results of similar trades are listed beside it as conditions, not as proof of the cause.

**Suggestions** replay each possible change over the trades: skipping a session, pair, strategy, strategy on one pair,
weekday, market condition, stretched entry or weak score component, raising the minimum score, or taking the whole
trade off at +0.5R, +1R, +1.5R or TP1. Rules:

- At least 30 closed trades, and at least 10 removed and 10 kept.
- The removed trades must have lost money overall and done worse than the rest in both halves of the history. A group
  that wins less often but still makes money is never suggested.
- The gap must be larger than chance (p ≤ 0.05). "Strong evidence" also passes after allowing for the number of changes
  checked (Benjamini-Hochberg, 5%). Anything else is "Early sign, backtest first".
- With 60 trades or more, the skip rules are chosen again from the first 60% and applied to the later 40%.
- Changes that raise the win rate but lower average R are listed separately, as ones to avoid.

Limits: when one candle touches both the stop and a nearer target, their order is unknown, so nearer-target
estimates lean slightly optimistic. Skipping a trade could also have freed room for another one, which is not modelled.
Backtest trades still open when the data ended are left out.

## AI's role

Claude receives the computed facts for a published setup and writes a 2-4 sentence rationale,
instructed to use no number that is not in the facts. It does not choose instruments, levels,
scores or sizes. If the API is unavailable, the signal is still published with its deterministic
justification.

## Reliability

- Provider calls retry with exponential backoff on 429/5xx/network errors, then fail over to the next
  provider in the chain. A failed instrument is isolated and recorded; the cycle continues.
- The scheduler uses `max_instances=1`, `coalesce` and a misfire grace window; the cycle key prevents
  duplicates across restarts and multiple workers.
- Notifications claim a unique `(channel, signal_id, kind)` row before sending.
- Secrets come only from environment variables. Write endpoints require `X-API-Token`.
