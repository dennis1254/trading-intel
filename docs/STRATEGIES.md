# Strategies

The **Strategies** page in the dashboard shows the rules of every built-in strategy, the 100-point
score, and the gates that every setup must pass. It is also where you add your own strategies.

## Built-in strategies
Liquidity sweep + market structure shift, Trend pullback to demand/supply, Breakout and retest, and
H4 trend + M15 CHOCH, and H4 trend + M15 CHOCH (quick TP) (the last two are switched off until you turn
them on; new built-ins always start off). Their code is in `backend/app/engine/setups.py`. Their plain-language rules are in
`backend/app/engine/strategies.py` (`BUILTIN`); a test fails if a built-in has no description.
Each can be switched off on the Strategies page.

### Day-trading stop and take-profit
Every strategy has a **Day-trading stop-loss and take-profit** switch in its Settings, for trades that open and close the
same day. It is on by default, except on News Shock Retest (its exits are tuned per pair) and on strategies you build from
conditions, where you turn it on yourself. It has two numbers:

| Setting | Default | What it does |
|---|---|---|
| Widest stop-loss (`day_stop_atr`) | 1.5x H1 ATR | A stop further from the entry is moved in to this distance. 0 = no limit |
| Furthest take-profit (`day_target_r`) | 3R | The limit for TP2, or for a single take-profit. TP1 is at most 1R nearer (2R) and TP3 1R further (4R). 0 = no limit |

- A nearer stop or target is left alone. A take-profit is never brought under the strategy's minimum R:R.
- **Trend pullback:** the stop goes beyond the candle pattern that confirmed the trade, not beyond the whole zone.
- **Breakout and retest:** the stop goes beyond the retest's low (high for sells), not beyond the swing before the breakout.
- Swing presets that enter on H4 (Timeframe alignment, MMXM) use H4 ATR instead of H1 ATR.
- A stop that was moved in can sit inside the price structure instead of beyond it, so it is hit more often.
- On a copy with its own fixed target (your R:R, R multiples or pips) only the stop limit applies.
- With the switch off, a strategy uses its original stop and targets.

### Editing a built-in's settings
Click **Settings** on a built-in to change its numbers in place (no copy needed). Your edits are stored
in the `builtin_settings` table, apply from the next hourly scan, and are used by new backtests of that
built-in. **Reset to defaults** removes them. **Duplicate** still makes a separate copy, and the copy
starts from your edited settings. For News Shock Retest every row of the per-pair table (shock size,
pullback depth, TP1 override and the alternative preset) can be edited, and pairs can be added.

Every strategy (built-in or your own) also has **Auto-trading follows this strategy's exits**. Off (the
default), auto-trading uses the take-profit and break-even from its own settings. On, for that
strategy's signals only, auto-trading uses:
- the take-profit where the strategy closes the last of the position (TP3 for strategies that close in
  thirds, the single target for full-exit strategies such as the News Shock per-pair table),
- break-even at the strategy's own trigger (News Shock: halfway to the target by default), or when TP1 is
  reached if the strategy closes part of the position there,
- the strategy's time stop (News Shock: 24 candles after entry).
MT5 gets one take-profit, so partial closes at TP1 are not placed; the stop moves to break-even there instead.

## Your own strategies
Build one with the form on the Strategies page or paste JSON (the JSON tab). They are stored in the
`custom_strategies` table and read fresh by every hourly scan and by backtests.

A custom strategy decides only *where* an idea exists. Every idea still:
- needs a stop-loss placed from real structure or ATR,
- must pass the same gates (minimum R:R, no chasing, spread, news risk, fresh live data),
- is scored on the same 100 points and published only at 75+ (80 for crypto).

### Format
```json
{
  "name": "H1 EMA pullback with M15 CHOCH",
  "description": "optional",
  "symbols": [],                       // empty = every instrument
  "direction": "with_bias",            // with_bias | both | buy | sell
  "entry_timeframe": "M15",            // W1 D1 H4 H1 M30 M15 M5
  "conditions": [ ... ],               // all must be true on closed candles
  "entry": {"type": "market"},
  "stop": {"type": "swing"},
  "targets": {"type": "levels"},       // or {"type": "fixed_rr", "rr": 1.8}, or {"type": "r_multiples", "values": [2, 3, 4]}
  "expiry_hours": 4,
  "best_sessions_only": false          // true = trade each instrument only in its best sessions
}
```

Conditions (`"is": "with"` means in the trade's direction; any condition can add
`"side": "buy"` or `"side": "sell"` to apply to one side only):

