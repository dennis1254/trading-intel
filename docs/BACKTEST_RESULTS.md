# Backtest results and score calibration

## Day-trading stops and take-profits (December 2026)

**Question:** stops and targets were too large for day trading. How large were they, and what does the day-trading setting
(widest stop 1.5x H1 ATR, TP2 at most 3R; see docs/STRATEGIES.md) change?

Every built-in, every confirmed setup that passed the gates, any score, one open trade per market and strategy, costs
included, auto-trading's default exits (TP2, break-even at 1R, exit on an M15 change of character).

| Data | Setting | Trades | Typical stop (H1 ATR) | Widest 10% of stops | Typical target (daily ranges) | Furthest 10% of targets | Win rate | Net per trade | Before costs |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 7 weeks | Off | 5,255 | 1.33 | 2.37+ | 0.72 | 1.49+ | 31% | -0.11R | +0.02R |
| 7 weeks | On | 5,480 | 1.18 | 1.50 | 0.54 | 0.97+ | 31% | -0.10R | +0.04R |
| Crypto and gold | Off | 4,553 | 1.12 | 2.37+ | 0.67 | 1.51+ | 25% | -0.10R | +0.02R |
| Crypto and gold | On | 5,223 | 0.94 | 1.50 | 0.45 | 0.88+ | 25% | -0.14R | 0.00R |

One standard error is about 0.02R. A "daily range" is one D1 ATR: a target further than that is rarely reached the same day.

By strategy (7 weeks; crypto and gold in brackets):

| Strategy | Typical stop, off | on | Typical target, off | on | Net per trade, off | on |
|---|---:|---:|---:|---:|---:|---:|
| Trend pullback | 1.38 (1.24) | 0.90 (0.73) | 0.70 (0.67) | 0.47 (0.37) | -0.07R (-0.06R) | -0.07R (-0.13R) |
| Breakout and retest | 2.58 (2.27) | 1.50 (1.50) | 1.18 (1.30) | 0.69 (0.68) | -0.06R (+0.06R) | -0.10R (-0.08R) |
| Trend momentum | 2.34 (2.51) | 1.50 (1.50) | 1.14 (1.06) | 0.78 (0.66) | -0.03R (0.00R) | -0.02R (-0.11R) |
| MACD trend crossover | 2.25 (2.26) | 1.50 (1.50) | 1.21 (1.17) | 0.82 (0.79) | -0.06R (-0.25R) | -0.14R (-0.30R) |
| Liquidity sweep + shift | 1.52 (1.40) | 1.44 (1.33) | 0.79 (0.69) | 0.67 (0.57) | -0.27R (-0.23R) | -0.22R (-0.20R) |
| H4 trend + M15 CHOCH | 1.54 (1.32) | 1.50 (1.34) | 0.82 (0.72) | 0.69 (0.60) | -0.16R (-0.11R) | -0.14R (-0.13R) |
| Timeframe alignment | 1.04 (0.80) | 1.03 (0.80) | 0.76 (0.65) | 0.51 (0.40) | -0.14R (-0.17R) | -0.13R (-0.14R) |
| MTF pullback & breakdown | 0.99 (0.74) | 0.98 (0.74) | 0.71 (0.64) | 0.49 (0.42) | -0.10R (-0.09R) | -0.07R (-0.15R) |
| A.P.A | 1.47 (1.38) | 1.45 (1.38) | 0.69 (0.55) | 0.62 (0.51) | +0.03R (-0.14R) | +0.02R (-0.17R) |

- The two smaller A.P.A versions, quick TP, session sweep and MMXM already had small stops or too few trades to judge.
- News Shock Retest with the setting on: -0.16R both ways, and -0.13R off, -0.15R on. It keeps it off by default. These runs had
  no DXY / US10Y / VIX feed, so its reaction filter was idle.
- Widest stops of 1x and 2x H1 ATR gave the same overall result within 0.02R. 1.5x was chosen for its size, not its profit.
- **Data:** *7 weeks* is Yahoo, 6 November - 24 December 2026: 28 currency pairs, gold, silver, oil and three US indices, every
  hour. *Crypto and gold* is Binance, every other month from December 2024 to October 2026, every third hour: BTC, ETH, SOL, XRP,
  BNB, with PAXG and EURUSDT standing in for XAUUSD and EURUSD. Neither is Exness data.
- **Verdict:** stops and targets now fit a day, but the setting does not make a strategy profitable: no clear change on forex,
  slightly worse on crypto. Costs take a larger share of a smaller stop (about 0.01 to 0.02R more per trade).

