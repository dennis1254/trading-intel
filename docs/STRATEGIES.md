# Strategies

The **Strategies** page in the dashboard shows the rules of every built-in strategy, the 100-point
score, and the gates that every setup must pass. It is also where you add your own strategies.

## Built-in strategies
Liquidity sweep + market structure shift, Trend pullback to demand/supply, and Breakout and retest.
Their code is in `backend/app/engine/setups.py`. Their plain-language rules are in
`backend/app/engine/strategies.py` (`BUILTIN`); a test fails if a built-in has no description.
Each can be switched off on the Strategies page.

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
  "targets": {"type": "levels"},       // or {"type": "r_multiples", "values": [2, 3, 4]}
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
(the page warns about this).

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
- Crypto: London and New York.

Change any instrument under **Best sessions per instrument** on the Strategies page; edits are
stored in `best_session_overrides` and "Reset to default" removes them. Session hours are DST-aware
and shown in WAT.