| type | fields | true when |
|---|---|---|
| `trend` | `tf`, `is`: with/against/bullish/bearish/ranging | market-structure trend on `tf` matches |
| `ema_stack` | `tf`, `is`: with/against/bullish/bearish/mixed | 20/50/100/200 EMA order matches |
| `indicator` | `tf`, `name`: rsi/adx/atr_ratio/macd_hist/rel_volume, `op`: < <= > >=, `value` | indicator on the last closed candle passes |
| `price_vs_ema` | `tf`, `ema`: 20/50/100/200, `is`: with/against/above/below | close is on that side of the EMA |
| `event` | `tf`, `kind`: BOS/CHOCH/SWEEP, `within_bars`, `is` | such an event printed recently |
| `in_zone` | `tf`, `zone`: order_block/fvg/any, `is` | price is inside an unmitigated zone |
| `impulse` | `tf`, `min_atr`, `within_bars`, `is` | a candle of at least `min_atr` x ATR closed recently |
| `session` | `in`: Sydney/Asian/London/New York/London/New York/Off-session | current session is one of these |

Entry: `market`; `zone` (`zone`, `max_atr_distance`) for a limit at the nearest order block/FVG;
`impulse_retrace` (`min_atr`, `within_bars`, `fraction`) for a limit on a retrace of a big candle.
Stop: `swing` (beyond the last swing), `atr` (`multiple`), `zone` (with zone entry),
`impulse` (with impulse_retrace entry).

Backtests load W1, D1, H4, H1 and M15 candles only: conditions on M30 or M5 never pass in a backtest
(the page warns about this). The exception is M30 in a run that includes Trend pullback, which loads it.

## Entry confirmation

A setup that still needs its confirmation is published as a "needs confirmation" alert and is never
auto-traded. Once the confirmation candle closes, the next scan publishes the confirmed setup and
expires the alert ("Replaced by the confirmed setup").

- **Trend pullback to demand/supply:** price reaches an H4, H1, M30 or M15 zone (the highest timeframe
  ranks first), then a candle pattern closes there on M15 or higher: bullish for a buy at demand, bearish for
  a sell at supply. Rejection candle: at least half the candle is wick and it closes in the far third. Also
  counted: engulfing, and morning / evening star. The last candle must span at least half an ATR, every candle
  of the pattern must open after the zone was complete, and the pattern must have closed within the last 4 M15
  candles. Entry at market if price is at the pattern's close or better, otherwise a limit at that close.
- **Breakout and retest:** an M15 CHOCH in the breakout direction after the H1 BOS, within the last 8
  M15 candles, while price is back at the broken level. Entry at market.
- **A.P.A (all three):** the tap and then the CHOCH, as described below.
- **Any setup with high-impact news due within 2 hours** waits until after the release.

The other built-ins enter only on a closed confirmation candle by construction.

## Lowest timeframe: M15

No built-in strategy, and no auto-trading exit, uses candles below M15. Settings saved with M5 move to M15 when they
are loaded: A.P.A windows keep their length in hours, the Timeframe alignment `scalp` preset becomes `intraday`, and the
change-of-direction exit uses M15. M5 candles are still read to follow open signals (was the entry, stop or target
reached?), and your own rule-based strategies can still choose M5.

## Copies of built-in strategies

Click **Duplicate** on a built-in card to save an editable copy under *Your strategies*. The copy
starts switched off so it does not double the built-in's signals; turn it on (and the built-in off)
when you are happy with it. Unchanged, a copy finds exactly the same trades as the built-in.

A copy has `"base"` set to the built-in's key, and `"base_params"` holds its settings:

| Base | Setting | Default |
|---|---|---|
| `sweep_mss` | `choch_within_bars`: M15 CHOCH within this many candles | 16 |
| | `sweep_window_bars`: sweep within this many candles before the CHOCH | 24 |
| `zone_pullback` | `zone_tfs`: timeframes whose zones are used | H4, H1, M30, M15 |
| | `max_atr_distance`: price within this many ATRs of the zone (the zone's timeframe) | 1.0 |
| | `confirm_within_bars`: the candle pattern closed within this many M15 candles | 4 |
| | `zone`: `any`, `order_block` or `fvg` | any |
| `breakout_retest` | `bos_within_bars`: H1 BOS within this many candles | 10 |
| | `retest_max_atr`: price within this many H1 ATRs beyond the level | 0.6 |
| | `confirm_within_bars`: M15 CHOCH after the breakout within this many candles | 8 |
| `h4_trend_choch` | `choch_within_bars`: M15 CHOCH on one of the last N closed candles | 4 |
| | `clearance_atr`: no tested level within this many H4 ATRs ahead of price | 1.0 |
| | `min_touches`: turns at a level for it to count as tested | 2 |
| | `level_tfs`: timeframes whose levels are checked | H4, D1, W1, MN1 |
| `h4_choch_quick_tp` | the four settings above, plus `tp_pips`: fixed take-profit distance | 30 |
| | `min_rr`: this strategy's minimum R:R; levels nearer than this are skipped | 1.5 |

### H4 trend + M15 CHOCH

- **Direction:** the H4 market-structure trend (bullish: buys only; bearish: sells only; ranging: none).
  It does not need the overall multi-timeframe bias to agree.
- **Entry:** the close of an M15 candle that prints a CHOCH in the H4 direction, on one of the last 4
  closed M15 candles. Because the scan runs hourly this covers every M15 candle of the past hour. At
  market if price is at or better than that close, otherwise a limit back at it. Expires after 2 hours.
- **Level filter:** skipped if a *tested* support or resistance on H4, D1, W1 or monthly (built from
  weekly candles) lies within 1x H4 ATR ahead of price, where a rejection is likely. Tested means
  price has turned there at least twice (a cluster of 2+ swing points); untested levels are ignored.
- **Stop:** beyond the M15 swing the CHOCH turned from, plus a buffer. Targets as for every setup.

### Take-profit: your own R:R

If none of the other target options suit you, use `"targets": {"type": "fixed_rr", "rr": 1.8}`
(in the editor: "My own R:R"). It places one take-profit at `rr` times the risk from the entry, and
that number is also the strategy's minimum R:R, in place of the account's 1:2, for this strategy
only. The lowest allowed is 1:1. `r_multiples` works the same way for its three targets: TP1 is the
minimum. A take-profit pip offset trims the target slightly, and the minimum is trimmed with it, so
the offset never makes the strategy reject its own trades.

### Take-profit: fixed pips or next major level, whichever comes first

Any strategy of your own (copies included) can use
`"targets": {"type": "pips_or_level", "pips": 30, "min_rr": 1.5}`,
and the built-in **H4 trend + M15 CHOCH (quick TP)** uses it with 30 pips (change `tp_pips` in the strategy's Settings).

- One take-profit for the whole position, at whichever price is reached first: `pips` pips from the
  entry, or the first major opposing level on H1 or above that is at least `min_rr` R away (nearer
  levels are skipped, since they would fail the R:R gate) (swing clusters on H1/H4/D1, H1/H4 order
  blocks and FVGs, previous day/week high/low, H1 equal highs/lows). Round numbers and session
  ranges do not count. A level target sits slightly in front of the level (5% of the risk).
- Pips use the instrument's pip size: 30 pips is 0.0030 on EURUSD but only $30 on BTCUSD, so set a
  separate copy per asset class.
- **Minimum R:R:** `min_rr` (default 1:1.5) replaces your account minimum (1:2) for this strategy only.
  A pip target under it is not published. The score's R:R part gives 6 of 15 points from 1.5R
  (9 from 2R), so a 1.5R setup needs strength elsewhere to reach the publish threshold.

The built-in places entry and stop, so a copy has no `entry` or `stop`. You can still add
`conditions` (all must pass), change `targets`, `direction`, `symbols`, `best_sessions_only`
and `expiry_hours`.

## Pip offsets (spread allowance)

Every strategy of your own, copies included, can carry `"offsets"` in pips:

```json
"offsets": {"entry_pips": 1.5, "stop_pips": 2, "tp_pips": 1}
```

| Offset | Positive value means |
|---|---|
| `entry_pips` | BUY entry higher, SELL entry lower: the order fills even with the spread (market entries too) |
| `stop_pips` | stop further from entry (wider), so the spread alone does not stop you out |
| `tp_pips` | each take-profit closer to entry, so it fills before the level |

Negative values move the other way. One pip is the instrument's pip size (0.0001 on most pairs,
0.01 on JPY pairs, 0.1 on gold, 1 on indices and BTC). Offsets are applied in the live scanner and
in backtests, before R:R, lot size and fixed-R targets are worked out, so a wider stop lowers the R:R
and can make a setup fail the minimum R:R gate.

## Best sessions per instrument
With `"best_sessions_only": true` a strategy trades each instrument only while one of that
instrument's best sessions is open (live scans and backtests). Defaults
(`engine/sessions.py`, `default_best_sessions`):

- Currencies and metals: the sessions where their two currencies are most liquid (Sydney: AUD,
  NZD; Tokyo: JPY and Asian currencies; London: EUR, GBP, CHF, Nordics, CEE, ZAR, TRY, gold,
  silver; New York: USD, CAD, MXN, gold, silver). London plus New York becomes London plus the
  London/New York overlap. Examples: EURUSD and XAUUSD London + overlap, AUDJPY Sydney + Tokyo,
  USDJPY Tokyo + New York, USDCAD New York.
- Indices: their home session (NAS100/US30/SPX500 New York, GER40/UK100 London, JPN225 Tokyo).
- Commodities: oil, platinum, palladium and copper London + overlap, natural gas New York, aluminium,
  nickel, lead and zinc London. Base metals are treated as closed outside 01:00-19:00 London.
- Crypto: London and New York.

Change any instrument under **Best sessions per instrument** on the Strategies page; edits are
stored in `best_session_overrides` and "Reset to default" removes them. Session hours are DST-aware
and shown in WAT.

## Cancelling and deleting backtests

A running or queued backtest has a **Cancel** button in the Runs list and on its own page
(`POST /api/backtests/{id}/cancel`). It stops within about a second and keeps the trades found so
far, without a full report. Finished, failed and cancelled runs have a **Delete** button, and the
Runs list can delete several at once (`DELETE /api/backtests/{id}`). Deleting removes the run, its
trades and its charts for good; downloaded price history is kept.

## Trade charts in backtests

Click any trade on a backtest page, while it runs or after it finishes, to see an M15 chart of it:
up to 80 candles before the signal and the candles until the exit (at most about 80 hours), with
entry, stop-loss and take-profits, the fill and exit, the key levels nearest the trade (purple =
major) and the latest M15 BOS/CHOCH (plus the last two on H1), each drawn from the swing it broke.
Levels and BOS/CHOCH are the ones the engine saw at the signal time, from candles that had already
closed, so the chart shows what the strategy knew, not hindsight. Backtests run before this feature
have no charts: run them again.

## Trade rules (Settings page)

These rules apply to every strategy, in live scans, the signal monitor, auto-trading and backtests.
They start switched on; change them under **Settings → Trade rules**.

- **Take-profit before higher-timeframe blocks.** If an unmitigated opposing order block on H4,
  daily or weekly sits between the entry and TP1, TP1 is moved just in front of it (by default 5% of
  the risk), because price often reverses there. The normal minimum R:R (1:2, or the strategy's own)
  is then ignored for that trade; only the "lowest R:R still accepted" (default 1:0.5, 0 = any)
  must be met. A single-target strategy moves its one take-profit. TP2/TP3 stay where they were,
  but auto-trading uses TP1 for such a trade, whatever its take-profit setting.
- **Close before the end of the trading day.** The FX day ends at 17:00 New York time (23:00 WAT in
  winter, 22:00 WAT during US daylight saving). For the chosen categories (default: majors, minors/crosses,
  exotics) open trades are closed 15 minutes before it, unfilled orders are cancelled, and no new
  trade is opened in the last 60 minutes. In backtests the trade closes at the open of the first
  M15 candle at that time.
- **Overbought and oversold.** H1 RSI(14) at 70 or more is overbought and at 30 or less oversold. Buying
  overbought or selling oversold takes 5 points off the score. Both levels and the points (0 to 20) are
  adjustable. Signals keep the state they were published with, so a change counts from the next scan.

Each backtest records the rules it ran with (shown in its config). To compare levels, run a backtest, change
them, then run the same backtest again; each result page shows the levels it used.

### Trend momentum pullback

Built-in, off by default. Based on time-series momentum (trend following), the most widely
documented trading edge across asset classes (Moskowitz, Ooi & Pedersen 2012; Hurst, Ooi &
Pedersen 2017). That evidence is for diversified portfolios held for weeks to months; this H1 entry
is an adaptation and has to earn its place in your own backtests.

- **Direction:** the daily close is beyond its close 63 trading days ago and the 200-day EMA, and the
  H4 EMA20/EMA50 trend agrees.
- **Entry:** after an H1 pullback to the 20 EMA with RSI(14) at 45 or below (55 or above for sells)
  in the last 8 candles, on the first H1 close back beyond the 20 EMA and the previous candle's high
  (low). At market, or a limit back at that close. Expires after 3 hours.
- **Stop:** beyond the pullback's extreme plus a buffer, at least 1x H1 ATR away.
- **Targets:** next real levels with the normal minimum R:R.

Every number above can be changed in the strategy's Settings.

### MACD trend crossover

Built-in, off by default. An H1 MACD crossover taken only while the market is trending. It picks its own
direction, so it does not need the overall bias. Described for a buy; a sell is the exact mirror.

- **Trending market:** H1 ADX(14) is 25 or more and H1 ATR is no more than 1.8x its usual level. This is the same
  "trending" the Learning page and backtest reports use (`market_condition`). Ranging and highly volatile
  markets are not traded.
- **Direction:** H4 EMA20 above EMA50 and the H4 close above EMA50.
- **Entry:** the latest closed H1 candle is the one where the MACD line (12, 26, 9) crosses above its signal line,
  with the MACD line above zero. At market, or a limit back at that close. Expires after 2 hours.
- **Stop:** beyond the lowest low since MACD went below its signal line, plus a buffer, at least 1x H1 ATR away.
  Skipped when that is more than 3x H1 ATR.
- **Targets:** next real levels with the normal minimum R:R.

Every number above can be changed in the strategy's Settings. Its backtest (docs/BACKTEST_RESULTS.md) did not show an
edge, and the trending filter did not improve it.

### Session sweep + W/M reversal

Built-in, off by default. Your rules, with these readings of the parts that need a definition:

- **Trend:** only reversals in the direction of the H4 trend (H4 market structure bullish for buys,
  bearish for sells). Choose H1, D1 or off in the strategy's Settings.
- **Previous session:** the most recent trading session that has finished (Sydney, Asian, London or
  New York, times from the Sessions page, DST-aware). Weekends are skipped, so on Monday morning it
  is Friday's New York session. Its low (high) is taken from the M15 candles inside that window.
- **Sweep:** an M15 candle trades below that low (above that high) after the session ended, within
  the last 8 M15 candles (2 hours).
- **Support (resistance) range:** the swept level itself, widened by 0.3x M15 ATR. The latest M15
  close has to be back above the level or inside that range (mirror for sells).
- **W (M) formation:** on M15. Two swing lows (highs), the second no more
  than 0.5x ATR beyond the first, one of them through the swept level, and a close through the
  neckline (the highest high between the two lows) on one of the last 6 candles.
- **Entry:** on the close of the breakout candle (default), or on a retracement to the neckline (a
  limit order). Choose with the "entry" setting in the strategy's Settings. Expires after 2 hours.
- **Stop:** beyond the lowest point of the sweep and the W (highest of the M) plus the usual buffer.
- **Take-profit:** one target at 80% of the way from entry to the next H1-or-higher level (H1, H4,
  D1 or W1 levels, previous day or week high/low). No trade if there is no such level ahead.
- **Minimum R:R:** 1:1.5, because 80% of the way to the next level is often short of 1:2.

Every number above can be changed in the strategy's Settings (range width, TP fraction,
minimum R:R, and so on). One extra switch, off by default: "If the next H1+ level is too close, aim
for the one after". With it on, levels too close for the minimum R:R are skipped instead of the trade.

Backtest, BTC and ETH, 1 Jun to 1 Dec 2026 (real Binance candles, costs included, all candidates):

| Settings | Trades | Win rate | Total |
|---|---|---|---|
| As written (H4 trend, min R:R 1:1.5) | 1 (ETH) | 1 of 1 | +1.4R |
| H4 trend, skip levels that are too close | 75 | 31% | -22.6R |
| H4 trend, skip too-close levels, min R:R 1:1 | 53 | 40% | -14.3R |
| No trend filter, skip too-close levels | 121 | 31% | -33.4R |

As written it almost never trades on crypto: the W/M shows up often (179 times on ETH), but the next
H1 level is usually so close that 80% of the way there is well under 1:1.5. Forex has not been
tested here because no FX history is reachable from the test machine.

### News Shock Retest v5.2

Built-in, off by default. A port of the TradingView indicator "News Shock Retest v5.2", running on
closed H1 candles. All of its inputs are settings in the strategy's Settings.

- **Settings mode** (new in v5):
  - **Per-pair table** (default): each pair loads its own shock size and pullback depth from the
    table in the script (29 pairs and indices). Pairs not in the table use the manual numbers. The
    app's GER40 and JPN225 map to the table's DE30 and JP225.
  - **Alternative preset:** CHFJPY has a second preset (1.75x / 0.5) used when "use alternative
    preset" is ticked. Other pairs ignore the tick.
  - **Manual:** the numbers on the copy.
  - **Asset class preset:** the v4.1 presets for FX, gold, oil, crypto and indices. Copies saved
    before v5 with "auto preset" on keep using it; the others become manual, so they behave as before.
  - **v5.2 table changes:** EURNZD pullback 0.55; AUDJPY 1.0x / 0.4; NZDCHF pullback 0.6; NZDCAD
    1.5x / 0.4; AUDCAD 1.0x / 0.2 with no TP1 override (full exit at 2.5R); GBPNZD 1.0x / 0.4.
- **Best days** (new in v5.2, per-pair table, on by default): each pair only enters on the weekdays
  listed for it in the table, judged on the entry candle's open time in UTC (or the timezone you
  pick: Lagos, London or New York). Pairs with every day listed (EURUSD, EURCHF, AUDUSD, AUDNZD,
  NZDUSD, NZDCHF, JP225) have no day filter. The days are editable per row in Settings.
