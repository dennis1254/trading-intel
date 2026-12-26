# Backtest results and score calibration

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

## BOS + CHOCH pullback: crypto, 1 Oct - 18 Dec 2026

BTCUSD, ETHUSD, SOLUSD, XRPUSD and BNBUSD on live Binance spot history, 12 bps round-trip costs, hourly
evaluation on closed candles, with only this strategy switched on. Filled trades, net of costs.

| Settings | Score | Trades | Win rate | Expectancy | Profit factor | Total |
|---|---|---:|---:|---:|---:|---:|
| Default (H1 trend, H1 BOS, M5 or M15 CHOCH) | all | 175 | 35.4% | −0.01R | 0.98 | −2.2R |
| Default | ≥ 75 | 84 | 39.3% | +0.13R | 1.20 | +11.1R |
| Default | ≥ 80 | 38 | 34.2% | −0.07R | 0.90 | −2.6R |
| H1 + H4 trend | all | 121 | 29.8% | −0.12R | 0.84 | −14.7R |
| M15 CHOCH only | all | 79 | 30.4% | −0.07R | 0.90 | −5.7R |

About break-even: no proven edge in this sample, and it is too small to choose between the settings. The
live threshold for crypto is 80. No forex or metals history was available for this run.

## BOS + CHOCH pullback and its reverse: crypto, 1 Jul - 18 Dec 2026

Same pairs, costs and method as above, default settings, each strategy on its own. Net of costs.

| Strategy | Score | Trades | Win rate | Expectancy | Profit factor | Total |
|---|---|---:|---:|---:|---:|---:|
| Original | all | 395 | 30.9% | −0.13R | 0.83 | −50.9R |
| Reverse | all | 465 | 68.6% | −0.06R | 0.80 | −29.8R |
| Original | ≥ 80 | 66 | 24.2% | −0.40R | 0.52 | −26.4R |
| Reverse | ≥ 80 | 88 | 73.9% | +0.01R | 1.04 | +0.9R |
| Reverse, Jul-Sep | all | 263 | 71.5% | −0.03R | 0.91 | −7.2R |
| Reverse, Oct-Dec | all | 202 | 64.9% | −0.11R | 0.68 | −22.6R |

Before costs both are close to zero (original +0.00R, reverse −0.01R per trade): the setup does not predict
direction on this sample, and costs make both sides lose. R is not the same amount of price on each side,
because the reverse's stop is about 2.4 times wider.

## BOS + CHOCH: key-level stop and R:R, crypto, 1 Jul - 18 Dec 2026

Same pairs, costs and method. "Wide" is the earlier stop. Median stop size is a share of price.

| Strategy | Stop | R:R | Median stop | Trades | Win rate | Expectancy | Before costs | ≥ 80: trades | ≥ 80: expectancy |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| Original | wide | auto | 1.00% | 395 | 30.9% | −0.13R | +0.00R | 66 | −0.40R |
| Original | key level | auto | 0.67% | 565 | 29.4% | −0.15R | +0.03R | 120 | −0.31R |
| Original | key level | 1:1 | 0.72% | 958 | 51.8% | −0.13R | +0.04R | 0 | n/a |
| Original | key level | 1:2 | 0.70% | 771 | 34.4% | −0.14R | +0.03R | 58 | −0.29R |
| Original | key level | 1:3 | 0.70% | 673 | 27.0% | −0.09R | +0.08R | 138 | −0.15R |
| Reverse | wide | auto | 2.47% | 465 | 68.6% | −0.06R | −0.01R | 88 | +0.01R |
| Reverse | key level | auto | 0.78% | 761 | 42.3% | −0.16R | −0.01R | 145 | −0.05R |
| Reverse | key level | 1:1 | 0.77% | 837 | 50.3% | −0.15R | +0.00R | 155 | +0.07R |
| Reverse | key level | 1:2 | 0.78% | 662 | 36.6% | −0.08R | +0.08R | 128 | +0.07R |
| Reverse | key level | 1:3 | 0.78% | 604 | 28.0% | −0.09R | +0.06R | 121 | +0.04R |

A tighter stop makes the fixed costs a bigger share of the risk (the reverse goes from 0.05R to 0.16R per
trade). The small positives at a score of 80+ come from 121-155 trades and several settings were compared on
the same data, so they are not evidence of an edge.