## Does learning from results help? (December 2026)

**Answer:** not shown. The Learning page's replay (`engine/adaptive.py`) went through one year of trades week by week, as if
every suggestion had been approved, learning only from trades that had already closed.

- **Data:** Binance spot BTC, ETH, SOL, XRP and BNB, 1 December 2025 - 30 November 2026, after costs, with the strategies on by
  default (liquidity sweep, trend pullback, breakout and retest). One market type only: no currency pairs, metals or indices.
- The suggestion rules were set before this run and were not tuned on it.

| Trades | How fast it adapts | Skipped / halved | Without adapting | With adapting |
|---|---|---:|---:|---:|
| Published (615) | Fast (2 months) | 264 / 113 | -58.7R | -90.7R |
| Published (615) | Normal (6 months) | 105 / 221 | -58.7R | -108.7R |
| Published (615) | Slow (1 year) | 103 / 219 | -58.7R | -112.6R |
| Every candidate from 55 (1,165) | Fast | 399 / 296 | -114.6R | -111.4R |
| Every candidate from 55 (1,165) | Normal | 333 / 511 | -114.6R | -100.2R |
| Every candidate from 55 (1,165) | Slow | 993 / 47 | -114.6R | -51.3R |

None of the differences is larger than chance explains. A group that has been losing often recovers just after it is cut.
So treat a suggestion as something to check, not as an improvement by itself, and read the replay for your own trades first.

## Trend pullback to demand / supply: old rules and new (December 2026)

**Old:** H1 zones, confirmed by an M15 CHOCH. **New:** H4, H1, M30 and M15 zones (highest first), confirmed by a closed
bullish / bearish candle pattern on M15 or higher. Same candles, costs and default settings; every confirmed setup that
passed the gates, any score, one open trade per market.

| Data | Rules | Trades filled | Win rate | Net per trade | Before costs | Profit factor |
|---|---|---:|---:|---:|---:|---:|
| 2 years | Old | 350 | 31% | -0.14R (± 0.09) | -0.02R | 0.81 |
| 2 years | New | 1,639 | 33% | -0.10R (± 0.04) | +0.01R | 0.87 |
| 60 days | Old | 214 | 46% | +0.07R (± 0.09) | +0.19R | 1.13 |
| 60 days | New | 1,693 | 42% | -0.06R (± 0.03) | +0.07R | 0.89 |

± is one standard error. With auto-trading's default exits the new rules made -0.11R and -0.07R.

- **Data:** *2 years* is every other month from December 2024 to November 2026 on Binance: BTC, ETH, SOL, XRP, BNB, and PAXG
  and EURUSDT standing in for XAUUSD and EURUSD. *60 days* is Yahoo, 10 October - 24 December 2026: 28 currency pairs, gold,
  oil and three US indices. Neither is Exness data.
- **The trend filter helps:** without it (both directions) the new rules made -0.14R and -0.16R.
- **Zone timeframe:** H4 zones alone made -0.14R and +0.01R, M15 zones alone -0.02R and +0.04R. A higher timeframe did not
  do reliably better, and neither did a score of 80 or more (-0.12R and -0.05R).
- **By market:** gold was positive in both sets (+0.15R on 238 trades, +0.11R on 53) but within the noise. Coins and currency
  pairs lost.
- **Verdict:** not profitable. The new rules trade about 5 to 8 times as often, so they pay more in costs. Leave it off for
  auto-trading.

## Run: crypto, 1 Jun - 1 Dec 2026

- **Data:** live Binance spot history (W1, D1, H1, M15), downloaded through the platform's history
  store. Not simulated.
- **Universe:** BTCUSD, ETHUSD, SOLUSD, XRPUSD, BNBUSD.
- **Engine:** the live analysis, setup and scoring code, evaluated every hour on candles closed by
  that hour (no look-ahead). Only *confirmed* (actionable) setups are traded, at most one open idea per
  instrument. Lifecycle rules are the live monitor's: thirds at TP1/TP2/TP3, break-even after TP1,
  stop-first on ambiguous candles, expiry, 5-day time exit.
- **Costs:** 12 bps round trip (spread + taker fees + slippage), deducted in R. Average cost was
  0.13R per trade, which is material.
- **Limitations:** no historical calendar (event risk scored as unknown), no historical
  currency-strength differential, no historical news. Crypto universe is today's listed coins.

### Headline