- **Optional filters** (new in v5.2, all off by default), checked on the entry candle:
  - minimum shock size, as a multiple of the pair's shock threshold;
  - minimum fundamental score in the trade direction. The app's score is the market reaction
    (DXY / US10Y / VIX x weight), since TradingView's economic data is not available;
  - only with the 200-EMA trend on H1 (the app loads 400 to 600 H1 candles, so the EMA is close to
    TradingView's but not identical);
  - skip entries between two UTC hours (22:00 to 06:00 unless changed, wrapping past midnight);
  - skip chosen weekdays (in the weekday timezone).
- **Edge Finder** (v5.2) is a chart table that splits your TradingView results by one feature. It is
  not ported; the app's backtest results cover the same ground.
- **Shock candle:** range at least the shock size x ATR(14) of the previous candle, body at least 50%
  of the range, and not a gap candle (open more than 1x ATR away from the previous close). A green
  shock arms a buy and a red one arms a sell. Longs and shorts can each be switched off.
- **Armed for 8 candles.** The setup is cancelled by a close beyond the far end of the shock candle.
- **Entry:** a candle that wicks into the pullback level and closes back on the trade's side. The
  entry is at market on that close. The trade is skipped if the stop would be closer than 0.5x ATR or
  farther than 3x ATR.
- **Stop:** beyond the shock candle plus 0.1x ATR.
- **Exits:**
  - Per-pair table: the whole position closes at the table TP (2.5R). Pairs with a TP1 override
    (GBPUSD and JP225 at 1R, GBPAUD at 2.25R) close 50% there, move the stop to break-even,
    and close the rest at 2.5R.
  - Manual and asset class modes: TP1 closes 50% and moves the stop to break-even, TP2 closes the rest.
  - Break-even trigger (new in v5, on by default): the stop moves to entry once price has gone half
    of the way to TP2 (1.25R at 2.5R), even before TP1. It is checked after the stop on each candle,
    so it applies from the next candle, as in the script. When TP1 comes first it already does this.
  - A time stop closes the trade after 24 candles. For currencies, the day-end rule closes it
    earlier if that comes first.
  - The account's minimum R:R does not apply.
- **Backtest from** (new in v5): shocks before this date are ignored (default 1 Jan 2015, as in the script), to test on data the table was
  not tuned on.
- **Fundamental filter:** TradingView's economic data (`request.economic`) is not available in the app.
  The **market reaction** is: DXY, US10Y and VIX are read from your MT5 broker through the bridge
  (`/candles/DXY` etc.; the bridge adds the broker's suffix, and `MT5_SYMBOL_MAP` can point a feed at
  another name, e.g. `{"VIX": "VIX.f"}`). A feed the broker does not offer (Exness has DXY but no VIX or
  bonds) is read from Yahoo Finance's public hourly chart data instead: `^VIX`, `^TNX` (the 10-year yield
  x10, which gives the same z-scores) and `DX-Y.NYB`. No key is needed; `REACTION_FALLBACK=off` in
  `backend/.env` turns it off. Yahoo keeps about two years of hourly bars, so older backtest periods have
  the feed only where it reaches. A feed neither source has counts as 0, as the script does with an
  invalid symbol. These prices are used only for this filter, never for trading. As in v5: each H1 candle's change is turned into a z-score (standard deviation
  over 50 candles), summed over 6 candles / sqrt(6), mixed per asset class (USD-quoted pairs -zDXY,
  USD-based +zDXY, crosses 0; gold -0.6 zDXY -0.6 zUS10Y +0.3 zVIX; oil -0.5 zVIX -0.5 zDXY; crypto
  -0.6 zVIX -0.4 zDXY; indices -0.7 zVIX -0.3 zUS10Y), read at the shock candle and multiplied by the
  pair's **reaction weight** (per-pair table, 2.0 unless set; manual weight otherwise). A score of +0.5 or
  more agrees with buys, -0.5 or less with sells.
  - The default skips a trade when the reaction, the official-news verdict or (currencies) the
    currency-strength gap disagrees.
  - "Must agree" needs the agreeing readings to outweigh the disagreeing ones.
  - "Market reaction must agree (v5 rule)" uses the reaction score alone, as the script does without
    economic data.
  - "Off" disables the filter.
  - Backtests load DXY / US10Y / VIX history from MT5, or Yahoo (stored like other candles); news and
    strength are not available there.
