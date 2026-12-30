"""Strategy catalogue: the rules of the built-in setups, and user-defined strategies.

Built-in strategies are code (engine/setups.py); their rules are described here in plain
language so the dashboard can show exactly what each one requires. A test checks that every
built-in builder has a description.

Custom strategies are JSON definitions validated by the models below. They are evaluated
on the same multi-timeframe analysis as the built-ins (closed candles only), produce the
same Setup objects, and then pass through the same hard gates (minimum R:R, no chasing,
spread, event risk) and the same 100-point score and publish thresholds. A custom strategy
can only decide *where* an idea exists; it cannot bypass risk rules or the score.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field, field_validator, model_validator

TIMEFRAMES = ("W1", "D1", "H4", "H1", "M30", "M15", "M5")
BACKTEST_TIMEFRAMES = ("W1", "D1", "H4", "H1", "M15")
TF = Literal["W1", "D1", "H4", "H1", "M30", "M15", "M5"]
Rel = Literal["with", "against"]
SESSIONS = ("Sydney", "Asian", "London", "New York", "London/New York", "Off-session")

# ----------------------------------------------------------------- built-in rules
BUILTIN = {
    "sweep_mss": {
        "name": "Liquidity sweep + market structure shift",
        "timeframe": "M15 (bias from W1/D1/H4)",
        "summary": "Price takes out liquidity, then shifts structure the other way. Enter on the retrace.",
        "requires": [
            "Higher-timeframe bias is bullish (for buys) or bearish (for sells).",
            "An M15 change of character (CHOCH) in the bias direction within the last 16 M15 candles.",
            "A liquidity sweep in the same direction within the 24 candles before that CHOCH "
            "(wick through a swing, close back inside).",
        ],
        "entry": "Limit order at the newest unmitigated M15 FVG or order block left by the displacement; "
                 "if there is none, at the broken M15 structure level.",
        "stop": "Beyond the sweep extreme, plus a buffer (10% of M15 ATR, at least 2x spread).",
        "targets": "TP1-TP3 at the next real opposing levels with at least the minimum R:R; "
                   "R-multiple projections only where no level exists (labelled as such).",
        "confirmation": "Already confirmed by the sweep and CHOCH (status actionable).",
        "invalidation": "M15 close beyond the sweep extreme.",
        "expiry": "4 hours.",
    },
    "zone_pullback": {
        "name": "Trend pullback to demand / supply",
        "timeframe": "H4, H1, M30 or M15 zone; candle pattern on M15 or higher",
        "summary": "In an established trend, buy a pullback into demand after a bullish candle closes there, or sell a "
                   "rally into supply after a bearish one.",
        "requires": [
            "Higher-timeframe bias is bullish (for buys) or bearish (for sells).",
            "An unmitigated order block or FVG in the bias direction on H4, H1, M30 or M15. If several qualify, the "
            "highest timeframe is used, and it scores more (H4 +3, H1 +2, M30 +1).",
            "Price inside the zone or within 1 ATR of it (the zone's own timeframe).",
            "After the zone is complete, price reaches it and a candle pattern closes there on M15, M30, H1 or H4: "
            "bullish at demand (rejection candle, engulfing, morning star), bearish at supply (rejection candle, "
            "engulfing, evening star).",
        ],
        "entry": "Only after the pattern has closed: at market if price is at its close or better, otherwise a limit at "
                 "that close.",
        "stop": "Beyond the candle pattern's own low (high for sells) plus a buffer (10% of that candle's ATR, at least 2x "
                "spread). With day trading off: beyond the far side of the zone or the pattern, whichever is further.",
        "targets": "Same as all setups: next real opposing levels, projections only where none exist.",
        "confirmation": "The pattern must have closed within the last 4 M15 candles (the hour since the previous scan). "
                        "Without it the setup is 'pending confirmation': shown as an alert, never auto-traded.",
        "invalidation": "Price beyond the stop.",
        "expiry": "12 hours.",
    },
    "breakout_retest": {
        "name": "Breakout and retest",
        "timeframe": "H1",
        "summary": "After a break of structure, trade the first retest of the broken level.",
        "requires": [
            "Higher-timeframe bias is bullish (for buys) or bearish (for sells).",
            "An H1 break of structure (BOS) in the bias direction within the last 10 H1 candles.",
            "Price back at the broken level: between the level and 0.6x H1 ATR beyond it.",
        ],
        "entry": "Only after confirmation: at market, from wherever price is at the retest (the R:R gates "
                 "use that price).",
        "stop": "Beyond the retest's own low (high for sells) plus a buffer. With day trading off: beyond the swing before "
                "the breakout.",
        "targets": "Same as all setups.",
        "confirmation": "An M15 CHOCH in the breakout direction after the breakout, within the last 8 M15 "
                        "candles, while price is at the level. Until then it stays 'pending confirmation': "
                        "shown as an alert, never auto-traded.",
        "invalidation": "Price beyond the stop.",
        "expiry": "12 hours.",
    },
    "h4_trend_choch": {
        "name": "H4 trend + M15 CHOCH",
        "timeframe": "M15 entry, direction from H4",
        "summary": "Trade in the H4 trend direction on the close of an M15 change of character, "
                   "unless a tested higher-timeframe level sits just ahead of price.",
        "requires": [
            "H4 market-structure trend is bullish (for buys) or bearish (for sells). The overall "
            "bias is not required: this strategy takes its direction from H4 alone.",
            "An M15 CHOCH in the H4 trend direction on one of the last 4 closed M15 candles "
            "(the hourly scan sees every M15 candle of the past hour).",
            "No tested support or resistance on H4, D1, W1 or MN within 1x H4 ATR ahead of price. "
            "Tested means price has turned there at least twice (a swing cluster with 2+ touches); "
            "untested levels are ignored.",
        ],
        "entry": "The close of the M15 CHOCH candle: at market if price is at or better than that "
                 "close, otherwise a limit order back at it.",
        "stop": "Beyond the M15 swing the CHOCH turned from, plus a buffer (10% of M15 ATR, at least 2x spread).",
        "targets": "Same as all setups: next real opposing levels with at least the minimum R:R.",
        "confirmation": "Already confirmed by the closed CHOCH candle (status actionable).",
        "invalidation": "M15 close beyond the swing the CHOCH turned from.",
        "expiry": "2 hours.",
    },
    "h4_choch_quick_tp": {
        "name": "H4 trend + M15 CHOCH (quick TP)",
        "timeframe": "M15 entry, direction from H4",
        "summary": "Same entry, stop and level filter as H4 trend + M15 CHOCH, with a single take-profit "
                   "at a fixed pip distance or the next major level, whichever comes first.",
        "requires": [
            "Everything H4 trend + M15 CHOCH requires (H4 trend, M15 CHOCH close, no tested "
            "H4/D1/W1/MN level within 1x H4 ATR ahead).",
        ],
        "entry": "The close of the M15 CHOCH candle (market, or a limit back at it).",
        "stop": "Beyond the M15 swing the CHOCH turned from, plus a buffer.",
        "targets": "One take-profit for the whole position: 30 pips (change it in Settings) or the first "
                   "major opposing level on H1 or above that is at least 1.5R away (swing clusters, order "
                   "blocks/FVGs, previous day/week high/low, equal highs/lows), whichever is nearer. Nearer "
                   "levels are skipped. Placed slightly in front of a level. This strategy's minimum R:R is "
                   "1:1.5 (others keep your 1:2): a pip target under 1.5R is not published.",
        "confirmation": "Already confirmed by the closed CHOCH candle (status actionable).",
        "invalidation": "M15 close beyond the swing the CHOCH turned from.",
        "expiry": "2 hours.",
    },
    "trend_momentum": {
        "name": "Trend momentum pullback",
        "timeframe": "H1 entry, direction from D1 and H4",
        "summary": "Time-series momentum (trend following), the best-documented edge across currencies, "
                   "metals, indices and crypto: trade in the direction of the last ~3 months, entering on an "
                   "H1 pullback that has just ended.",
        "requires": [
            "Daily momentum: the close is above (buys) or below (sells) its close 63 trading days ago "
            "(about 3 months) and the 200-day EMA. The overall bias is not required.",
            "H4 trend agrees: EMA20 above EMA50 and the close above EMA50 (mirror for sells).",
            "An H1 pullback in the last 8 candles: price reached the H1 20 EMA and RSI(14) fell to 45 "
            "or below (55 or above for sells).",
            "The latest closed H1 candle resumes the trend: it closes beyond the 20 EMA and beyond the "
            "previous candle's high (low for sells).",
        ],
        "entry": "The close of that H1 candle: at market if price is at or better, otherwise a limit back at it.",
        "stop": "Beyond the pullback's extreme plus a buffer, and at least 1x H1 ATR from the entry.",
        "targets": "Same as all setups: next real opposing levels with at least the minimum R:R "
                   "(trend following earns from the few trades that run, so targets are not capped early).",
        "confirmation": "Already confirmed by the closed H1 candle (status actionable).",
        "invalidation": "H1 close beyond the pullback's extreme.",
        "expiry": "3 hours.",
        "evidence": "Moskowitz, Ooi & Pedersen (2012), 'Time Series Momentum', Journal of Financial Economics; "
                    "Hurst, Ooi & Pedersen (2017), 'A Century of Evidence on Trend-Following Investing'. "
                    "The evidence is for diversified portfolios held for weeks to months; this intraday "
                    "entry is an adaptation and must be judged on its own backtest.",
    },
    "session_sweep_wm": {
        "name": "Session sweep + W/M reversal",
        "timeframe": "M15 entry",
        "summary": "With the H4 trend: buy after the previous session's low is swept and price reclaims it with a W (double "
                   "bottom); sell after the previous session's high is swept and price falls back with an M "
                   "(double top). One take-profit at 80% of the way to the next H1-or-higher level.",
        "requires": [
            "Previous session = the most recently finished of Sydney, Asian, London and New York (each in "
            "its own local time, so DST is handled). Its low (buys) or high (sells) from M15 candles.",
            "A sweep: one of the last 8 M15 candles since that session ended traded beyond that low (high).",
            "The latest M15 candle closed back above the low (below the high), or within 0.3x M15 ATR of it: "
            "the 'support (resistance) range'.",
            "A W (buys) or M (sells) on M15: two swing lows (highs), the second no more than 0.5x ATR "
            "beyond the first, one of them at or beyond the swept level, and a close through the neckline "
            "(the swing between them) on one of the last 6 candles.",
            "With the trend: H4 market structure is bullish for buys, bearish for sells (choose H1, D1 or "
            "off in Settings).",
            "A next opposing level on H1 or higher (H1/H4/D1/W1 swing clusters and order blocks, equal "
            "highs/lows, previous day/week high/low) to aim at.",
        ],
        "entry": "Your choice (in Settings): on the close of the neckline-break candle (default), or on a "
                 "retracement to the neckline (limit order). At market if price is already at or better.",
        "stop": "Beyond the sweep extreme (the lower of the two bottoms / higher of the two tops) plus a buffer.",
        "targets": "One take-profit for the whole position at 80% of the distance from entry to the next "
                   "H1-or-higher opposing level. This strategy's minimum R:R is 1:1.5 (change it in Settings).",
        "confirmation": "Already confirmed by the closed neckline-break candle (status actionable).",
        "invalidation": "Price beyond the sweep extreme.",
        "expiry": "2 hours.",
    },
    "news_shock_retest": {
        "name": "News Shock Retest v5.2",
        "timeframe": "H1",
        "summary": "Port of your TradingView indicator. A news-sized shock candle arms a setup; enter when price "
                   "pulls back into that candle and closes back out of it. Each pair uses its own tuned shock size "
                   "and pullback depth from the v5.2 table, enters only on that pair's best weekdays, exits in full at 2.5R (or 50% at a per-pair TP1), and "
                   "moves the stop to break-even halfway to the target. Time stop after 24 candles.",
        "requires": [
            "Settings (v5 'per-pair table', the default): each pair loads its own shock size and pullback depth "
            "from the table (every row can be edited in Settings), for example EURUSD 1.75x / 0.75, GBPJPY 1.5x / 0.15, XAUUSD 1.0x / "
            "0.1, NAS100 2.0x / 0.65. CHFJPY also has an alternative preset (1.75x / 0.5), used when you tick "
            "'use alternative preset'. Pairs not in the table use the manual numbers. Other modes: manual, or "
            "the v4.1 preset per asset class.",
            "Shock candle (closed H1): range at least the pair's shock size x ATR(14) of the candle before, body "
            "at least 50% of the range, and not a gap candle (open more than 1x ATR from the previous close). "
            "Green arms a buy, red arms a sell. Longs and shorts can each be switched off.",
            "The setup stays armed for 8 candles. It is cancelled if a candle closes beyond the other end of "
            "the shock candle (below its low for buys, above its high for sells).",
            "Entry candle: wicks into the pullback level and closes back on the trade's side of it. The stop "
            "has to be between 0.5x and 3x ATR away, or the trade is skipped.",
            "Fundamental filter (the indicator's 'shock must agree'): TradingView's economic data is not available here. "
            "The market reaction is: DXY, US10Y and VIX come from your MT5 broker, or from Yahoo Finance's public "
            "hourly data when the broker lacks them (any neither has count as 0, as in the script), each candle's change as a z-score over 50 candles, summed over 6, mixed per asset class "
            "(USD pairs: DXY; gold: DXY, US10Y, VIX; indices: VIX, US10Y) and multiplied by the pair's reaction weight "
            "from the table (2.0 unless set; NZDUSD 0.5, GBPUSD 0.8, GBPAUD 1.0, USOIL 1.4, JP225 2.1, NAS100 10). A "
            "score of +0.5 or more agrees with buys, -0.5 or less with sells. Crosses without USD have no reaction. "
            "Default: skip the trade if the reaction, the official-news verdict or (currencies) the currency-strength "
            "difference disagrees. Options: must agree, v5's rule (the reaction alone must agree), or off.",
            "Best days (v5.2, per-pair table, on by default): each pair only enters on the weekdays listed for it, "
            "in UTC unless you pick another timezone. For example XAUUSD Tue and Thu, EURNZD Mon to Wed, SPX500 Wed "
            "and Fri. EURUSD, EURCHF, AUDUSD, AUDNZD, NZDUSD, NZDCHF and JP225 trade every day.",
            "Optional filters (v5.2, all off by default): a minimum shock size (x the shock threshold), a minimum "
            "market reaction score in the trade direction, only with the H1 200-EMA trend, skip entries between "
            "two UTC hours (22 to 6 unless changed), and skip chosen weekdays.",
            "Backtest from: ignore shocks before a date (default 1 Jan 2015, as in the script), to test on data "
            "the settings were not tuned on.",
        ],
        "entry": "At market on the close of the rejection candle.",
        "stop": "Beyond the shock candle (its low for buys, high for sells) plus 0.1x ATR. Moved to entry once "
                "price is halfway to TP2 (break-even trigger, adjustable or off).",
        "targets": "Per-pair table: the whole position closes at 2.5R. GBPUSD and JP225 close 50% at 1R "
                   "and GBPAUD 50% at 2.25R first (stop to break-even), the rest at 2.5R. Manual mode: 50% at TP1, "
                   "the rest at TP2. The account's minimum R:R does not apply. Auto-trading places one "
                   "take-profit: the one chosen in the auto-trading settings, or this strategy's own (final target, "
                   "break-even trigger and time stop) if you tick 'Auto-trading follows this strategy's exits' in Settings.",
        "confirmation": "Already confirmed by the closed rejection candle (status actionable).",
        "invalidation": "Price beyond the stop (the shock candle's far end plus buffer).",
        "expiry": "1 hour to enter; an open trade is closed after 24 candles (the time stop).",
    },
    "apa": {
        "name": "A.P.A (Advanced Price Action)",
        "timeframe": "H4 point of interest, M15 entry",
        "summary": "Analysis, Point of interest, Action: with the higher-timeframe trend, wait for price to come "
                   "back into an H4 order block or FVG in the discount (buys) or premium (sells) half of the range, "
                   "then enter on an M15 change of character out of it.",
        "requires": [
            "Analysis: higher-timeframe bias is bullish (for buys) or bearish (for sells).",
            "Analysis: the point of interest sits in the discount half of the H4 dealing range for buys (premium "
            "half for sells). The range runs from the last H4 swing low to the last H4 swing high.",
            "Point of interest: an unmitigated H4 order block or FVG in the bias direction, with price inside it or "
            "within 1x H4 ATR of it.",
            "Action: price left the zone and has come back into it (a tap) within the last 24 M15 candles, then "
            "printed an M15 CHOCH in the trade direction within the last 12 M15 candles. Optionally, a liquidity "
            "sweep before the CHOCH.",
        ],
        "entry": "Limit at the newest unmitigated M15 FVG or order block left by the CHOCH move; if there is none, at "
                 "the broken M15 structure level. At market if price is already back there.",
        "stop": "Beyond the tap extreme (the lowest low since the tap for buys, the highest high for sells) plus a "
                "buffer (10% of M15 ATR, at least 2x spread). Option: beyond the far side of the H4 zone instead.",
        "targets": "Same as all setups: next real opposing levels, projections only where none exist.",
        "confirmation": "The M15 CHOCH after the tap. Before it prints, the setup is 'pending confirmation' and is "
                        "not published or traded.",
        "invalidation": "M15 close beyond the stop reference; an H4 close through the far side of the zone cancels "
                        "the point of interest.",
        "expiry": "6 hours.",
    },
    "apa_ltf": {
        "name": "A.P.A LTF (H1 POI, M15 entry)",
        "timeframe": "H1 point of interest, M15 entry",
        "summary": "The quick version of A.P.A MTF: the same H1 zone and M15 entry, but the tap and the change of "
                   "character must be more recent. Buy a return to an H1 order block or FVG in the discount half of the H1 range (sell "
                   "in the premium half) after an M15 change of character.",
        "requires": [
            "Analysis: higher-timeframe bias is bullish (for buys) or bearish (for sells).",
            "Analysis: the point of interest sits in the discount half of the H1 dealing range for buys (premium "
            "half for sells), from the last H1 swing low to the last H1 swing high.",
            "Point of interest: an unmitigated H1 order block or FVG in the bias direction, with price inside it or "
            "within 1x H1 ATR of it.",
            "Action: price left the zone and came back into it within the last 12 M15 candles (3 hours), then "
            "printed an M15 CHOCH in the trade direction within the last 4 M15 candles (1 hour). Optionally, a "
            "liquidity sweep before the CHOCH.",
        ],
        "entry": "Limit at the newest unmitigated M15 FVG or order block left by the CHOCH move; if there is none, at "
                 "the broken M15 structure level. At market if price is already back there.",
        "stop": "Beyond the tap extreme plus a buffer (10% of M15 ATR, at least 2x spread). Option: beyond the far "
                "side of the H1 zone instead.",
        "targets": "Same as all setups: next real opposing levels, projections only where none exist.",
        "confirmation": "The M15 CHOCH after the tap. Before it prints, the setup is 'pending confirmation' and is not "
                        "published or traded.",
        "invalidation": "M15 close beyond the stop reference; an H1 close through the far side of the zone cancels the "
                        "point of interest.",
        "expiry": "2 hours.",
    },
    "apa_mtf": {
        "name": "A.P.A MTF (H1 POI, M15 entry)",
        "timeframe": "H1 point of interest, M15 entry",
        "summary": "A.P.A between the original and the LTF version: a return to an H1 order block or FVG in the "
                   "discount half of the H1 range (premium for sells), then an M15 change of character. More "
                   "setups than H4 zones.",
        "requires": [
            "Analysis: higher-timeframe bias is bullish (for buys) or bearish (for sells).",
            "Analysis: the point of interest sits in the discount half of the H1 dealing range for buys (premium "
            "half for sells), from the last H1 swing low to the last H1 swing high.",
            "Point of interest: an unmitigated H1 order block or FVG in the bias direction, with price inside it or "
            "within 1x H1 ATR of it.",
            "Action: price left the zone and came back into it within the last 16 M15 candles (4 hours), then "
            "printed an M15 CHOCH in the trade direction within the last 8 M15 candles (2 hours). Optionally, a "
            "liquidity sweep before the CHOCH.",
        ],
        "entry": "Limit at the newest unmitigated M15 FVG or order block left by the CHOCH move; if there is none, at "
                 "the broken M15 structure level. At market if price is already back there.",
        "stop": "Beyond the tap extreme plus a buffer (10% of M15 ATR, at least 2x spread). Option: beyond the far "
                "side of the H1 zone instead.",
        "targets": "Same as all setups: next real opposing levels, projections only where none exist.",
        "confirmation": "The M15 CHOCH after the tap. Before it prints, the setup is 'pending confirmation' and is not "
                        "published or traded.",
        "invalidation": "M15 close beyond the stop reference; an H1 close through the far side of the zone cancels the "
                        "point of interest.",
        "expiry": "3 hours.",
    },
    "mtf_alignment": {
        "name": "Timeframe alignment",
        "timeframe": "H4 bias, H1 pullback, M15 entry (or swing W1/D1/H4 in Settings)",
        "summary": "Top-down multi-timeframe confluence: the higher timeframe sets the direction, the middle "
                   "timeframe pulls back to value, and the lower timeframe times the entry. Trade only when all "
                   "three agree; buy dips in an uptrend, sell rallies in a downtrend, never chase.",
        "requires": [
            "Higher timeframe (H4): market structure bullish (higher highs and higher lows) for buys, bearish for "
            "sells, and the close on the same side of the 50 EMA. Ranging or choppy: no trade. The overall bias is "
            "not required: this strategy takes its direction from the higher timeframe alone.",
            "Middle timeframe (H1): within the last 12 candles, a pullback against the bias of at least 0.5x H1 ATR "
            "that reached value (within 0.5x H1 ATR): the H1 50 EMA, an unmitigated H1 order block or FVG, a "
            "support (resistance) level, or the previous H1 breakout level. The pullback must not break the last "
            "H4 swing low (high), or the bias is broken.",
            "Lower timeframe (M15): after the pullback's extreme, an M15 CHOCH in the trade direction or an "
            "engulfing candle at the pullback, on one of the last closed M15 candles of the past hour.",
            "Not chasing: the entry is no more than 1.5x H1 ATR from the pullback's extreme.",
            "News: no high-impact release for the instrument's currencies within the next 2 hours (stand aside).",
        ],
        "entry": "The close of the trigger candle: at market if price is at or better, otherwise a limit back at it.",
        "stop": "Beyond the M15 swing that formed at the end of the pullback, plus a buffer (10% of M15 ATR, at "
                "least 2x spread). Tight by design.",
        "targets": "TP1-TP3 at the next opposing levels built on H4 or higher (H4/D1/W1/MN swing levels, H4 order "
                   "blocks, previous day/week high/low) with at least the minimum R:R. If none exists, the usual "
                   "targets.",
        "confirmation": "Already confirmed by the closed trigger candle (status actionable).",
        "invalidation": "M15 close beyond the stop's swing; an H4 close beyond the last H4 swing cancels the bias.",
        "expiry": "2 hours (8 hours for swing).",
        "evidence": "Alignment improves the odds but guarantees nothing. Size positions at a fixed 1-2% risk and "
                    "judge it on its own backtest before trading it live.",
    },
    "mtf_pullback_breakdown": {
        "name": "MTF trend pullback & breakdown",
        "timeframe": "D1 + H4 bias, H1 levels, M15 trigger (price action, no indicators)",
        "summary": "Pure price action, built for CHF/JPY but works on any pair. Sell rallies into resistance (buy dips "
                   "into support) on a 15m rejection candle, or trade the retest of a level broken by a 1H close. "
                   "Counter-trend only after an H4 structure break, at half size. Stands aside at the London open, "
                   "around high-impact news, late on Friday and before central-bank decisions.",
        "requires": [
            "Bias from D1 and H4 only: the last H4 structure break (a candle close beyond the most recent swing; a wick "
            "does not count) is in the trade direction, and D1 structure agrees (lower highs and lower lows for sells, "
            "higher highs and higher lows for buys).",
            "After a flip (H4 broke against the daily trend): counter-trend trades only, at half size, with a 1H close "
            "trigger. Option: stand aside instead.",
            "Key zones marked first: broken support/resistance (role reversal), the latest H1/H4 swing highs and lows, "
            "the last Tokyo, London and New York session highs/lows, round numbers (xx.00 and xx.50) and every level the "
            "engine detects. Levels close together merge into one zone that keeps all its reasons. The 61.8% "
            "retracement of the last H1 leg is noted as confluence (optional requirement).",
            "A) Pullback: a 15m rejection candle on the last hour of candles: the wick goes into the zone AND the candle "
            "closes back outside it. A touch alone is not a trigger.",
            "B) Breakdown: a 1H close beyond a level within the last 12 H1 candles, not reclaimed since; entry on the "
            "retest from the other side, never on the breakout candle. Skipped if price ran to TP1 without a retest.",
            "Filters (stand aside): first 30 minutes of the London open (08:00-08:30 London, 09:00-09:30 Lagos in "
            "winter); within 1 hour before a high-impact release for either currency, and after it until the 1H "
            "candle containing it has closed; Friday after 17:00 Lagos. Thin Asian hours: pullbacks (fading a range "
            "edge) only, at half size. Christmas/New Year (24 Dec-1 Jan): half size. Price mid-range between zones: "
            "no trade.",
        ],
        "entry": "From the middle of the entry zone (R:R is measured there): pullback, between the rejection close and "
                 "the zone edge; breakdown, the broken level itself. Limit order at the middle, or at market if price "
                 "is already there or better.",
        "stop": "Just beyond the zone or swing that invalidates the idea (the zone's far side or the rejection wick; the "
                "breakout candle's extreme for breakdowns), plus a buffer. Not a fixed pip count. Skipped if wider than "
                "2.5x H1 ATR.",
        "targets": "The next support/resistance zones: TP1 at the first one at least 1.3R away (closes 50% and moves the "
                   "stop to break-even), TP2 at the next one at 2.5R or more (a 2.5R projection only if there is none). "
                   "This strategy's minimum R:R is 1:1.3. Auto-trading places one take-profit, chosen in its settings, or "
                   "TP2 with break-even at TP1 if you tick 'Auto-trading follows this strategy's exits' in Settings.",
        "confirmation": "Already confirmed by the closed rejection candle (pullback) or the 1H breakout close "
                        "(breakdown; the order waits at the retest).",
        "invalidation": "A close beyond the stop's zone or swing; an H4 close beyond the last H4 swing flips the bias.",
        "expiry": "2 hours (pullback), 6 hours (breakdown retest). Trades are closed by Friday 20:00 Lagos (no weekend "
                  "holds) and 1 hour before a central-bank decision for either currency.",
        "evidence": "Discretionary and not backtested on forex history here: judge it on its trade log (R per trade), "
                    "not on single trades. Risk 1-2% per trade; auto-trading halves the size after 2 losses in a row "
                    "in a day (option: stop for the day).",
    },
    "mmxm_continuation": {
        "name": "MMXM continuation",
        "timeframe": "H1 setup, M15 entry (H4/H1 or D1/H4 in Settings)",
        "summary": "Market maker model continuation: after a confirmed reversal at a key level, buy the first pullback "
                   "into the gap it left (sell the rally) when a related market disagrees there and the lower "
                   "timeframe turns sharply. Aims for the opposite side of the range.",
        "requires": [
            "Reversal (setup timeframe, last 20 candles): a candle sweeps the previous candle's low and closes back "
            "above it (mirror for sells), at a key level: an older swing low it swept, or an older fair value gap it "
            "traded into. The low has held since.",
            "Related markets at the reversal: at least 2 cracks in correlation. SMT: one market makes a new low and "
            "the other does not (counted at the swept low and on the reversal candle). PSP: the two markets close "
            "the candle in opposite directions.",
            "Expansion: price moves at least 1x ATR away and leaves a fair value gap.",
            "Pullback: the first return into that gap, no close through it, retracing no more than half of the move.",
            "Related markets at the gap: at least 1 crack in correlation (SMT fill, SMT inside the gap, or PSP), on "
            "closed candles.",
            "V-shaped turn (entry timeframe): within 8 candles of reaching the gap, a close back above the open of the "
            "last run of down candles, at least 1x ATR off the low. A slower turn counts as consolidation: no trade.",
            "The opposite side of the range (the latest swing high at least 3x ATR above the reversal low) has not "
            "been reached yet.",
            "Related markets are listed per instrument in Settings, for example EURUSD with GBPUSD, XAUUSD with "
            "XAGUSD, NAS100 with SPX500 and US30, BTCUSD with ETHUSD. No related market or no data for it: no trade.",
        ],
        "entry": "The close of the turning candle: at market if price is at or better, otherwise a limit back at it.",
        "stop": "Beyond the pullback's low (high for sells) plus a buffer (10% of entry-timeframe ATR, at least 2x "
                "spread). Option: beyond the reversal low.",
        "targets": "50% at the recent high made before the pullback, the rest at the opposite side of the range. If "
                   "the first target is under this strategy's minimum R:R (1:1.5), the whole position goes for the range.",
        "confirmation": "Already confirmed by the closed turning candle (status actionable).",
        "invalidation": "Price beyond the pullback's low (high for sells).",
        "expiry": "2 hours (4 hours for H4/H1, 8 hours for D1/H4).",
        "evidence": "Rules from 'Advanced MMXM Logic: Continuations' (Afyz, YouTube). The video gives no win rate and no "
                    "numbers for the stop, minimum R:R or a V-shape: those defaults were chosen here. Judge it on its "
                    "own backtest (docs/BACKTEST_RESULTS.md).",
    },
    "macd_trend": {
        "name": "MACD trend crossover",
        "timeframe": "H1 entry, direction from H4",
        "summary": "Trade an H1 MACD crossover in the direction of the H4 trend, only while the market is trending. "
                   "Ranging markets are skipped.",
        "requires": [
            "Trending market: H1 ADX(14) is 25 or more and volatility is normal (H1 ATR no more than 1.8x its usual "
            "level). This is the same 'trending' the Learning page shows. Ranging or highly volatile: no trade.",
            "H4 trend agrees: EMA20 above EMA50 and the close above EMA50 (mirror for sells). The overall bias is "
            "not required.",
            "The latest closed H1 candle is a MACD (12, 26, 9) crossover: the MACD line crosses above its signal line "
            "for buys, below for sells.",
            "Zero line: buys only with the MACD line above zero, sells only below it, so the crossover ends a pullback "
            "inside the trend.",
        ],
        "entry": "The close of the crossover candle: at market if price is at or better, otherwise a limit back at it.",
        "stop": "Beyond the pullback's extreme (the lowest low while MACD was below its signal line, highest high for "
                "sells) plus a buffer, and at least 1x H1 ATR from the entry. Skipped if more than 3x H1 ATR away.",
        "targets": "Same as all setups: next real opposing levels with at least the minimum R:R.",
        "confirmation": "Already confirmed by the closed crossover candle (status actionable).",
        "invalidation": "Price beyond the stop.",
        "expiry": "2 hours.",
        "evidence": "No edge shown: over 2 years of crypto, gold and EURUSD stand-in prices it lost 0.09R per trade after "
                    "costs, and over 7 weeks of forex, metals and indices it broke even (docs/BACKTEST_RESULTS.md).",
    },
}
SELF_DIRECTED_KEYS = {"h4_trend_choch", "h4_choch_quick_tp", "trend_momentum", "session_sweep_wm", "news_shock_retest",
                      "mtf_alignment", "mtf_pullback_breakdown", "mmxm_continuation", "macd_trend"}
# New built-ins start switched off, so adding one never changes your live signals by itself.
DEFAULT_OFF = {"h4_trend_choch", "h4_choch_quick_tp", "trend_momentum", "session_sweep_wm", "news_shock_retest",
               "apa", "apa_ltf", "apa_mtf", "mtf_alignment", "mtf_pullback_breakdown", "mmxm_continuation", "macd_trend"}


def builtin_enabled(key: str, toggles: dict[str, bool]) -> bool:
    return toggles.get(key, key not in DEFAULT_OFF)


# A strategy's stable id: the built-in key, or "custom:" + the custom strategy's name.
CUSTOM_PREFIX = "custom:"
# setup_type -> built-in key, for signals published before setups carried their strategy.
_SETUP_TYPE_KEYS = {"News shock retest": "news_shock_retest", "Trend pullback to demand": "zone_pullback",
                    "MTF trend pullback": "mtf_pullback_breakdown", "MTF breakdown retest": "mtf_pullback_breakdown",
                    "Trend pullback to supply": "zone_pullback", "A.P.A LTF (H1 POI, M5 entry)": "apa_ltf"}
# Deleted built-ins. Old signals and trades still carry these keys, so they keep a readable name.
RETIRED = {"bos_choch_pullback": "BOS + CHOCH pullback", "bos_choch_reverse": "BOS + CHOCH reverse",
           "index_dip": "Index dip", "gold_breakout": "Gold breakout"}


def strategy_key(setup_type: str | None, payload: dict | None = None) -> str | None:
    """Which strategy a signal came from (built-in key or custom:<name>); None if it cannot be told."""
    if payload and payload.get("strategy"):
        return payload["strategy"]
    st = setup_type or ""
    if st.startswith("Custom: "):
        return CUSTOM_PREFIX + st[len("Custom: "):]
    if st in _SETUP_TYPE_KEYS:
        return _SETUP_TYPE_KEYS[st]
    return next((k for k, v in BUILTIN.items() if v["name"] == st), None)


def strategy_label(key: str) -> str:
    if key.startswith(CUSTOM_PREFIX):
        return "Custom: " + key[len(CUSTOM_PREFIX):]
    return BUILTIN[key]["name"] if key in BUILTIN else RETIRED.get(key, key)

ENGINE_RULES = {
    "bias": "Bias is a weighted vote of MN1 (0.5), W1 (1), D1 (2) and H4 (1.5): 70% market structure, "
            "30% EMA stack. Bullish at +0.35 or more, bearish at -0.35 or less, otherwise neutral "
            "(built-in strategies take no trades when neutral, except H4 trend + M15 CHOCH, which "
            "follows the H4 trend alone).",
    "gates": [
        "Every setup has a stop-loss, and the stop must be on the correct side of the entry.",
        "TP1 must give at least the minimum R:R (default 1:2). A strategy with its own R:R (fixed R:R, fixed R "
        "multiples, or quick TP) uses that as its minimum instead.",
        "Day trading (a setting on each strategy; on by default except News Shock Retest): a stop wider than 1.5x H1 ATR "
        "is moved in to 1.5x, and take-profits are at most 2R, 3R and 4R away (3R for a single one). Both numbers can "
        "be changed.",
        "Not published if price has already moved more than 0.5R beyond a limit entry (no chasing).",
        "Rejected if the spread is more than the allowed share of the stop distance, or above the "
        "instrument's spread limit.",
        "High-impact news within 2 hours: downgraded to 'pending confirmation' (wait for the release).",
        "Data must be live and fresh: no setups from stale or delayed candles, and none for closed markets.",
    ],
    "scoring": [
        {"part": "Higher-timeframe alignment", "points": 20,
         "how": "D1 trend 8, H4 trend 7, W1 trend 5; half credit if ranging but EMA stack agrees."},
        {"part": "Market structure", "points": 15,
         "how": "Entry-timeframe trend 5, its last BOS/CHOCH in the trade direction 5, H1 trend 5."},
        {"part": "Support/resistance and liquidity", "points": 15,
         "how": "Anchored on a zone 6; liquidity sweep 4 (2 if a recent H1 sweep); clear path to TP1 5."},
        {"part": "Entry confirmation", "points": 15, "how": "Confirmed (actionable) 15, pending 6."},
        {"part": "Risk to reward", "points": 15, "how": "TP2 R:R 4+ 15, 3+ 13, 2.5+ 11, 2+ 9, 1.5+ 6, below 1.5 0."},
        {"part": "Momentum and volatility", "points": 10,
         "how": "H1 RSI in a healthy range 3, MACD histogram agrees 3, ATR 0.7-1.8x normal 4."},
        {"part": "Fundamentals and news", "points": 10,
         "how": "Currency-strength differential 4, no high-impact events 3, news alignment 3 "
                "(unknown data gets half credit, never full)."},
    ],
    "classes": "90+ Excellent, 80-89 High quality, 75-79 Qualified (minimum to publish; crypto 80), "
               "60-74 Moderate (not actionable), below 60 Avoid.",
    "publishing": "Hourly scan publishes at most 3-5 setups that pass every gate and meet the threshold. "
                  "Setups still waiting for confirmation go out as alerts only and are never auto-traded; once "
                  "confirmation prints, the confirmed setup replaces them. Otherwise: NO VALID TRADE SETUP.",
}


# ----------------------------------------------------------------- custom format
class _Cond(BaseModel):
    side: Literal["buy", "sell"] | None = Field(None, description="Apply only to buys or only to sells.")
    model_config = {"extra": "forbid"}


class TrendCond(_Cond):
    type: Literal["trend"]
    tf: TF
    is_: Literal["with", "against", "bullish", "bearish", "ranging"] = Field(alias="is")


class EmaStackCond(_Cond):
    type: Literal["ema_stack"]
    tf: TF
    is_: Literal["with", "against", "bullish", "bearish", "mixed"] = Field(alias="is")


class IndicatorCond(_Cond):
    type: Literal["indicator"]
    tf: TF
    name: Literal["rsi", "adx", "atr_ratio", "macd_hist", "rel_volume"]
    op: Literal["<", "<=", ">", ">="]
    value: float


class PriceVsEmaCond(_Cond):
    type: Literal["price_vs_ema"]
    tf: TF
    ema: Literal[20, 50, 100, 200]
    is_: Literal["with", "against", "above", "below"] = Field(alias="is")


class EventCond(_Cond):
    type: Literal["event"]
    tf: TF
    kind: Literal["BOS", "CHOCH", "SWEEP"]
    within_bars: int = Field(ge=1, le=200)
    is_: Rel = Field("with", alias="is")


class InZoneCond(_Cond):
    type: Literal["in_zone"]
    tf: TF
    zone: Literal["order_block", "fvg", "any"] = "any"
    is_: Rel = Field("with", alias="is")


class ImpulseCond(_Cond):
    type: Literal["impulse"]
    tf: TF
    min_atr: float = Field(gt=0, le=10, description="Candle range of at least this many ATRs.")
    within_bars: int = Field(ge=1, le=100)
    is_: Rel = Field("with", alias="is")


class SessionCond(_Cond):
    type: Literal["session"]
    in_: list[Literal["Sydney", "Asian", "London", "New York", "London/New York", "Off-session"]] = Field(alias="in", min_length=1)


Condition = Annotated[Union[TrendCond, EmaStackCond, IndicatorCond, PriceVsEmaCond, EventCond, InZoneCond,
                            ImpulseCond, SessionCond], Field(discriminator="type")]


class Entry(BaseModel):
    type: Literal["market", "zone", "impulse_retrace"]
    tf: TF | None = None                     # defaults to the strategy's entry timeframe
    zone: Literal["order_block", "fvg", "any"] = "any"
    max_atr_distance: float = Field(1.0, ge=0, le=5)
    min_atr: float = Field(1.5, gt=0, le=10)    # impulse_retrace: impulse candle size
    within_bars: int = Field(6, ge=1, le=100)  # impulse_retrace: how recent
    fraction: float = Field(0.5, gt=0, lt=1)   # impulse_retrace: retrace depth into the candle
    model_config = {"extra": "forbid"}


class Stop(BaseModel):
    type: Literal["atr", "swing", "zone", "impulse"]
    multiple: float = Field(1.5, gt=0, le=10)  # atr
    model_config = {"extra": "forbid"}


class Targets(BaseModel):
    """levels: TP1-3 at the next real levels. r_multiples: fixed R (TP1 is also the minimum R:R).
    fixed_rr: one take-profit at your own R:R, which is also the minimum. pips_or_level: one take-profit
    at `pips` pips or the next major (H1+) level, whichever price reaches first."""
    type: Literal["levels", "r_multiples", "fixed_rr", "pips_or_level"] = "levels"
    values: list[float] = Field(default_factory=lambda: [2.0, 3.0, 4.0])
    rr: float = Field(2.0, ge=1.0, le=20, description="fixed_rr: take-profit at this many times the risk")
    pips: float = Field(30.0, gt=0, le=100_000)
    min_rr: float = Field(1.5, ge=1.0, le=10, description="pips_or_level: skip levels nearer than this, and "
                                                         "the strategy's own minimum R:R")
    model_config = {"extra": "forbid"}

    @field_validator("values")
    @classmethod
    def _three_rising(cls, v):
        if len(v) != 3 or not (0 < v[0] < v[1] < v[2]):
            raise ValueError("give three rising R multiples, e.g. [2, 3, 4]")
        if v[0] < 1:
            raise ValueError("TP1 must be at least 1R (1:1)")
        return v


class DayTradeParams(BaseModel):
    """Settings every built-in has. On by default, except on News Shock Retest, whose own exits are tuned per pair."""
    day_trading: bool = Field(True, description="stops and take-profits sized for trades that finish within the day")
    day_stop_atr: float = Field(1.5, ge=0, le=10, description="widest stop, in H1 ATRs from the entry (0 = no limit)")
    day_target_r: float = Field(3.0, ge=0, le=20, description="furthest TP2 or single take-profit, in R (0 = no limit)")


class SweepParams(DayTradeParams):
    choch_within_bars: int = Field(16, ge=2, le=100, description="M15 CHOCH within this many candles")
    sweep_window_bars: int = Field(24, ge=2, le=200, description="sweep within this many candles before the CHOCH")
    model_config = {"extra": "forbid"}


class PullbackParams(DayTradeParams):
    zone_tfs: list[Literal["H4", "H1", "M30", "M15"]] = Field(
        default_factory=lambda: ["H4", "H1", "M30", "M15"], min_length=1,
        description="timeframes whose zones are used; the highest always ranks first")
    max_atr_distance: float = Field(1.0, ge=0, le=5, description="price within this many ATRs (of the zone's timeframe)")
    confirm_within_bars: int = Field(4, ge=1, le=100, description="the candle pattern closed within the last N M15 candles")
    zone: Literal["any", "order_block", "fvg"] = "any"
    model_config = {"extra": "forbid"}


class BreakoutParams(DayTradeParams):
    bos_within_bars: int = Field(10, ge=1, le=100, description="H1 BOS within this many candles")
    retest_max_atr: float = Field(0.6, gt=0, le=5, description="price within this many H1 ATRs beyond the level")
    confirm_within_bars: int = Field(8, ge=1, le=100, description="M15 CHOCH within this many candles")
    model_config = {"extra": "forbid"}


class H4ChochParams(DayTradeParams):
    choch_within_bars: int = Field(4, ge=1, le=50, description="M15 CHOCH on one of the last N closed candles")
    clearance_atr: float = Field(1.0, ge=0, le=10, description="no tested level within this many H4 ATRs ahead")
    min_touches: int = Field(2, ge=1, le=10, description="touches for a level to count as tested")
    level_tfs: list[Literal["H4", "D1", "W1", "MN1"]] = Field(default_factory=lambda: ["H4", "D1", "W1", "MN1"])
    model_config = {"extra": "forbid"}


class H4ChochQuickTPParams(H4ChochParams):
    tp_pips: float = Field(30.0, gt=0, le=100_000, description="fixed take-profit distance in pips")
    min_rr: float = Field(1.5, ge=1.0, le=10, description="minimum R:R for this strategy; nearer levels are skipped")


class TrendMomentumParams(DayTradeParams):
    momentum_days: int = Field(63, ge=10, le=250, description="daily close vs this many days ago")
    trend_ema: int = Field(200, ge=20, le=250, description="daily EMA the close must be beyond")
    pullback_bars: int = Field(8, ge=2, le=48, description="H1 pullback within the last N candles")
    rsi_pullback: float = Field(45.0, ge=10, le=50, description="H1 RSI dips to this (buys; 100 minus it for sells)")
    min_stop_atr: float = Field(1.0, ge=0.2, le=5, description="stop at least this many H1 ATRs from entry")
    model_config = {"extra": "forbid"}


class SessionSweepWMParams(DayTradeParams):
    sweep_within_bars: int = Field(8, ge=1, le=48, description="sweep on one of the last N M15 candles")
    zone_atr: float = Field(0.3, ge=0, le=3, description="support/resistance range around the level (x M15 ATR)")
    pattern_tfs: list[Literal["M15"]] = Field(default_factory=lambda: ["M15"], min_length=1)
    pattern_within_bars: int = Field(6, ge=1, le=48, description="neckline break on one of the last N candles")
    equal_tol_atr: float = Field(0.5, ge=0, le=3, description="second bottom/top within this many ATRs of the first")
    swing_k: int = Field(2, ge=1, le=5, description="candles each side for a swing point")
    entry: Literal["close", "retrace"] = "close"
    tp_fraction: float = Field(0.8, gt=0, le=1, description="share of the distance to the next H1+ level")
    min_rr: float = Field(1.5, ge=0.5, le=10, description="minimum R:R for this strategy")
    trend_tf: Literal["H1", "H4", "D1", "off"] = Field("H4", description="only trade with this timeframe's trend")
    skip_near_levels: bool = Field(False, description="if the next H1+ level is too close for the minimum R:R, aim for the one after it")
    model_config = {"extra": "forbid"}

    @field_validator("pattern_tfs", mode="before")
    @classmethod
    def _no_m5(cls, v):
        """M5 patterns were removed: settings saved with them now use M15."""
        return ["M15"] if isinstance(v, list) and (not v or "M5" in v) else v


class NsrPairRow(BaseModel):
    shock: float = Field(ge=0.25, le=6, description="shock candle range (x ATR of the candle before)")
    retr: float = Field(ge=0.05, le=1.0, description="pullback depth into the shock candle")
    tp1: float | None = Field(None, ge=0.25, le=20, description="TP1 override (R): 50% closes there; empty = full exit at the table TP")
    alt_shock: float | None = Field(None, ge=0.25, le=6, description="alternative preset: shock size")
    alt_retr: float | None = Field(None, ge=0.05, le=1.0, description="alternative preset: pullback depth")
    w: float | None = Field(None, ge=0, le=50, description="market reaction weight (empty = 2.0)")
    days: int | None = Field(None, ge=1, le=31, description="best entry weekdays, Mon=1 Tue=2 Wed=4 Thu=8 Fri=16 "
                                                            "added up (empty = every day)")
    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def _alt_pair(self):
        if (self.alt_shock is None) != (self.alt_retr is None):
            raise ValueError("an alternative preset needs both its shock size and its pullback depth")
        return self


class NewsShockParams(DayTradeParams):
    day_trading: bool = Field(False, description="stops and take-profits sized for trades that finish within the day "
                                                 "(off = this strategy's own exits, as in the indicator)")
    settings_mode: Literal["per_pair", "manual", "asset_class"] = Field(
        "per_pair", description="per_pair: each pair's settings from the v5 table (pairs not in it use the manual "
                                "numbers); manual: the numbers below; asset_class: the v4.1 preset per asset class")
    use_alt: bool = Field(False, description="use the alternative preset where the pair has one (e.g. CHFJPY)")
    table_tp_r: float = Field(2.5, ge=0.25, le=20, description="per-pair table: TP (R), full exit unless the pair has a TP1 override")
    breakeven: bool = Field(True, description="move the stop to entry part-way to TP2")
    be_at: float = Field(0.5, ge=0.05, le=0.95, description="break-even trigger (fraction of the way to TP2)")
    allow_long: bool = True
    allow_short: bool = True
    shock_mult: float = Field(2.0, ge=0.25, le=6, description="manual: shock candle range (x ATR of the candle before)")
    retr: float = Field(0.5, ge=0.05, le=1.0, description="manual: pullback depth into the shock candle")
    tp1_r: float = Field(1.0, ge=0.25, le=10, description="manual: TP1 (R), closes 50% and moves the stop to break-even")
    tp2_r: float = Field(2.5, ge=0.25, le=20, description="manual: TP2 (R), closes the rest")
    hold_bars: int = Field(24, ge=1, le=500, description="time stop (candles)")
    atr_len: int = Field(14, ge=2, le=100)
    body_min: float = Field(0.5, ge=0.1, le=1.0, description="shock candle body / range")
    ignore_gaps: bool = True
    gap_max: float = Field(1.0, ge=0, le=10, description="gap size that counts as a gap (x ATR)")
    arm_bars: int = Field(8, ge=1, le=100, description="candles the setup stays armed")
    sl_buf: float = Field(0.1, ge=0, le=3, description="stop buffer beyond the shock candle (x ATR)")
    min_risk: float = Field(0.5, ge=0, le=10, description="skip if the stop is closer than this (x ATR)")
    max_risk: float = Field(3.0, ge=0.1, le=20, description="skip if the stop is farther than this (x ATR)")
    bias_filter: Literal["not_against", "must_agree", "reaction", "off"] = Field(
        "not_against", description="not_against: skip if news, strength or the market reaction disagrees; must_agree: "
                                   "at least one agrees and none disagrees on balance; reaction: v5's rule, the market "
                                   "reaction score alone must reach the minimum agreement; off")
    strength_min: float = Field(10.0, ge=0, le=100, description="currency-strength gap that counts as a reading")
    use_reaction: bool = Field(True, description="use the market reaction (DXY / US10Y / VIX from MT5) in the filter")
    react_w: float = Field(2.0, ge=0, le=50, description="market reaction weight (manual and asset-class modes; "
                                                         "the per-pair table has its own)")
    z_len: int = Field(50, ge=5, le=500, description="reaction lookback (candles)")
    align_min: float = Field(0.5, ge=0, le=5, description="reaction score that counts as agreeing (+) or disagreeing (-)")
    backtest_from: str = Field("2015-01-01", pattern=r"^(\d{4}-\d{2}-\d{2})?$",
                               description="YYYY-MM-DD: ignore shocks before this date (empty = no limit)")
    use_days: bool = Field(True, description="per-pair table: only enter on the best days listed for each pair")
    day_tz: Literal["UTC", "Africa/Lagos", "Europe/London", "America/New_York"] = Field(
        "UTC", description="timezone used for weekdays")
    f_shock_min: float = Field(0.0, ge=0, le=10, description="optional: min shock size (x the shock threshold), 0 = off")
    f_score_min: float = Field(0.0, ge=0, le=5, description="optional: min market reaction score in the trade direction, 0 = off")
    f_trend: bool = Field(False, description="optional: only trade with the 200-EMA trend (H1)")
    f_hour_on: bool = Field(False, description="optional: skip entries between these UTC hours")
    f_hour_from: int = Field(22, ge=0, le=23, description="skip from hour (UTC)")
    f_hour_to: int = Field(6, ge=0, le=23, description="skip until hour (UTC)")
    skip_mon: bool = False
    skip_tue: bool = False
    skip_wed: bool = False
    skip_thu: bool = False
    skip_fri: bool = False
    pair_table: dict[str, NsrPairRow] = Field(
        default_factory=dict, description="your edits to the per-pair table: a row here replaces the script's row "
                                          "for that pair, or adds a pair the script does not list")
    model_config = {"extra": "forbid"}

    @field_validator("pair_table", mode="before")
    @classmethod
    def _pair_keys(cls, v):
        if not isinstance(v, dict):
            return v
        out = {}
        for k, row in v.items():
            key = str(k).strip().upper()
            if not key.isalnum() or not 2 <= len(key) <= 12:
                raise ValueError(f"pair table: {k!r} is not an instrument name")
            out[key] = row
        return out

    @model_validator(mode="before")
    @classmethod
    def _from_v41(cls, data):
        # Copies saved under v4.1 have auto_preset and no settings_mode: keep them behaving as before.
        if isinstance(data, dict) and "auto_preset" in data:
            data = dict(data)
            auto = data.pop("auto_preset")
            data.setdefault("settings_mode", "asset_class" if auto else "manual")
        return data

    @model_validator(mode="after")
    def _tp_order(self):
        if self.tp2_r < self.tp1_r:
            raise ValueError("TP2 must be at or beyond TP1")
        if self.backtest_from:
            from datetime import date
            date.fromisoformat(self.backtest_from)
        return self


class ApaParams(DayTradeParams):
    poi_tf: Literal["M15", "H1", "H4", "D1"] = Field("H4", description="timeframe of the point of interest")
    entry_tf: Literal["M15"] = Field("M15", description="timeframe of the change of character and entry")
    zone: Literal["any", "order_block", "fvg"] = "any"
    discount_only: bool = Field(True, description="buy only in the discount half, sell only in the premium half of the range")
    max_atr_distance: float = Field(1.0, ge=0, le=5, description="price within this many POI-timeframe ATRs of the zone")
    tap_within_bars: int = Field(24, ge=1, le=200, description="price tapped the POI within the last N M15 candles")
    choch_within_bars: int = Field(12, ge=1, le=100, description="M15 CHOCH within the last N candles, after the tap")
    require_sweep: bool = Field(False, description="also require an M15 liquidity sweep before the CHOCH")
    stop_at: Literal["tap", "poi"] = Field("tap", description="stop beyond the tap extreme or beyond the whole zone")
    model_config = {"extra": "forbid"}

    @model_validator(mode="before")
    @classmethod
    def _no_m5(cls, v):
        """M5 entries were removed: settings saved with them move to M15, with windows that last as long as before."""
        if not isinstance(v, dict) or v.get("entry_tf") != "M5":
            return v
        out = {**v, "entry_tf": "M15"}
        for k in ("tap_within_bars", "choch_within_bars"):
            if isinstance(out.get(k), int):
                out[k] = -(-out[k] // 3)
        return out



class ApaLtfParams(ApaParams):
    poi_tf: Literal["M15", "H1", "H4", "D1"] = Field("H1", description="timeframe of the point of interest")
    tap_within_bars: int = Field(12, ge=1, le=200, description="price tapped the POI within the last N entry candles")
    choch_within_bars: int = Field(4, ge=1, le=100, description="CHOCH within the last N entry candles, after the tap")



class ApaMtfParams(ApaParams):
    poi_tf: Literal["M15", "H1", "H4", "D1"] = Field("H1", description="timeframe of the point of interest")
    tap_within_bars: int = Field(16, ge=1, le=200, description="price tapped the POI within the last N entry candles")
    choch_within_bars: int = Field(8, ge=1, le=100, description="CHOCH within the last N entry candles, after the tap")


class MtfAlignmentParams(DayTradeParams):
    preset: Literal["intraday", "swing"] = Field(
        "intraday", description="timeframes: intraday H4/H1/M15, swing W1/D1/H4")
    htf_ema: int = Field(50, ge=10, le=250, description="higher-timeframe close must be beyond this EMA")
    require_ema: bool = Field(True, description="also require the higher-timeframe close beyond its EMA")
    require_pullback: bool = Field(True, description="require a middle-timeframe pullback to value (off = HTF bias + LTF trigger)")
    pullback_within_bars: int = Field(12, ge=3, le=100, description="pullback within the last N middle-timeframe candles")
    min_pullback_atr: float = Field(0.5, ge=0, le=5, description="pullback depth at least this many middle-timeframe ATRs")
    value_ema: int = Field(50, ge=5, le=250, description="middle-timeframe EMA that counts as value")
    value_atr: float = Field(0.5, ge=0, le=3, description="pullback within this many middle-timeframe ATRs of value")
    trigger: Literal["either", "choch", "engulfing"] = Field("either", description="lower-timeframe entry trigger")
    trigger_within_bars: int | None = Field(None, ge=1, le=100, description="trigger on the last N lower-timeframe candles (empty = the past hour)")
    max_extension_atr: float = Field(1.5, gt=0, le=10, description="entry at most this many middle-timeframe ATRs from the pullback extreme")
    targets: Literal["htf_levels", "all_levels"] = Field("htf_levels", description="aim at higher-timeframe levels or all levels")
    news_blackout: bool = Field(True, description="stand aside when high-impact news is due within 2 hours")
    model_config = {"extra": "forbid"}

    @field_validator("preset", mode="before")
    @classmethod
    def _no_scalp(cls, v):
        """The scalp preset (H1/M15/M5) was removed: settings saved with it use intraday, whose entry is on M15."""
        return "intraday" if v == "scalp" else v


class PullbackBreakdownParams(DayTradeParams):
    setups: Literal["both", "pullback", "breakdown"] = Field("both", description="which entry setups to take")
    require_d1: bool = Field(True, description="stand aside while D1 structure is ranging (off = H4 bias alone)")
    counter_trend: bool = Field(True, description="after an H4 flip against D1: trade it at half size (off = stand aside)")
    zone_atr: float = Field(0.15, gt=0, le=2, description="zone half-width around a level (x H1 ATR)")
    round_step_pips: float = Field(50.0, ge=0, le=100_000, description="round-number step in pips (50 = xx.00 and xx.50; 0 = off)")
    trigger_within_bars: int = Field(4, ge=1, le=48, description="rejection candle on the last N trigger candles")
    break_within_bars: int = Field(12, ge=1, le=100, description="1H breakout close within the last N H1 candles")
    max_stop_atr: float = Field(2.5, gt=0, le=10, description="skip if the stop is farther than this (x H1 ATR)")
    tp1_min_rr: float = Field(1.3, ge=0.5, le=10, description="TP1 at the next level at least this many R away")
    tp2_min_rr: float = Field(2.5, ge=1, le=20, description="TP2 at the next level at least this many R away")
    tp1_close: float = Field(0.5, gt=0, lt=1, description="share closed at TP1 (the stop then moves to break-even)")
    require_fib: bool = Field(False, description="require the 61.8% retracement inside the pullback zone")
    skip_london_open: bool = Field(True, description="stand aside in the first 30 minutes of the London open")
    asian_hours: Literal["half_size", "skip", "allow"] = Field("half_size", description="thin Asian hours")
    news_minutes: int = Field(60, ge=0, le=600, description="stand aside this long before high-impact news (0 = off)")
    cb_flat: bool = Field(True, description="be flat 1 hour before a central-bank decision")
    friday_cutoff: bool = Field(True, description="no entries after 17:00 Lagos on Friday, flat by 20:00")
    holiday: Literal["half_size", "skip", "off"] = Field("half_size", description="Christmas/New Year weeks")
    loss_streak: Literal["half_size", "stop", "off"] = Field("half_size", description="after losses in a row today")
    loss_streak_n: int = Field(2, ge=1, le=10, description="losses in a row that count")
    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def _tp_order(self):
        if self.tp2_min_rr < self.tp1_min_rr:
            raise ValueError("TP2's R:R must be at or beyond TP1's")
        return self


class MmxmParams(DayTradeParams):
    preset: Literal["swing", "intraday", "scalp"] = Field(
        "scalp", description="timeframes (setup/entry): scalp H1/M15, intraday H4/H1, swing D1/H4")
    reversal_within_bars: int = Field(20, ge=3, le=60, description="reversal within the last N setup candles")
    require_sweep: bool = Field(False, description="the reversal must sweep an older swing (off = an older gap also counts)")
    reversal_cic: int = Field(2, ge=0, le=3, description="cracks in correlation needed at the reversal")
    continuation_cic: int = Field(1, ge=0, le=3, description="cracks in correlation needed at the gap")
    allow_psp_alone: bool = Field(True, description="accept a PSP as the only signal at the gap (the video's weakest kind)")
    min_expansion_atr: float = Field(1.0, ge=0, le=10, description="move away from the reversal (x setup ATR)")
    max_pullback: float = Field(0.5, gt=0, lt=1, description="deepest pullback allowed (share of the move)")
    v_max_bars: int = Field(8, ge=1, le=48, description="turn within N entry candles of reaching the gap")
    displacement_atr: float = Field(1.0, ge=0, le=10, description="turning move off the low (x entry ATR)")
    require_entry_gap: bool = Field(False, description="the turn must also leave an entry-timeframe gap")
    stop_at: Literal["pullback", "reversal"] = Field("pullback", description="stop beyond the pullback or the reversal extreme")
    stop_buffer_atr: float = Field(0.1, ge=0, le=5, description="stop buffer (x entry ATR)")
    targets: Literal["both", "internal", "range"] = Field("both", description="recent high then range, or only one of them")
    tp1_close: float = Field(0.5, gt=0, lt=1, description="share closed at the first target")
    min_rr: float = Field(1.5, ge=0.5, le=10, description="minimum R:R for this strategy")
    min_range_atr: float = Field(3.0, ge=0, le=20, description="the range must be at least this tall (x setup ATR)")
    peers: dict[str, str] = Field(default_factory=dict, description="your edits to the related markets, e.g. "
                                  "{'EURUSD': 'GBPUSD, -USDCHF'}; a minus sign marks a market that moves the opposite way")
    model_config = {"extra": "forbid"}

    @field_validator("peers")
    @classmethod
    def _peers(cls, v):
        from .mmxm import parse_peers
        from ..instruments import INSTRUMENTS
        out = {}
        for sym, text in v.items():
            key = sym.strip().upper()
            pairs = parse_peers(text)
            bad = [s for s in [key] + [s for s, _ in pairs] if s not in INSTRUMENTS]
            if bad:
                raise ValueError(f"related markets: unknown instruments {', '.join(bad)}")
            if key in [s for s, _ in pairs]:
                raise ValueError(f"related markets: {key} cannot be compared with itself")
            if len(pairs) > 3:
                raise ValueError(f"related markets: at most 3 for {key}")
            out[key] = ", ".join(("-" if inv else "") + s for s, inv in pairs)
        return out


class MacdTrendParams(DayTradeParams):
    fast: int = Field(12, ge=2, le=100, description="MACD fast EMA (H1 candles)")
    slow: int = Field(26, ge=3, le=200, description="MACD slow EMA (H1 candles)")
    signal: int = Field(9, ge=2, le=50, description="MACD signal line (H1 candles)")
    zero_line: bool = Field(True, description="buys only with MACD above zero, sells only below it")
    cross_within_bars: int = Field(1, ge=1, le=12, description="crossover on one of the last N closed H1 candles")
    adx_min: float = Field(25.0, ge=15, le=60, description="H1 ADX at least this: the market is trending, not ranging")
    skip_high_volatility: bool = Field(True, description="also skip markets with H1 ATR above 1.8x its usual level")
    trend_tf: Literal["H1", "H4", "D1", "off"] = Field("H4", description="this timeframe's EMA trend must agree")
    min_stop_atr: float = Field(1.0, ge=0.2, le=5, description="stop at least this many H1 ATRs from entry")
    max_stop_atr: float = Field(3.0, ge=0.5, le=10, description="skip if the stop is farther than this many H1 ATRs")
    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def _ordered(self):
        if self.fast >= self.slow:
            raise ValueError("the MACD fast EMA must be shorter than the slow EMA")
        if self.min_stop_atr > self.max_stop_atr:
            raise ValueError("the smallest stop cannot be larger than the largest stop")
        return self


BASE_PARAMS = {"sweep_mss": SweepParams, "zone_pullback": PullbackParams, "breakout_retest": BreakoutParams,
               "h4_trend_choch": H4ChochParams, "h4_choch_quick_tp": H4ChochQuickTPParams,
               "trend_momentum": TrendMomentumParams, "session_sweep_wm": SessionSweepWMParams,
               "news_shock_retest": NewsShockParams, "apa": ApaParams, "apa_ltf": ApaLtfParams, "apa_mtf": ApaMtfParams,
               "mtf_alignment": MtfAlignmentParams, "mtf_pullback_breakdown": PullbackBreakdownParams,
               "mmxm_continuation": MmxmParams, "macd_trend": MacdTrendParams}
BASE_EXPIRY = {"sweep_mss": 4, "zone_pullback": 12, "breakout_retest": 12, "h4_trend_choch": 2, "h4_choch_quick_tp": 2,
               "trend_momentum": 3, "session_sweep_wm": 2,
               "news_shock_retest": 1, "apa": 6, "apa_ltf": 2, "apa_mtf": 3, "mtf_alignment": 2,
               "mtf_pullback_breakdown": 4, "mmxm_continuation": 2, "macd_trend": 2}


def day_limits(key: str, params: dict | None) -> tuple[float, float]:
    """(widest stop in H1 ATRs, furthest main take-profit in R) of a built-in with these settings; 0 = no limit."""
    p = {**{k: BASE_PARAMS[key].model_fields[k].default for k in DayTradeParams.model_fields}, **(params or {})}
    return (p["day_stop_atr"], p["day_target_r"]) if p["day_trading"] else (0.0, 0.0)


class Offsets(BaseModel):
    """Pip adjustments, e.g. to allow for the spread. Positive values:
    entry: placed earlier (BUY higher / SELL lower), so a limit fills even with the spread;
    stop: wider (BUY lower / SELL higher), so the spread alone does not stop you out;
    take-profit: closer (BUY lower / SELL higher), so it fills before the level."""
    entry_pips: float = Field(0, ge=-500, le=500)
    stop_pips: float = Field(0, ge=-500, le=500)
    tp_pips: float = Field(0, ge=-500, le=500)
    model_config = {"extra": "forbid"}


class CustomStrategy(BaseModel):
    name: str = Field(min_length=3, max_length=60)
    description: str = Field("", max_length=1000)
    symbols: list[str] = Field(default_factory=list, description="Empty = every instrument.")
    direction: Literal["with_bias", "both", "buy", "sell"] = "with_bias"
    best_sessions_only: bool = Field(False, description="Trade each instrument only in its best sessions.")
    entry_timeframe: TF = "H1"
    base: Literal["sweep_mss", "zone_pullback", "breakout_retest", "h4_trend_choch", "h4_choch_quick_tp",
                  "trend_momentum", "session_sweep_wm", "news_shock_retest", "apa", "apa_ltf", "apa_mtf",
                  "mtf_alignment", "mtf_pullback_breakdown", "mmxm_continuation", "macd_trend"] | None = Field(
        None, description="Copy of a built-in: its own entry, stop and confirmation logic, with base_params.")
    base_params: dict = Field(default_factory=dict)
    conditions: list[Condition] = Field(default_factory=list, max_length=20)
    entry: Entry | None = None
    stop: Stop | None = None
    targets: Targets = Field(default_factory=Targets)
    offsets: Offsets = Field(default_factory=Offsets)
    day_sizes: DayTradeParams | None = Field(None, description="Day-trading stop and target limits for a strategy built from "
                                                               "conditions; a copy of a built-in has them in base_params.")
    expiry_hours: int = Field(12, ge=1, le=120)
    follow_exits: bool = Field(False, description="Auto-trading uses this strategy's own take-profit, break-even "
                                                  "and time stop instead of the auto-trading settings.")
    model_config = {"extra": "forbid", "populate_by_name": True}

    @field_validator("symbols")
    @classmethod
    def _known_symbols(cls, v):
        from ..instruments import INSTRUMENTS
        out = [s.strip().upper() for s in v if s.strip()]
        bad = [s for s in out if s not in INSTRUMENTS]
        if bad:
            raise ValueError(f"unknown instruments: {', '.join(bad)}")
        return out

    @model_validator(mode="after")
    def _consistent(self):
        if self.base:
            self.base_params = BASE_PARAMS[self.base].model_validate(self.base_params).model_dump()
            self.day_sizes = None
            self.entry = self.stop = None        # the built-in places entry and stop itself
            return self
        if self.base_params:
            raise ValueError("base_params needs base")
        if not self.conditions:
            raise ValueError("conditions: add at least one condition")
        if self.entry is None or self.stop is None:
            raise ValueError("entry and stop are required")
        if self.stop.type == "zone" and self.entry.type != "zone":
            raise ValueError("stop type 'zone' needs entry type 'zone'")
        if self.stop.type == "impulse" and self.entry.type != "impulse_retrace":
            raise ValueError("stop type 'impulse' needs entry type 'impulse_retrace'")
        return self

    def notes(self) -> list[str]:
        used = {c.tf for c in self.conditions if hasattr(c, "tf")} | {self.entry_timeframe}
        if self.entry is not None:
            used.add(self.entry.tf or self.entry_timeframe)
        missing = sorted(used - set(BACKTEST_TIMEFRAMES))
        return [f"Backtests have no {', '.join(missing)} candles: conditions on them never pass in a backtest."] \
            if missing else []


EXAMPLE = {
    "name": "H1 EMA pullback with M15 CHOCH",
    "description": "Trade with the daily trend after a pullback to the H1 50 EMA, once M15 shifts back.",
    "symbols": [],
    "direction": "with_bias",
    "entry_timeframe": "M15",
    "conditions": [
        {"type": "trend", "tf": "D1", "is": "with"},
        {"type": "ema_stack", "tf": "H4", "is": "with"},
        {"type": "indicator", "tf": "H1", "name": "rsi", "op": "<", "value": 50, "side": "buy"},
        {"type": "indicator", "tf": "H1", "name": "rsi", "op": ">", "value": 50, "side": "sell"},
        {"type": "event", "tf": "M15", "kind": "CHOCH", "within_bars": 6, "is": "with"},
        {"type": "session", "in": ["London", "New York", "London/New York"]},
    ],
    "entry": {"type": "market"},
    "stop": {"type": "swing"},
    "targets": {"type": "levels"},
    "expiry_hours": 4,
}


# ----------------------------------------------------------------- evaluation
def _want(direction: str) -> str:
    return "bullish" if direction == "BUY" else "bearish"


def _rel(is_: str, direction: str) -> str:
    w = _want(direction)
    if is_ == "with":
        return w
    if is_ == "against":
        return "bearish" if w == "bullish" else "bullish"
    return is_


def _impulse(frames, ctx, tf: str, min_atr: float, within: int, d: str):
    df = frames.get(tf)
    a = ctx.mtf.indicators.get(tf, {}).get("atr")
    if df is None or not a or len(df) < within:
        return None
    tail = df.tail(within)
    for i in range(len(tail) - 1, -1, -1):
        row = tail.iloc[i]
        rng = float(row["high"] - row["low"])
        up = row["close"] > row["open"]
        if rng >= min_atr * a and (up if d == "bullish" else not up):
            return tail.index[i], float(row["high"]), float(row["low"]), rng
    return None


def _zones(ctx, tf: str, kind: str, d: str):
    st = ctx.mtf.structures.get(tf)
    if st is None:
        return []
    pool = (st.order_blocks if kind in ("order_block", "any") else []) + (st.fvgs if kind in ("fvg", "any") else [])
    return [z for z in pool if not z.mitigated and z.kind.startswith(d)]


def check(cond, ctx, frames, direction: str) -> tuple[bool, str]:
    """Evaluate one condition. Returns (passed, human-readable line)."""
    from .setups import _recent
    if cond.side and cond.side.upper() != direction:
        return True, ""
    t = cond.type
    if t == "session":
        lab = ctx.session_label
        ok = any(s == lab or (s != "Off-session" and s in lab) for s in cond.in_)
        return ok, f"Session {lab}"
    tf = cond.tf
    if t == "trend":
        v = ctx.mtf.views.get(tf)
        want = _rel(cond.is_, direction)
        return bool(v and v.trend == want), f"{tf} structure {v.trend if v else 'n/a'}"
    if t == "ema_stack":
        v = ctx.mtf.views.get(tf)
        want = _rel(cond.is_, direction)
        return bool(v and v.ema_stack == want), f"{tf} EMA stack {v.ema_stack if v else 'n/a'}"
    if t == "indicator":
        x = ctx.mtf.indicators.get(tf, {}).get(cond.name)
        if x is None:
            return False, f"{tf} {cond.name} unavailable"
        ok = {"<": x < cond.value, "<=": x <= cond.value, ">": x > cond.value, ">=": x >= cond.value}[cond.op]
        return ok, f"{tf} {cond.name.upper()} {x:.4g} {cond.op} {cond.value:g}"
    if t == "price_vs_ema":
        ind = ctx.mtf.indicators.get(tf, {})
        e, c = ind.get(f"ema{cond.ema}"), ind.get("close")
        if e is None or c is None:
            return False, f"{tf} EMA{cond.ema} unavailable"
        want = {"with": "above" if direction == "BUY" else "below",
                "against": "below" if direction == "BUY" else "above"}.get(cond.is_, cond.is_)
        ok = c > e if want == "above" else c < e
        return ok, f"{tf} close {c:.5g} {'above' if c > e else 'below'} EMA{cond.ema} {e:.5g}"
    if t == "event":
        st, df = ctx.mtf.structures.get(tf), frames.get(tf)
        if st is None or df is None:
            return False, f"{tf} structure unavailable"
        ev = _recent(st, cond.kind, _rel(cond.is_, direction), len(df), cond.within_bars)
        return bool(ev), (f"{tf} {ev.direction} {cond.kind} at {ev.level:.5g} ({ev.time[:16]} UTC)" if ev
                          else f"No {tf} {cond.kind} in the last {cond.within_bars} candles")
    if t == "in_zone":
        p = ctx.price
        zs = [z for z in _zones(ctx, tf, cond.zone, _rel(cond.is_, direction)) if z.bottom <= p <= z.top]
        return bool(zs), (f"Price inside {tf} zone {zs[-1].bottom:.5g}-{zs[-1].top:.5g}" if zs
                          else f"Price not inside a {tf} zone")
    if t == "impulse":
        imp = _impulse(frames, ctx, tf, cond.min_atr, cond.within_bars, _rel(cond.is_, direction))
        return bool(imp), (f"{tf} impulse candle {imp[0].isoformat()[:16]} UTC, range {imp[3]:.5g}" if imp
                           else f"No {tf} impulse candle of {cond.min_atr:g}x ATR in {cond.within_bars} candles")
    return False, f"unknown condition {t}"


def directions(strat: CustomStrategy, bias: str) -> list[str]:
    if strat.direction == "buy":
        return ["BUY"]
    if strat.direction == "sell":
        return ["SELL"]
    if strat.direction == "both":
        return ["BUY", "SELL"]
    return [] if bias == "neutral" else ["BUY" if bias == "bullish" else "SELL"]


def build(strat: CustomStrategy, ctx, direction: str, frames, best: list[str] | None = None):
    """Return a Setup if every condition passes and entry/stop can be placed from real structure.

    best: the instrument's best sessions (used when the strategy has best_sessions_only)."""
    from . import sessions
    from .setups import Setup, _buffer
    if strat.symbols and ctx.inst.symbol not in strat.symbols:
        return None
    lines = []
    if strat.best_sessions_only:
        best = best or sessions.default_best_sessions(ctx.inst)
        if not sessions.in_best_session(best, ctx.now):
            return None
        lines.append(f"In {ctx.inst.symbol}'s best session ({', '.join(best)})")
    for c in strat.conditions:
        ok, line = check(c, ctx, frames, direction)
        if not ok:
            return None
        if line:
            lines.append(line)
    if strat.base:
        return _from_base(strat, ctx, direction, frames, lines)
    d = _want(direction)
    sign = 1 if direction == "BUY" else -1
    etf = strat.entry.tf or strat.entry_timeframe
    atr = ctx.mtf.indicators.get(etf, {}).get("atr")
    if not atr:
        return None
    buf = _buffer(ctx, etf)
    zone, imp, order = None, None, "limit"
    if strat.entry.type == "market":
        entry, order = ctx.price, "market"
        ezone = (ctx.price, ctx.price)
    elif strat.entry.type == "zone":
        zs = _zones(ctx, etf, strat.entry.zone, d)
        if direction == "BUY":
            zs = [z for z in zs if z.bottom <= ctx.price and ctx.price - z.top <= strat.entry.max_atr_distance * atr]
            zs.sort(key=lambda z: ctx.price - z.top)
        else:
            zs = [z for z in zs if z.top >= ctx.price and z.bottom - ctx.price <= strat.entry.max_atr_distance * atr]
            zs.sort(key=lambda z: z.bottom - ctx.price)
        if not zs:
            return None
        zone = zs[0]
        ezone = (zone.bottom, zone.top)
        if zone.bottom <= ctx.price <= zone.top:
            entry, order = ctx.price, "market"
        else:
            entry = zone.top if direction == "BUY" else zone.bottom
        lines.append(f"Entry at {etf} {'order block' if 'ob' in zone.kind else 'FVG'} {zone.bottom:.5g}-{zone.top:.5g}")
    else:
        imp = _impulse(frames, ctx, etf, strat.entry.min_atr, strat.entry.within_bars, d)
        if not imp:
            return None
        _, hi, lo, rng = imp
        entry = hi - strat.entry.fraction * rng if direction == "BUY" else lo + strat.entry.fraction * rng
        if (ctx.price - entry) * sign <= 0:      # already at or through the retrace level
            entry, order = ctx.price, "market"
        ezone = (min(entry, ctx.price), max(entry, ctx.price))
        lines.append(f"Entry on a {strat.entry.fraction:.0%} retrace of the {etf} impulse candle ({lo:.5g}-{hi:.5g})")

    st = strat.stop
    if st.type == "atr":
        stop = entry - sign * st.multiple * atr
        stop_txt = f"{st.multiple:g}x {etf} ATR from entry"
    elif st.type == "zone" and zone is not None:
        stop = zone.bottom - buf if direction == "BUY" else zone.top + buf
        stop_txt = "beyond the entry zone"
    elif st.type == "impulse" and imp is not None:
        stop = imp[2] - buf if direction == "BUY" else imp[1] + buf
        stop_txt = "beyond the impulse candle"
    else:
        s = ctx.mtf.structures.get(etf)
        kind = "low" if direction == "BUY" else "high"
        sw = [x for x in (s.swings if s else []) if x.kind == kind and (entry - x.price) * sign > 0]
        if not sw:
            return None
        stop = sw[-1].price - sign * buf
        stop_txt = f"beyond the last {etf} swing {kind} {sw[-1].price:.5g}"

    exp = ctx.now + timedelta(hours=strat.expiry_hours)
    s = Setup(
        ctx.inst.symbol, direction, f"Custom: {strat.name}", order, "actionable",
        entry, ezone, stop, [], [], etf, ctx.price,
        technical=lines,
        confirmation="All strategy conditions are met on closed candles.",
        invalidation=f"Stop {stop_txt}: {stop:.5g}.",
        expiry=exp,
    )
    return _finish(strat, ctx, s)