| Set | Trades filled | Win rate | Expectancy | Profit factor | Total | Max drawdown |
|---|---:|---:|---:|---:|---:|---:|
| Every candidate scoring ≥ 55 | 318 | 28.9% | −0.16R | 0.80 | −50.5R | 60.2R |
| Published threshold (≥ 75) | 162 | 35.2% | +0.05R | 1.07 | +8.8R | 21.1R |
| Walk-forward out-of-sample | 59 | 37.3% | +0.27R | 1.37 | +15.7R | 18.7R |

### Does a higher score mean better results? Yes, monotonically

| Score band | Trades | Win rate | Expectancy | Profit factor |
|---|---:|---:|---:|---:|
| 55-64 | 44 | 15.9% | −0.66R | 0.29 |
| 65-74 | 112 | 25.0% | −0.27R | 0.68 |
| 75-79 | 85 | 30.6% | −0.24R | 0.69 |
| 80-89 | 76 | 39.5% | **+0.35R** | 1.51 |
| 90+ | 1 | n/a | n/a | n/a |

**Walk-forward:** in each of three anchored folds the threshold chosen on past data was **80**,
never 75. On crypto over this period, 75-79 setups lost money after costs; 80+ made money.

### Other breakdowns (all candidates)

| Dimension | Best | Worst |
|---|---|---|
| Session | New York +0.11R, London +0.03R, Asian/London overlap +0.61R (13 trades) | Off-session −0.40R (103 trades), Asian −0.25R |
| Market condition | High volatility +2.2R (6 trades, too few to trust) | Ranging −0.33R (160 trades) |
| Setup | Pullback to demand +0.43R (9 trades) | Pullback to supply −0.47R (25), sweep + MSS −0.15R (284) |
| Direction | SELL −0.08R | BUY −0.34R |

Per-component correlation with net R (filled trades): risk-to-reward 0.15, structure 0.12,
S/R-liquidity 0.11, momentum 0.05, **HTF alignment 0.01**. HTF alignment carries 20 points but showed
almost no relationship with outcomes on this sample.

## What this means

1. The scoring model ranks setups in the right order, but on crypto the edge only appears at 80+.
   Publishing at 75 would have been roughly break-even.
2. Crypto setups taken outside London/New York hours lost heavily. Session suitability should
   gate crypto signals, not just add a warning.
3. Ranging conditions are where most losses came from.
4. The HTF alignment weight deserves a second look once forex data is available; one asset class and
   six months is too little to reweight on.

Decision (Dec 12, 2026): crypto now needs a score of 80 to publish (`PUBLISH_MIN_SCORE_CRYPTO`).
Forex, metals and indices stay at 75 (`PUBLISH_MIN_SCORE`) until they can be backtested with a forex
data provider. The session gate and ranging filter are not applied. Sample sizes are small: 76 trades in the 80-89 band
is enough to see a direction, not to rely on a number.

## Next calibration runs

- Forex majors and crosses, metals and indices once an OANDA or Twelve Data key is available.
- Longer windows (2+ years) for more trades per band.
- Re-run after any scoring change, comparing out-of-sample results only.

Reproduce with `POST /api/backtests` (see docs/TESTING.md) or the dashboard's Backtests page.

## Run: Timeframe alignment (intraday H4/H1/M15), crypto, 1 Jun - 1 Dec 2026

Same data, costs, lifecycle and limitations as the run above (Binance spot BTC, ETH, SOL, XRP, BNB;
12 bps round trip; hourly evaluation on closed candles), with only this strategy switched on.
No historical calendar, so the news stand-aside never fired here.

| Set | Trades filled | Win rate | Expectancy | Profit factor | Total | Max drawdown |
|---|---:|---:|---:|---:|---:|---:|
| Every candidate scoring ≥ 55 | 569 | 28.1% | −0.01R | 0.99 | −3.0R | 115.2R |
| Published threshold (≥ 75) | 185 | 29.2% | +0.19R | 1.23 | +35.3R | 54.8R |
| Walk-forward out-of-sample | 156 | 26.9% | −0.18R | 0.80 | −27.2R | 50.9R |

- Higher scores did better: 55-64 −0.33R, 65-74 0.00R, 75-79 +0.08R, 80-89 +0.20R, 90+ +1.44R (8 trades).
- Sells (+0.29R, 131 trades) carried the result; buys lost slightly (−0.05R, 54 trades).
  The period was mostly a crypto downtrend, so this says more about the market than the strategy.
- By session: London lost heavily (−0.95R, 20 trades); London/New York overlap +0.55R.
- **Verdict:** positive at the publish threshold in-sample but negative out-of-sample, with deep
  drawdowns. Not proven on crypto. Leave it off for live alerts until it has been tested on forex
  and metals history, ideally with the score threshold at 80.