- **Costs:** the app's own cost model is used (spread, slippage and commission per instrument),
  not the indicator's flat 0.05x ATR.
- **Auto-trading:** places a single take-profit, so it cannot split 50/50. By default it uses the
  target and break-even rule from the auto-trading settings. Tick "Auto-trading follows this strategy's
  exits" in the strategy's Settings to use the strategy's own target, break-even trigger and time stop.

### A.P.A (Advanced Price Action)

Built-in, off by default. A.P.A is the three-step method taught in retail "Advanced Price Action"
courses: **A**nalysis, **P**oint of interest, **A**ction. The method is a framework, not one fixed
rule set, so the app pins it down to these rules. Every number below is a setting in the strategy's Settings.

- **Analysis:** trade only with the higher-timeframe bias. Buy only in the discount half of the H4
  dealing range (from the last H4 swing low to the last H4 swing high), and sell only in the premium
  half. You can turn the discount/premium filter off.
- **Point of interest (POI):** an unmitigated H4 order block or FVG in the bias direction, with price
  inside it or within 1x H4 ATR of it. The POI timeframe can be H1, H4 or D1, and the zone type can be
  order blocks only, FVGs only, or either.
- **Action:** price left the zone and came back into it (a tap) within the last 24 M15 candles. After
  the tap, an M15 CHOCH in the trade direction printed within the last 12 M15 candles. You can also
  require an M15 liquidity sweep before the CHOCH.