def _from_base(strat: CustomStrategy, ctx, direction: str, frames, lines: list[str]):
    """A copy of a built-in: run the built-in builder with this strategy's parameters."""
    from .setups import BUILDERS
    if ctx.mtf.bias == "neutral" and strat.direction == "with_bias":
        return None
    s = BUILDERS[strat.base](ctx, direction, frames, strat.base_params)
    if s is None:
        return None
    s.setup_type = f"Custom: {strat.name}"
    s.technical = lines + s.technical
    s.expiry = ctx.now + timedelta(hours=strat.expiry_hours)
    if s.close_by is not None and s.expiry > s.close_by:
        s.expiry = s.close_by            # never outlive the built-in's own close time (e.g. Friday flat)
    return _finish(strat, ctx, s)


def _finish(strat: CustomStrategy, ctx, s):
    """Apply the day-trading stop, then pip offsets, then fixed-R targets (from the adjusted entry and stop)."""
    from .setups import limit_stop
    limit_stop(ctx, s, custom_day_limits(strat)[0])
    sign = 1 if s.direction == "BUY" else -1
    pip = ctx.inst.pip_size
    o = strat.offsets
    if o.entry_pips:
        s.entry = round(s.entry + sign * o.entry_pips * pip, 10)
    if o.stop_pips:
        s.stop = round(s.stop - sign * o.stop_pips * pip, 10)
    if o.tp_pips:
        s.tp_offset = o.tp_pips * pip
    if o.entry_pips or o.stop_pips or o.tp_pips:
        s.technical.append(f"Offsets applied: entry {o.entry_pips:+g}, stop {o.stop_pips:+g}, "
                           f"take-profit {o.tp_pips:+g} pips (pip = {pip:g})")
    t = strat.targets
    risk = abs(s.entry - s.stop)
    if t.type != "levels":
        s.tp_weights = None            # your own targets close in thirds as usual
    if t.type == "r_multiples":
        s.targets = [round(s.entry + sign * m * risk, 10) for m in t.values]
        s.target_sources = [f"Fixed {m:g}R (strategy rule)" for m in t.values]
        s.min_rr = t.values[0]           # you chose TP1's R:R, so it is this strategy's minimum
    elif t.type == "fixed_rr":
        tp = round(s.entry + sign * t.rr * risk, 10)
        s.targets = [tp, tp, tp]
        s.min_rr = t.rr
        s.target_sources = [f"Fixed 1:{t.rr:g} (your R:R)", "Same as TP1 (single target)", "Same as TP1 (single target)"]
    elif t.type == "pips_or_level":
        from .setups import pips_or_level_target
        tp, src = pips_or_level_target(ctx, s.direction, s.entry, s.stop, t.pips, t.min_rr)
        s.targets = [tp, tp, tp]
        s.min_rr = t.min_rr
        s.target_sources = [src, "Same as TP1 (single target)", "Same as TP1 (single target)"]
    if s.min_rr is not None and s.tp_offset and risk:
        # A take-profit pip offset deliberately trims the target; it must not then fail the strategy's own R:R.
        s.min_rr = round(max(0.0, s.min_rr - s.tp_offset / risk), 2)
    return s


