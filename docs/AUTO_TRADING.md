# Auto-trading (MT5)

The platform can place published signals on your MT5 account through the bridge, then manage them:
breakeven, exit on a confirmed change of direction, cancel unfilled limits at expiry. It is **off by
default** and every action is recorded in the audit log on the **Auto-trading** page.

## Turn it on (demo)

1. Use an MT5 **demo** login in the terminal the bridge is attached to.
2. In `mt5bridge/.env` set `MT5_TRADING=on`, then restart the bridge.
3. In the MT5 terminal, switch on **Algo Trading** (toolbar button).
4. Keep the **worker** running (`start-all.cmd` starts it): it runs the hourly scan that executes
   signals and the one-minute trade manager.
5. Open **Auto-trading** in the dashboard, check the settings, click **Switch auto-execution on**.

## Live (real money)

Blocked twice until you choose otherwise:

- the bridge refuses real-money logins unless `MT5_ALLOW_LIVE=yes` is in `mt5bridge/.env`, and
- the backend refuses them until you type `TRADE REAL MONEY` under *Live trading* and click Arm.

Disarm with one click. Test on demo first.

## What gets executed

Only signals published by the **hourly scan** (manual scans never trade) that pass every check:

| Check | Default |
|---|---|
| Pair is eligible for auto-trading (Settings: *Trade every pair* or *Trade only the pairs ticked below*) | every pair |
| Signal's strategy is allowed (Settings: *Strategies used for auto-trading* and *Per-pair strategies*) | every strategy that is switched on |
| Inside your trading hours: a ticked session or custom window (only when *Trade only in the sessions or hours below* is on) | any time the market is open |
| Not inside a no-trade time (weekly) or no-trade date | none |
| Score at least (Settings: *Minimum score*, or the strategy's own under *Minimum score per strategy*) | 75 |
| Not a BUY while H1 RSI is overbought (70+) or a SELL while it is oversold (30 or less; levels under Settings → Trade rules) (only when *Skip overbought buys and oversold sells* is on; RSI as of the scan that published the signal) | off |
| Not covered by a learned adjustment you approved that skips it (see *Learning from results* and *Learning from your own trades*) | none |
| Signal age at most | 20 min |
| Entry confirmation has printed (the setup is not "pending confirmation") | always |
| Real market data (never simulated), not yet filled, has a stop-loss | always |
| Trades per day (WAT day) | 2 |
| Open trades and working orders at once | 2 |
| One trade per instrument at a time | always |
| Daily loss limit (today's closed + open P/L) | 2% of balance (max 100%) |
| Market entry: price no further past the planned entry than | 0.25 R |
| Market entry: TP1 R:R from the fill price (ask/bid) still at least the setup's minimum | always |
| Risk per trade (lot size from the stop distance, via MT5's own profit calculation) | 1% (max 20%) |
| Maximum risk per trade, an amount in the account's currency (see below) | no limit (0) |
| Take-profit placed on the order (or part at TP1 and the rest at TP2/TP3, see below) | whole position at TP2 |

### Maximum amount risked per trade

**Maximum risk per trade (amount)** caps what *Risk per trade (%)* works out to. With a balance of 200, 20% risk and a
maximum of 30, a trade risks 30, not 40. Once 20% of the balance is below 30, the percentage applies again.

- Lots are rounded down, so the loss at the stop is at or under the maximum. When a trade is split at TP1, both
  parts together stay within it.
- Market orders leave room for the 20 points of entry slippage they allow, so they risk slightly less.
- If the broker's minimum lot would lose more than the maximum, the order is refused and the reason is logged.
- A strategy's smaller size, or half size after losses, is taken from the limited amount (30 becomes 15).

The maximum covers the planned loss at the stop, spread included. It does not cover commission, swap, or price
jumping past the stop (news, weekend gaps), when MT5 closes at the next available price.

Backtests of these settings apply the same maximum, in USD. Their results also deduct typical costs, so a losing trade
can show slightly more than the maximum.

### Strategies, per pair

*Trade every pair* leaves commodities out until you tick **Include commodities** beside it. With *Trade only
the pairs ticked below*, commodities are traded only if you tick them in the list.

Under Settings, **Strategies used for auto-trading**:

- *Every strategy that is switched on* trades signals from any strategy enabled on the Strategies page.
- *Only the strategies ticked below* trades signals from the ticked strategies only (built-in or
  custom). Strategies switched off on the Strategies page are shown as "(off)": they publish no
  signals, so ticking them has no effect until you switch them on.
- **Per-pair strategies**: add a pair and tick the strategies for it. That choice replaces the one
  above for that pair, e.g. XAUUSD only on A.P.A while every other pair uses the global list. A pair
  added with nothing ticked is not auto-traded.

Signals from other strategies still appear in the app and on Telegram; a blocked one is logged in
the audit log with the reason. Renaming a custom strategy carries it over in these choices.

### Minimum score, per strategy

Under Settings, **Minimum score per strategy** lets each strategy have its own bar, e.g. A.P.A from 85 while
another strategy trades from 78. A strategy's own score replaces the general *Minimum score* for its signals,
higher or lower; leave it blank to use the general one. The same score applies on every pair.

Signals are normally published only from a score of 75 (`PUBLISH_MIN_SCORE`), or 80 for crypto
(`PUBLISH_MIN_SCORE_CRYPTO`). A strategy with a lower score of its own is published from that score instead, so
those signals are traded. They also appear in the app and on Telegram, marked "Below the usual minimum"; to
keep them off Telegram, use *Alert routing* rules with a minimum score. Strategies left blank keep the
75/80 floor even if the general minimum is lower. Exchange futures are never auto-traded, so they keep it too.

### Trading hours and no-trade times

Under Settings, **Trading hours** (all times WAT):

- *Trade only in the sessions or hours below* limits new orders to the sessions you tick (Sydney,
  Asian, London, New York, London/New York overlap; these follow daylight saving) plus any custom
  windows you add. Ticking nothing with the option on means nothing is auto-traded.
- **Do not trade (weekly)**: windows such as the Monday open, Friday afternoon or the daily rollover.
  A window whose end is before its start runs past midnight; the ticked days are the days it starts.
- **Do not trade (dates)**: one-off periods such as holidays or an NFP/FOMC day.

No-trade times always win over trading windows. They only stop new orders: open trades and pending
limits keep being managed. A blocked signal is logged in the audit log with the reason.

The bridge independently refuses an order without a stop-loss, with the stop or target on the
wrong side or inside the broker's minimum distance, or whose loss at the stop exceeds
`MT5_MAX_RISK_PCT` of the balance. If the minimum lot would risk more than allowed, the order is
refused rather than rounded up.

### Confirmation first

To stop the "needs confirmation" signals and alerts altogether, turn on **Only publish confirmed setups** under
Settings → Trade rules (off by default). Auto-trading skips them either way.

Some setups mark a zone or level before price has reacted there (Trend pullback, Breakout and
retest, the A.P.A strategies before their CHOCH, and any setup with high-impact news due within two
hours). Those are published as "needs confirmation" alerts only; auto-trading never places an order
for them, not even a limit. The hourly scan checks them again, and once the confirmation candle has
closed it publishes the confirmed setup, which replaces the earlier alert. That one is traded:

- at market, if price is still at the entry area and the R:R from the current price meets the
  setup's minimum, or
- as a limit order on a retracement to the entry (zone edge, FVG/order block left by the CHOCH, or
  the broken level), if price has already moved away.

Limit signals are placed as limit orders (good till cancelled) and cancelled by the platform at
the signal's expiry. Market signals fill at the current price with up to 20 points of slippage.

## Taking part of the profit at TP1

Under Settings, **Take-profit**: *Close the whole position at one target* (the default), or *Take part of the profit
at TP1*, with:

| Setting | Default |
|---|---|
| Close at TP1 (%) | 50 |
| TP1 at most (R), measured from the planned entry. A nearer TP1 is used as it is; a further one closes the part at this distance. 0 = no limit | 2 |
| Close the rest at | TP2 (or TP3) |

The bridge places the trade as two MT5 positions with the same stop, whose lots add up to the usual risk, so MT5
closes each at its own target even when the worker is not running. They count as one trade in the limits, history and
statistics, with the profits added together.

**On a running trade** whose TP1 was limited, *Use the signal's TP1* under Open trades moves that part's target to the
signal's own TP1. *Back to the limit* undoes it, unless price is already past the limit. A limit order can be switched
once it has filled.

The position stays whole when:

- it is under two minimum lots (0.02 on most symbols), or the account nets positions (Exness accounts normally hedge).
  It then goes to the second target; the order's audit entry says why. With few lots the share is rounded to the lot step;
- the strategy has *Auto-trading follows this strategy's exits* ticked: its own target, for everything;
- TP1 was moved in front of an H4/D1/W1 block and is within the limit: everything closes there;
- all the signal's targets are one price within the limit. (One target further away is split: News Shock Retest's 2.5R
  becomes part at 2R and the rest at 2.5R.)

Breakeven, change of direction, the end-of-day close and the kill switch act on both parts. TP1 itself does not move
the stop; *Breakeven at (R)* does, by default at 1R, before TP1 is reached. If you set it to 0 or above TP1, the
rest keeps its original stop after TP1.

If MT5 refuses the second position, the first stays open with its stop and target, smaller than planned, and the audit
log says so. **After updating, restart the MT5 bridge**: an older one ignores the split and places the whole position
at the second target.

**Backtests** can use the same rules: on the Backtests page choose *Exits: My auto-trading settings*. They are filled in
from your saved settings and can be changed for that run. They cover the take-profit, the TP1 limit, break-even and the
change-of-direction exit. The other choice is each strategy's own targets, as before.

## Learning from results

**Strategy lab → Learning** shows what each strategy earned in each market condition (trending, ranging, high volatility)
and session, and suggests changes to auto-trading. **Nothing changes until you press Approve**, on demo and live alike.

- **It learns from** your closed signals: the real result where auto-trading took the signal, else the tracked result less
  typical costs. You can add one finished backtest. Recent trades count more (*How fast it adapts*). Signals that a change
  skips are still published and tracked, so it can see a strategy recover. Exchange futures and signals that never got
  their entry confirmation are left out.
- **It suggests** skipping a strategy in one condition or session, trading it at half size there, or lifting a change once
  that group has stopped losing. A group needs 20 trades on 10 different days. *Skip* needs a loss that chance would give
  less than 5% of the time after allowing for how many groups were looked at; *half size* needs under 10% on its own.
- **An approved change** applies from the next order. It can only skip a trade or halve it.
  It never raises risk, never touches open trades, and stays until you remove it or approve lifting it. If half your risk
  is under the broker's smallest lot, the order is refused.
- A suggestion you dismiss, or a change you remove, comes back only when the group has 1.5 times as many trades.
- New suggestions are sent to Telegram once (again after a week if still unanswered). Answers are in the audit log.
- **Would adapting have helped?** replays the same trades week by week, learning only from trades that had already closed.
  Look at it before approving: on some histories adapting makes no difference or costs money.

Backtests do not apply the approved changes: they were learned partly from the same period, which would flatter the result.

The code is in `backend/app/engine/adaptive.py`. API: `GET /api/adaptive`, `GET /api/adaptive/replay`,
`PUT /api/adaptive/settings`, `POST /api/adaptive/rules/{id}`.

## Learning from your own trades

**Trading → My trades** reads the trades you open by hand in MT5 (and those in your journal), analyses them, and compares
them with auto-trading. It never changes, closes or copies them. **Nothing it finds changes auto-trading until you approve.**

- **It picks up** positions of the pairs the platform follows that you opened yourself: not the platform's own, not another
  expert's, and only on the account MT5 is logged in to. The worker checks every minute. The bridge must be on this version
  (`GET /trade/manual`): update it and **restart** it. About 6 past trades are analysed per minute.
- **For each trade** it works out the session, market condition, trend, your usual risk, and what the platform's own
  strategies saw at that moment. Open trades get remarks (no stop, against the trend, a habit that costs you money), sent to
  Telegram once each. 1R is the distance to your first stop. A trade with no stop is measured against 1.5x the H1 ATR and
  marked *estimated*.
- **You and auto-trading** counts both from the day both were trading, in R after costs. It names a winner only with 20
  trades each on 10 days and a gap luck would give less than 5% of the time. It also replays your entries with
  auto-trading's exits, to tell your entries from your exits.
- **Changes to auto-trading** are suggested where you lose *and* the platform's own signals lose in the same condition,
  trend, session or weekday. Your results only choose what to look at. The platform's signals have to show the loss on
  their own. An approved change applies to every strategy, and only skips trades or halves them. Where both win but your
  settings keep auto-trading out, it says so and leaves the setting to you.
- **A strategy from your trades**, *My manual edge*, is made only when your trades show an edge: 30 analysed trades on 10
  days with an average that luck rarely gives, both as you closed them and when held to a fixed stop and target. It uses the
  conditions your winning entries share, and only the pairs you traded and did not lose on. It is saved **switched off**.
  Approving it needs a finished backtest of its current rules, and lets auto-trading take its signals within your limits.

An edge in few trades can still be luck, and the strategy copies the pattern in your entries, not your judgment. Part of
the backtest covers the period the rules came from, which flatters it.

The code is in `backend/app/engine/manual.py` and `manual_strategy.py`. API: `GET /api/manual`, `PUT /api/manual/settings`,
`POST /api/manual/strategy/backtest`, `POST /api/manual/strategy/approve`.

## Backtesting these settings

On the Backtests page tick **Use my auto-trading settings**, then run *All my auto-trading pairs* or *Only the pairs I
pick*. The list holds the pairs these settings can trade: eligible, with at least one allowed strategy that is switched
on. Risk, the maximum risk per trade, minimum score, trades per day, open trades and the daily loss limit can be changed for that run; the saved
settings stay as they are.

The run looks for signals every hour like the scanner, then goes through the signals of all pairs in time order on one
account, with the checks in *What gets executed* and the exits above: per-pair strategies, scores, trading hours and
no-trade times, overbought/oversold, limits per day and at once, daily loss limit, risk per trade on the balance at that
moment, minimum lot, the TP1 split, break-even with spread and buffer, change of direction and the end-of-day close.
The report lists the signals that were not traded by reason, with what they would have made.

It cannot reproduce: high-impact news holding a setup back, currency strength and news in the score, your broker's exact
spread and swap, and the scanner's hourly shortlist (a backtest checks every pair every hour, so it finds more signals
when many pairs run). *Max signal age*, the kill switch and live arming have no effect. Pairs run one after another, two to
ten minutes each for six months, depending on the PC and strategies. While it runs, the page shows signals before the
limits across pairs; which ones are traded is decided when the last pair is done. A pair without price history is left out and named in the report.

## Managing open trades (every minute)

- **Breakeven:** once price is `breakeven_at_r` R in profit (default 1R), the stop moves to the
  entry plus the current spread plus `breakeven_buffer_pips`. Done once; the stop only ever moves
  in your favour.
- **Change of direction:** when a candle of `exit_tf` (default M15) closes and the market-structure
  engine finds a CHOCH against the trade that formed after the entry, the trade is closed at
  market. Checked once per newly closed candle.
- **Closes in MT5** (stop, target, or by hand) are picked up with the net P/L (profit, swap,
  commission) and written to the executed-trades journal, separate from theoretical signal results.

## Kill switch

**KILL SWITCH** on the Auto-trading page cancels every pending order and closes every open
position the platform opened, and blocks new orders until you click Resume. Closing and
moving stops keep working even if `MT5_TRADING` is off, so you can always get out.

Only orders carrying the platform's magic number (20261212) are listed, changed or closed. Trades
you place yourself in MT5 are never touched.

## Telegram

When Telegram is configured you get a message for each order, refusal, breakeven move,
change-of-direction exit and kill switch.