- **Entry:** a limit at the newest unmitigated M15 FVG or order block left by the CHOCH move. If there
  is none, the limit goes at the broken M15 level. The entry is at market if price is already back there.
- **Stop:** beyond the tap extreme plus the usual buffer. As an option, it can go beyond the far side
  of the H4 zone instead.
- **Targets, gates and score:** these are the same as every other setup.
- **Before the CHOCH:** the setup shows as "pending confirmation": an alert only, never auto-traded.
- **Expiry:** 6 hours.

### A.P.A LTF (H1 POI, M15 entry)

Built-in, off by default. The quick version of A.P.A MTF below: the same H1 zone and M15 entry, but price must have
tapped the zone within the last 12 M15 candles (3 hours) and the M15 CHOCH must have printed within the last 4 (1
hour). It expires after 2 hours. Its setups are nearly all A.P.A MTF setups too, so there is little reason to run both.
It entered on M5 until December 2026.

### A.P.A MTF (H1 POI, M15 entry)

Built-in, off by default. The zone is on **H1**, and the tap and the CHOCH are on **M15**. Price taps the zone within the last 16 M15
candles (4 hours), and then an M15 CHOCH prints within the last 8 candles (2 hours). Entry is at the
M15 FVG or order block left by that move, the stop goes beyond the tap, and the setup expires after
3 hours.