## Run: MMXM continuation, crypto, 1 Dec 2024 - 1 Dec 2026

Two years this time, because the setup is rare. Same instruments and source (Binance spot BTC, ETH, SOL, XRP,
BNB; 12 bps round trip; hourly evaluation on closed candles), with only this strategy switched on. Each coin
was compared with its default related markets. No historical calendar, so news was never taken into account.
The settings were fixed before this run and were not tuned on its result.

Default settings (H1 setup, M15 entry):

| Set | Trades filled | Win rate | Expectancy | Profit factor | Total | Max drawdown |
|---|---:|---:|---:|---:|---:|---:|
| Every candidate scoring ≥ 55 | 64 | 29.7% | +0.08R | 1.10 | +5.3R | 15.6R |
| Published threshold (≥ 80) | 13 | 15.4% | −0.28R | 0.72 | −3.7R | 7.0R |
| Walk-forward out-of-sample | 25 | 20.0% | −0.24R | 0.75 | −5.9R | 12.0R |

Other versions, every candidate scoring ≥ 55:

| Version | Trades filled | Win rate | Expectancy | Profit factor | Total | Max drawdown |
|---|---:|---:|---:|---:|---:|---:|
| Related-market checks off | 190 | 26.3% | −0.14R | 0.84 | −25.7R | 47.8R |
| H4 setup, H1 entry | 14 | 35.7% | +0.56R | 1.81 | +7.9R | 6.9R |

- The related-market checks removed two thirds of the trades and the result was better with them, which
  agrees with the video. The samples are too small to call that proven.
- Higher scores did not do better: 55-64 +0.59R (16 trades), 65-74 −0.16R (26), 75-79 +0.42R (9),
  80-89 −0.64R (11), 90+ +1.68R (2). The score does not yet separate good from bad setups here.
- Unstable: −0.41R per trade in the first year and +0.49R in the second. Sells +0.65R (27 trades), buys
  −0.33R (37). SOL lost 14.8R while XRP and BNB made 17.7R. BTC had no trades.
- The H4 version never reached the publish threshold, so it would have sent no alerts at 80.
- **Verdict:** not proven. About break-even overall and negative out-of-sample and at the publish threshold.
  Leave it off for live alerts and auto-trading. Forex, metals and indices, which the video uses, still need
  a run with an OANDA or Twelve Data key.

## Run: MACD trend crossover, 29 Dec 2026

The app's own backtest code, hourly evaluation on closed candles, default costs and trade rules, only this strategy
switched on. The settings were fixed before the run and were not tuned on its result. Every confirmed setup is
counted, whatever its score. No historical calendar or news.

- **2 years** (1 Dec 2024 - 1 Dec 2026): Binance spot BTC, ETH, SOL, XRP, BNB, plus PAXG standing in for XAUUSD and
  EURUSDT standing in for EURUSD.
- **7 weeks** (5 Nov - 24 Dec 2026): Yahoo Finance 15-minute prices for 28 currency pairs, gold, oil and three US
  index futures.

"Filter off" removes the ADX and volatility rules and keeps everything else.

| Set | Trades filled | Win rate | Expectancy | Profit factor | Total | Max drawdown |
|---|---:|---:|---:|---:|---:|---:|
| 2 years, trending only (default) | 270 | 35.9% | −0.09R | 0.87 | −23.7R | 37.2R |
| 2 years, filter off | 625 | 37.0% | −0.04R | 0.94 | −23.2R | 58.8R |
| 7 weeks, trending only (default) | 89 | 53.9% | +0.02R | 1.06 | +1.8R | 12.6R |
| 7 weeks, filter off | 232 | 48.3% | −0.02R | 0.94 | −4.8R | 13.3R |

- At the publish thresholds (crypto 80, others 75), trending only: 101 trades at −0.09R over 2 years, 55 at +0.05R
  over 7 weeks.
- The filter cut the trades by more than half but did not make each trade reliably better: slightly worse over
  2 years, slightly better over 7 weeks. The standard error is about 0.09R for each trending-only average, so none
  of these differences is clear of luck.
- Walk-forward out-of-sample was negative in both sets: −0.05R (78 trades) and −0.07R (47 trades).
- By market over 2 years: BNB +0.23R (28 trades) and gold +0.04R (42) were positive; BTC, ETH, SOL, XRP and
  EURUSD lost.
- Higher scores did not do better: 80-89 made −0.11R over 2 years, 65-74 made +0.06R.
- **Verdict:** no edge shown. Leave it off for auto-trading.
