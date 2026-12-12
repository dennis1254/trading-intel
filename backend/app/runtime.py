"""Wires providers, DB, notifier and scanner together; shared by the API and the worker."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from .config import Settings, get_settings
from .data.calendar import Calendar
from .data.service import MarketData
from .db.models import make_session_factory
from .engine import sessions
from .engine.ai import AIAnalyst
from .engine.monitor import run_monitor
from .engine.scanner import Scanner
from .instruments import INSTRUMENTS
from .notify.telegram import Notifier

log = logging.getLogger(__name__)


class Runtime:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()
        s = self.settings
        self.sf = make_session_factory(s.database_url)
        self.md = MarketData(s)
        self.calendar = Calendar()
        self.notifier = Notifier(s.telegram_bot_token, s.telegram_chat_id, s.public_base_url)
        self.ai = AIAnalyst(s.anthropic_api_key, s.anthropic_model) if s.anthropic_api_key else None
        self.scanner = Scanner(s, self.md, self.calendar, self.sf, self.notifier, self.ai)

    async def scheduled_scan(self, now: datetime | None = None) -> dict:
        """Hourly job. Full scan in active sessions; crypto-only outside them."""
        now = now or datetime.now(timezone.utc)
        if sessions.active_sessions(now):
            return await self.scanner.run(now)
        crypto = [s for s, i in INSTRUMENTS.items() if i.trades_24_7]
        log.info("off-session: crypto-only scan")
        return await self.scanner.run(now, symbols=crypto)

    async def monitor(self) -> list[dict]:
        risk_amt = self.settings.account_balance * self.settings.risk_per_trade_pct / 100
        return await run_monitor(self.md, self.sf, self.notifier, risk_amt)

    async def aclose(self) -> None:
        await self.md.aclose()