All three A.P.A strategies have the same settings in the strategy's Settings. The POI timeframe can be M15, H1, H4 or D1,
and the CHOCH and entry are always on M15.

### Timeframe alignment

Built-in, off by default. Top-down multi-timeframe analysis (also called confluence): trade only
when three timeframes agree. It picks its own direction from the higher timeframe, so it does not
need the overall bias.

| Preset | Higher (bias) | Middle (pullback) | Lower (entry) | Expiry |
|---|---|---|---|---|
| `intraday` (default) | H4 | H1 | M15 | 2 hours |
| `swing` | W1 | D1 | H4 | 8 hours |

1. **Bias (higher timeframe):** market structure is bullish (higher highs and higher lows) for buys,
   bearish for sells, and the close is beyond the 50 EMA. A ranging higher timeframe means no trade.
2. **Setup (middle timeframe):** within the last 12 candles, a pullback against the bias of at least
   0.5x ATR that reached value, within 0.5x ATR: the 50 EMA, an unmitigated order block or FVG, a
   support (resistance) level, or the previous breakout (BOS) level. If the pullback breaks the last
   higher-timeframe swing, the bias is broken and there is no trade.
3. **Trigger (lower timeframe):** after the pullback's extreme, a CHOCH in the trade direction or an
   engulfing candle at the pullback, on the lower-timeframe candles of the past hour. Entry is the
   trigger candle's close (market, or a limit back at it). No chasing: the entry must be within 1.5x
   middle-timeframe ATR of the pullback's extreme.
4. **Stop and targets:** the stop goes beyond the lower-timeframe swing that ended the pullback, plus
   a buffer (tight). TP1-TP3 are the next opposing levels built on the higher timeframe or above
   (swing levels, H4 order blocks, previous day/week high/low) at the minimum R:R or more. If there is
   none, the usual targets are used.
5. **News:** if high-impact news for the instrument is due within 2 hours, it stands aside (no
   alert at all). Turn `news_blackout` off in the strategy's Settings to fall back to the usual "wait for the release".

Settings in the strategy's Settings: `preset`, `htf_ema`, `require_ema`, `require_pullback` (off = "HTF bias + LTF
trigger" only, for when waiting for perfect alignment misses trades), `pullback_within_bars`,
`min_pullback_atr`, `value_ema`, `value_atr`, `trigger` (`either`, `choch`, `engulfing`),
`trigger_within_bars` (empty = the past hour), `max_extension_atr`, `targets` (`htf_levels` or
`all_levels`) and `news_blackout`. When you pick the swing preset, set the copy's expiry to 8 hours.

Alignment improves the odds but guarantees nothing. Position size still comes from your risk per
trade (a fixed 1-2% is typical). Backtest it before trading it live (see docs/BACKTEST_RESULTS.md).

### MTF trend pullback & breakdown

Built-in, off by default. Pure price action (no indicators), written for CHF/JPY but usable on any pair.
It picks its own direction from D1 and H4 structure, so it does not need the overall bias. Times in
its notes are shown in UTC and Lagos time.

1. **Bias (D1 + H4 only):** the last H4 structure break (a candle *close* beyond the most recent swing;
   a wick does not count) must be in the trade direction, and D1 structure must agree (lower highs and
   lower lows for sells, higher highs and higher lows for buys). D1 ranging: stand aside
   (`require_d1` off = trade the H4 bias alone).
2. **After a flip** (H4 broke against the daily trend): counter-trend trades only, at half size, with a
   1H close as the trigger. `counter_trend` off = stand aside instead.
3. **Key zones**, marked before any trade: broken support/resistance (role reversal), the latest H1/H4
   swing highs and lows, the last Tokyo, London and New York session highs/lows, round numbers
   (xx.00/xx.50: `round_step_pips` 50) and every level the engine already detects. Levels closer than
   the zone width (0.15x H1 ATR each side) merge into one zone that keeps all its reasons. The 61.8%
   retracement of the last H1 leg is noted as confluence (`require_fib` makes it mandatory).
4. **Setups**
   - **A) Pullback:** a 15m rejection candle on the last hour of candles: the wick goes into the zone
     *and* the candle closes back outside it. A touch alone is not a trigger.
   - **B) Breakdown:** a 1H close beyond a level within the last 12 H1 candles, not reclaimed since.
     Entry on the retest from the other side (a limit order at the level), never the breakout candle.
     If price ran to TP1 without a retest, the trade is skipped (never chase).
   - **C) Counter-trend:** A or B after a flip, half size, triggered on H1.
