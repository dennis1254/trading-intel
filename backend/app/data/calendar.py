"""Economic calendar (scheduled events) used for event-risk gating.

Phase 1 source: the public weekly JSON calendar export published by Fair Economy
(the Forex Factory calendar feed). It provides title, currency, time, impact,
forecast and previous values; it does not provide actual results. Review its terms
before commercial use; a licensed calendar (e.g. Trading Economics) can replace it
behind the same interface.
"""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pandas as pd

from ..instruments import Instrument

log = logging.getLogger(__name__)
WAT = ZoneInfo("Africa/Lagos")
FEED_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
# Assets whose risk is driven by a currency's events.
ASSET_CCY = {"XAU": "USD", "XAG": "USD", "NAS100": "USD", "US30": "USD", "SPX500": "USD",
             "GER40": "EUR", "UK100": "GBP", "JPN225": "JPY"}


@dataclass
class EconEvent:
    title: str
    currency: str
    time: datetime
    impact: str
    forecast: str | None
    previous: str | None
    source: str = "Fair Economy weekly calendar"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["time"] = self.time.astimezone(timezone.utc).isoformat()   # UTC, so every client parses it
        d["time_wat"] = self.time.astimezone(WAT).strftime("%a %H:%M")
        return d


class Calendar:
    def __init__(self) -> None:
        self.events: list[EconEvent] = []
        self.fetched_at: datetime | None = None
        self.error: str | None = None

    async def refresh(self, client: httpx.AsyncClient | None = None) -> None:
        own = client is None
        client = client or httpx.AsyncClient(timeout=20)
        try:
            r = await client.get(FEED_URL)
            r.raise_for_status()
            evs = []
            for e in r.json():
                try:
                    evs.append(EconEvent(e["title"], e["country"], pd.Timestamp(e["date"]).to_pydatetime(),
                                         e.get("impact", ""), e.get("forecast") or None, e.get("previous") or None))
                except (KeyError, ValueError):
                    continue
            self.events, self.error = evs, None
            self.fetched_at = datetime.now(WAT)
        except Exception as exc:  # calendar failure must be visible, not silent
            self.error = f"calendar unavailable: {exc}"
            log.warning(self.error)
        finally:
            if own:
                await client.aclose()

    def upcoming(self, now: datetime, hours: int = 24, min_impact: str = "Medium") -> list[EconEvent]:
        order = {"Low": 0, "Medium": 1, "High": 2}
        return [e for e in self.events if now - timedelta(minutes=30) <= e.time <= now + timedelta(hours=hours)
                and order.get(e.impact, -1) >= order[min_impact]]

    def risk_for(self, inst: Instrument, now: datetime, before_min: int = 120, after_min: int = 30) -> list[dict]:
        """High-impact events for the instrument's currencies from -30 min to +2 h."""
        ccys = {ASSET_CCY.get(inst.base, inst.base), inst.quote}
        return [e.to_dict() for e in self.events
                if e.impact == "High" and e.currency in ccys
                and now - timedelta(minutes=after_min) <= e.time <= now + timedelta(minutes=before_min)]
