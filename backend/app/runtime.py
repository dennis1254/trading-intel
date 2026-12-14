"""Wires providers, DB, notifier and scanner together; shared by the API and the worker."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from .config import Settings, get_settings
from .data.calendar import Calendar
from .data.news import NewsService
from .data import sentiment
from .data.service import MarketData
from .db.models import make_session_factory
from .engine import sessions
from .execution import BridgeTrader, Executor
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
        self.news = NewsService(self.sf, include_media=s.news_media_feeds, ai=self.ai,
                                disabled=s.news_disabled_feeds)
        from .data.futures import FuturesUniverse
        self.futures = FuturesUniverse(self.sf, self.md.providers.get("binance_futures"), self.md.providers.get("gate_futures"))
        self.futures.load_cached()   # registers last known contracts so open futures signals resolve at once
        self.scanner = Scanner(s, self.md, self.calendar, self.sf, self.notifier, self.ai, self.news, self.futures)
        self.trader = BridgeTrader(s.mt5_bridge_url, s.mt5_bridge_token)
        self.executor = Executor(self.sf, self.trader, self.md, self.notifier, s.timezone)
        self.sentiment: dict = {}
        self._sentiment_at: datetime | None = None

    async def scheduled_scan(self, now: datetime | None = None) -> dict:
        """Hourly job. Full scan in active sessions; crypto-only outside them."""
        now = now or datetime.now(timezone.utc)
        if sessions.active_sessions(now):
            res = await self.scanner.run(now)
        else:
            crypto = {s for s, i in INSTRUMENTS.items() if i.trades_24_7}
            log.info("off-session: setups for crypto only; other instruments analysed for display")
            res = await self.scanner.run(now, setup_symbols=crypto)
        if res.get("published"):
            res["executions"] = await self.executor.on_published(res["published"], now)
        return res

    async def monitor(self) -> list[dict]:
        risk_amt = self.settings.account_balance * self.settings.risk_per_trade_pct / 100
        return await run_monitor(self.md, self.sf, self.notifier, risk_amt)

    async def get_sentiment(self, max_age_s: int = 3600) -> dict:
        now = datetime.now(timezone.utc)
        if not self._sentiment_at or (now - self._sentiment_at).total_seconds() > max_age_s:
            self.sentiment = await sentiment.snapshot(self.sf, self.settings.cftc_app_token)
            self._sentiment_at = now
        return self.sentiment

    async def aclose(self) -> None:
        await self.md.aclose()
        await self.trader.aclose()