5. **Risk:** the entry zone is the rejection close to the zone edge (pullback) or the broken level
   (breakdown). Entry and R:R are measured from its middle (a limit there, or market if price is already
   there or better). The stop goes just beyond the zone or swing that invalidates the idea, never a fixed
   pip count, and the setup is skipped if that is more than 2.5x H1 ATR away. TP1 is the next zone at
   1.3R or more and closes 50% (the stop then moves to break-even); TP2 is the next zone at 2.5R or more
   (a 2.5R projection if there is none). The strategy's minimum R:R is 1:1.3.
6. **Filters (stand aside):**
   - the first 30 minutes of the London open (08:00-08:30 London: 09:00-09:30 Lagos in winter,
     08:00-08:30 Lagos in summer);
   - within 1 hour before a high-impact release for either currency, and after it until the 1H candle
     that contains it has closed (trade the reaction only after a 1H close);
   - Friday after 17:00 Lagos (no new entries). Every trade is closed by Friday 20:00 Lagos: no weekend
     holds;
   - central-bank decisions (Fed, SNB, BoJ, ECB and others) for either currency: trades are closed one
     hour before, and no setup is published with less than an hour to go;
   - thin Asian hours: pullbacks (fading a range edge) only, at half size (`asian_hours`: or stand aside,
     or trade normally);
   - Christmas and New Year (24 December to 1 January): half size (`holiday`: or stand aside).
7. **Size:** set your risk per trade at 1-2% in the auto-trading settings. Half-size setups (counter-trend,
   Asian hours, holidays) are sized at half of it, in the position plan and in auto-trading. After 2 losses
   in a row on the same day, auto-trading halves this strategy's size (`loss_streak`: or stops it for the
   day).

What it does not do: the hourly scan, signal cards and Telegram alerts replace the strategy text's
"output format" (Section 7), and the trade history and performance pages replace the running trade
log. This strategy is discretionary and has not been backtested on forex history here: judge it on its
log in R per trade, not on single trades. Backtests have no calendar, so the news and central-bank rules
never fire there.

### MMXM continuation

Built-in, off by default. Code: `backend/app/engine/mmxm.py`. It is the "type 1" continuation from the video
"Advanced MMXM Logic: Continuations" (Afyz, https://www.youtube.com/watch?v=3eTG_b5NTgw). It picks its own
direction, so it does not need the overall bias. Described for a buy; a sell is the exact mirror.

| `preset` | Setup timeframe | Entry timeframe | Expiry |
|---|---|---|---|
| `scalp` (default) | H1 | M15 | 2 hours |
| `intraday` | H4 | H1 | 4 hours |
| `swing` | D1 | H4 | 8 hours |

1. **Reversal:** within the last 20 setup candles, a candle sweeps the previous candle's low and closes back
   above it. It must be at a key level: an older swing low it swept, or an older fair value gap it traded
   into. The low has held since.
2. **Related markets at the reversal:** at least 2 cracks in correlation. SMT (one market makes a new low, the
   other does not) counts at the swept low and on the reversal candle. PSP is the two markets closing a
   candle in opposite directions.
3. **Expansion:** at least 1x ATR away from the low, leaving a fair value gap.
4. **Pullback:** the first return into that gap, no close through it, no deeper than half of the move.
5. **Related markets at the gap:** at least 1 crack in correlation, on closed setup candles: an SMT fill
   (the other market has not reached its own gap), an SMT inside the gap, or a PSP.
6. **V-shaped turn (entry timeframe):** a close above the open of the last run of down candles, at least 1x ATR
   off the low and within 8 candles of reaching the gap. Slower is consolidation: no trade.
7. **Entry, stop, targets:** the close of the turning candle; the stop goes beyond the pullback low plus a buffer
   (`stop_at`: or beyond the reversal low). 50% closes at the recent high made before the pullback and the
   rest at the opposite side of the range, the latest swing high at least 3x ATR above the reversal low. If the
   recent high pays less than 1.5R, the whole position goes for the range.

**From the video:** the order of events, the 2 / 1 / 0 related-market counts, the half-way pullback limit, the
V-shape rather than consolidation, the two targets and the timeframe pairs. **Chosen here** because the
video gives no numbers: every ATR and candle count, the stop buffer, the 1.5R minimum, the 50% partial and
the related-market table. All of them are settings.

**Related markets** (`peers`): EURUSD is compared with GBPUSD, XAUUSD with XAGUSD, NAS100 with SPX500 and US30,
BTCUSD with ETHUSD, and so on (`PEERS` in the code; the full list is in the strategy's Settings, where every
row can be edited). A minus sign marks a market that moves the opposite way, e.g. `-EURUSD` for USDCHF. An
instrument with no related market, or no data for it, is not traded while the counts are above 0. Backtests
load the related markets' H1 and D1 history too.

**Not covered:** the video's "type 2" continuation (a sideways range whose low is swept), which it rates lower,
and asset synchronization and strength switching, which it leaves to later lectures.
