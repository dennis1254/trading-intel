# Backtest results and score calibration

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

## Claude's strategy search (December 2026)

**Question:** is there a strategy with settings that makes money on major and minor currency pairs, XAUUSD, USOIL and
indices? **Answer:** a small edge on indices and gold, nothing on currency pairs or oil. Past results do not guarantee
future profit.

- **Data:** Yahoo Finance daily candles from 2000-2003 to December 2026 (28 currency pairs, gold and oil futures, six
  indices) and hourly candles for 2025-2026. These are not Exness prices.
- **Method:** about 300 rule and setting combinations were compared on data up to 2015 and again on 2016-2020. Those that
  held up were frozen and then checked on 2021-2026.
- **Costs per trade:** majors 2.3 pips, minors 3.8 pips, gold and indices 2 bps, oil 10 bps, plus overnight financing of
  2% a year (currencies) or 5% (the rest).

| Strategy | 2000-2020 (chosen on) | 2021-2026 (unseen) |
|---|---|---|
| Index dip | 915 trades, 71% won, +0.10R, profit factor 1.48 | 366 trades, 67% won, +0.07R, profit factor 1.28 |
| Gold breakout | 84 trades, 42% won, +0.38R, profit factor 1.60 | 24 trades, 54% won, +0.60R, profit factor 2.67 |

Both are uncertain: on 2021-2026 the 90% range of the average is 0.00 to 0.14R for the dip and 0.09 to 1.17R for gold, and
gold's 24 trades fell in a strong rise. By index the dip made +0.18R (SPX500), +0.12R (NAS100), +0.08R (GER40), +0.03R
(JPN225) and +0.01R (US30, UK100).

**Both together, 2021-2026, at most 3 open trades**

| Risk per trade | Growth a year | Worst fall |
|---|---|---|
| 1% | about 5% | 11% |
| 2% | about 9.5% | 20% |
| 5% | | 46% |
| 15% | | about 90% |

2022 and 2023 were flat; most of the gain came from 2024 on.

**What failed**

- *Currency pairs:* breakouts, trend following, pullbacks, dips, mean reversion, currency-strength momentum and reversal,
  and hourly London/New York open and trend-dip rules. None was positive after costs in both choosing periods.
- *Oil:* the best breakout made +0.06R, +0.28R, then +0.01R on 2021-2026.

**In this app's own backtest** (auto-trading engine, Yahoo hourly candles, 20 January 2025 - 24 December 2026): on the
same signals it matches the research within 0.04R per trade. 87 trades on $10,000 at 1% made +24% with a 3.9% worst fall.
That was a good stretch, not a typical one. GER40 and UK100 had no trades there because Yahoo has no hourly candles for
them at 00:00-06:00 UTC, when the strategy enters.

**On stored Exness candles, 1 June - 1 December 2026:** GER40 5 trades, -1.6R in total; XAUUSD 1 trade, -1R. Too few to
judge either way, but not a confirmation. Exness history for the other indices was not available.

**Small accounts:** stops are 2 daily ATRs. At 0.01 lots and December 2026 prices that is about $180 on gold and up to $15
on an index (using this app's contract sizes; check your broker's minimum lots). Trades above your risk are refused.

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