def custom_day_limits(strat: CustomStrategy) -> tuple[float, float]:
    """day_limits() of one of your own strategies: a copy has them in base_params, the others in day_sizes."""
    if strat.base:
        return day_limits(strat.base, strat.base_params)
    d = strat.day_sizes
    return (d.day_stop_atr, d.day_target_r) if d is not None and d.day_trading else (0.0, 0.0)


def duplicate_builtin(key: str, name: str, settings: dict | None = None) -> dict:
    """A custom-strategy definition that behaves exactly like the built-in, ready to edit.

    settings: your edits to the built-in ({"params": ..., "follow_exits": ...}); the copy starts from them."""
    settings = settings or {}
    return CustomStrategy.model_validate({
        "name": name, "description": f"Copy of the built-in '{BUILTIN[key]['name']}'. {BUILTIN[key]['summary']}",
        # A self-directed built-in picks its own side, so its copy offers both and lets the rules decide.
        "direction": "both" if key in SELF_DIRECTED_KEYS else "with_bias",
        "entry_timeframe": "M15" if key in ("sweep_mss", "h4_trend_choch", "h4_choch_quick_tp", "session_sweep_wm",
                                             "mtf_alignment", "mtf_pullback_breakdown", "mmxm_continuation") else "H1",
        "base": key, "base_params": settings.get("params") or BASE_PARAMS[key]().model_dump(), "conditions": [],
        "targets": {"type": "levels"}, "expiry_hours": BASE_EXPIRY[key],
        "follow_exits": bool(settings.get("follow_exits")),
    }).model_dump(by_alias=True)


