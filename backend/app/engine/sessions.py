"""Trading session intelligence, DST-aware.

Sessions are defined in the local time of their financial centre, so daylight
saving shifts are handled by the tz database, then converted to WAT for display.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from ..instruments import BASE_METALS, Category, Instrument

WAT = ZoneInfo("Africa/Lagos")
NY = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class SessionDef:
    name: str
    tz: str
    start: time
    end: time


SESSIONS = [
    SessionDef("Sydney", "Australia/Sydney", time(7, 0), time(16, 0)),
    SessionDef("Asian", "Asia/Tokyo", time(9, 0), time(18, 0)),
    SessionDef("London", "Europe/London", time(8, 0), time(17, 0)),
    SessionDef("New York", "America/New_York", time(8, 0), time(17, 0)),
]

# Currencies/assets most liquid in each session (used for session suitability).
SESSION_AFFINITY = {
    "Sydney": {"AUD", "NZD"},
    "Asian": {"JPY", "AUD", "NZD", "CNH", "SGD", "HKD", "THB", "INR", "JPN225"},
    "London": {"EUR", "GBP", "CHF", "NOK", "SEK", "PLN", "HUF", "ZAR", "TRY", "XAU", "XAG", "GER40", "UK100", "ILS",
               "USOIL", "UKOIL", "XPT", "XPD", "XCU", "XAL", "XNI", "XPB", "XZN"},
    "New York": {"USD", "CAD", "MXN", "XAU", "XAG", "NAS100", "US30", "SPX500",
                 "USOIL", "UKOIL", "XNG", "XPT", "XPD", "XCU"},
}


def _window(sd: SessionDef, now: datetime) -> tuple[datetime, datetime]:
    tz = ZoneInfo(sd.tz)
    local = now.astimezone(tz)
    start = datetime.combine(local.date(), sd.start, tz)
    end = datetime.combine(local.date(), sd.end, tz)
    return start, end


def fx_market_open(now: datetime) -> bool:
    """Spot FX trades from Sunday 17:00 to Friday 17:00 New York time."""
    ny = now.astimezone(NY)
    wd, t = ny.weekday(), ny.time()  # Mon=0 .. Sun=6
    if wd == 5:
        return False
    if wd == 4 and t >= time(17, 0):
        return False
    if wd == 6 and t < time(17, 0):
        return False
    return True


def market_open(inst: Instrument, now: datetime) -> bool:
    if inst.trades_24_7:
        return True
    if not fx_market_open(now):
        return False
    ny_t = now.astimezone(NY).time()
    # Base metals: LME electronic trading, 01:00-19:00 London, Monday to Friday.
    if inst.symbol in BASE_METALS:
        ldn = now.astimezone(ZoneInfo("Europe/London"))
        return ldn.weekday() < 5 and time(1, 0) <= ldn.time() < time(19, 0)
    # Metals, commodities and index CFDs pause for the daily 17:00-18:00 NY maintenance break.
    if inst.category in (Category.METAL, Category.COMMODITY, Category.INDEX) and time(17, 0) <= ny_t < time(18, 0):
        return False
    return True


def active_sessions(now: datetime) -> list[str]:
    if not fx_market_open(now):
        return []
    out = []
    for sd in SESSIONS:
        s, e = _window(sd, now)
        if s.weekday() < 5 and s <= now.astimezone(s.tzinfo) < e:
            out.append(sd.name)
    if "London" in out and "New York" in out:
        out.append("London/New York overlap")
    return out


def session_label(now: datetime) -> str:
    act = active_sessions(now)
    if "London/New York overlap" in act:
        return "London/New York"
    return " + ".join(act) if act else "Off-session"


def schedule_wat(now: datetime) -> list[dict]:
    """Today's session windows expressed in WAT, for the dashboard."""
    rows = []
    for sd in SESSIONS:
        s, e = _window(sd, now)
        rows.append({"session": sd.name, "start_wat": s.astimezone(WAT).strftime("%H:%M"),
                     "end_wat": e.astimezone(WAT).strftime("%H:%M")})
    return rows


def suitability(inst: Instrument, now: datetime) -> dict:
    """How suitable the current session is for this instrument (0-1) and its best session."""
    act = set(active_sessions(now))
    assets = {inst.base, inst.quote}
    best = [s for s, aff in SESSION_AFFINITY.items() if assets & aff] or ["London"]
    if inst.trades_24_7:
        # Crypto liquidity peaks during London/NY but trades around the clock.
        score = 1.0 if act & {"London", "New York"} else 0.6
        return {"score": score, "best_sessions": ["London", "New York"], "active": sorted(act)}
    if not act:
        return {"score": 0.0, "best_sessions": best, "active": []}
    overlap = len(act & set(best))
    score = 1.0 if overlap else 0.4
    if "London/New York overlap" in act and ("London" in best or "New York" in best):
        score = 1.0
    return {"score": score, "best_sessions": best, "active": sorted(act)}


# ---------------------------------------------------------------- best sessions
BEST_SESSION_CHOICES = ("Sydney", "Asian", "London", "New York", "London/New York overlap")


def default_best_sessions(inst: Instrument) -> list[str]:
    """Default sessions an instrument trades best in.

    Indices and commodities: their home sessions only (the USD side is ignored). Crypto: London
    and New York. Currencies and metals: the sessions of their two currencies; when that is London plus New York, the New York
    part is narrowed to the London/New York overlap (the most liquid window)."""
    if inst.trades_24_7:
        return ["London", "New York"]
    names = [n for n, aff in SESSION_AFFINITY.items() if inst.base in aff] \
        if inst.category in (Category.INDEX, Category.COMMODITY) \
        else [n for n, aff in SESSION_AFFINITY.items() if {inst.base, inst.quote} & aff]
    if "London" in names and "New York" in names:
        names = [n for n in names if n != "New York"] + ["London/New York overlap"]
    return names or ["London"]


def in_best_session(best: list[str], now: datetime) -> bool:
    return bool(set(active_sessions(now)) & set(best))


def asian_range_window(now: datetime) -> tuple[datetime, datetime]:
    """Most recent completed (or in-progress) Tokyo session window, UTC-aware."""
    sd = next(x for x in SESSIONS if x.name == "Asian")
    s, e = _window(sd, now)
    if now < s:
        s, e = s - timedelta(days=1), e - timedelta(days=1)
    return s, e