# ----------------------------------------------------------------- active set
@dataclass
class StrategySet:
    builtins: list[str] = field(default_factory=lambda: [k for k in BUILTIN if k not in DEFAULT_OFF])
    custom: list[CustomStrategy] = field(default_factory=list)
    best_sessions: dict[str, list[str]] = field(default_factory=dict)   # your edits; others use the default
    builtin_params: dict[str, dict] = field(default_factory=dict)     # your edits to built-ins' settings
    follow_exits: list[str] = field(default_factory=list)             # built-ins whose own exits auto-trading uses

    def best_for(self, inst) -> list[str]:
        from . import sessions
        return self.best_sessions.get(inst.symbol) or sessions.default_best_sessions(inst)

    def to_config(self) -> dict:
        return {"builtins": list(self.builtins), "custom": [c.model_dump(by_alias=True) for c in self.custom],
                "best_sessions": dict(self.best_sessions), "builtin_params": dict(self.builtin_params),
                "follow_exits": list(self.follow_exits)}

    @classmethod
    def from_config(cls, cfg: dict | None) -> "StrategySet":
        if not cfg:
            return cls()
        return cls(list(cfg.get("builtins", [])), [CustomStrategy.model_validate(c) for c in cfg.get("custom", [])],
                   dict(cfg.get("best_sessions", {})), dict(cfg.get("builtin_params", {})),
                   list(cfg.get("follow_exits", [])))

    @property
    def needs_neutral_bias(self) -> bool:
        """True if some strategy can trade when the bias is neutral."""
        return any(c.direction != "with_bias" for c in self.custom) or bool(SELF_DIRECTED_KEYS & set(self.builtins))


def load_active(session_factory) -> StrategySet:
    """Enabled built-ins and custom strategies, read fresh (API and worker are separate processes)."""
    from sqlalchemy import select
    from ..db.models import CustomStrategyRow, StrategyToggle
    best = load_best_sessions(session_factory)
    with session_factory() as db:
        toggles = {t.key: t.enabled for t in db.scalars(select(StrategyToggle)).all()}
        rows = db.scalars(select(CustomStrategyRow).where(CustomStrategyRow.enabled.is_(True))).all()
    custom = []
    for r in rows:
        try:
            custom.append(CustomStrategy.model_validate(r.definition))
        except Exception:  # an invalid stored definition is skipped, never half-applied
            continue
    edits = load_builtin_settings(session_factory)
    return StrategySet([k for k in BUILTIN if builtin_enabled(k, toggles)], custom, best,
                       {k: v["params"] for k, v in edits.items()},
                       [k for k, v in edits.items() if v["follow_exits"]])


def builtin_settings(key: str, row=None) -> dict:
    """A built-in's settings: your edits over its defaults. row: the stored BuiltinSettings, if any.
    A stored edit that no longer validates (e.g. after a code change) falls back to the defaults."""
    defaults = BASE_PARAMS[key]().model_dump()
    if row is None:
        return {"params": defaults, "follow_exits": False, "edited": False}
    try:
        params = BASE_PARAMS[key].model_validate({**defaults, **(row.params or {})}).model_dump()
    except Exception:
        params = defaults
    return {"params": params, "follow_exits": bool(row.follow_exits),
            "edited": params != defaults or bool(row.follow_exits)}


def load_builtin_settings(session_factory) -> dict[str, dict]:
    """Your edited built-ins only: {key: {"params", "follow_exits", "edited"}}."""
    from sqlalchemy import select
    from ..db.models import BuiltinSettings
    with session_factory() as db:
        rows = db.scalars(select(BuiltinSettings)).all()
        out = {r.key: builtin_settings(r.key, r) for r in rows if r.key in BASE_PARAMS}
        db.commit()
    return {k: v for k, v in out.items() if v["edited"]}


def load_best_sessions(session_factory) -> dict[str, list[str]]:
    """Your edited best-session lists, by symbol."""
    from sqlalchemy import select
    from ..db.models import BestSessionOverride
    with session_factory() as db:
        return {r.symbol: list(r.sessions) for r in db.scalars(select(BestSessionOverride)).all()}
