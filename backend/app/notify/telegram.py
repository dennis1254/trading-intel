"""Notifications. Telegram is the primary channel in phase 1; in-app notifications are the
notifications table itself. Every alert is keyed (channel, signal_id, kind) so it can be
sent at most once, which prevents duplicate alerts across restarts or re-runs.
"""
from __future__ import annotations

import html
import logging

from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.exc import IntegrityError

from ..db.models import Notification, Signal
from ..instruments import get as get_inst

log = logging.getLogger(__name__)
WAT = ZoneInfo("Africa/Lagos")

EVENT_TITLES = {
    "published": "NEW TRADING OPPORTUNITY",
    "triggered": "ENTRY TRIGGERED",
    "tp1": "TP1 REACHED", "tp2": "TP2 REACHED", "tp3": "TP3 REACHED (closed)",
    "stopped": "STOP-LOSS HIT", "invalidated": "SETUP INVALIDATED", "expired": "SETUP EXPIRED",
}


def _fmt(x: float, symbol: str) -> str:
    pip = get_inst(symbol).pip_size
    decimals = max(0, len(f"{pip:.10f}".rstrip("0").split(".")[1]) + 1) if pip < 1 else 2
    return f"{x:.{decimals}f}"


def format_signal(sig: Signal, kind: str, base_url: str) -> str:
    p = sig.payload or {}
    f = lambda x: _fmt(x, sig.symbol)  # noqa: E731
    title = EVENT_TITLES.get(kind, kind.upper())
    if sig.simulated:
        title = "[SIMULATED DATA - NOT TRADABLE] " + title
    created = sig.created_at.astimezone(WAT).strftime("%d %b %H:%M WAT")
    expiry = sig.expires_at.astimezone(WAT).strftime("%d %b %H:%M WAT") if sig.expires_at else "-"
    rr = " / ".join(f"1:{r:g}" for r in (sig.rr or []))
    lines = [f"<b>{html.escape(title)}</b>", ""]
    lines += [
        f"Instrument: <b>{sig.symbol}</b>",
        f"Direction: <b>{sig.direction}</b> ({sig.order_type} order, "
        f"{'ready' if p.get('status') == 'actionable' else 'needs confirmation'})",
        f"Entry: {f(sig.entry)}" + (f" (zone {f(sig.entry_zone_low)}-{f(sig.entry_zone_high)})"
                                    if sig.entry_zone_low != sig.entry_zone_high else ""),
        f"Stop Loss: {f(sig.stop)}",
        f"TP1: {f(sig.tp1)}", f"TP2: {f(sig.tp2)}", f"TP3: {f(sig.tp3)}", "",
        f"Risk-to-Reward: {rr}",
        f"Trade Score: {sig.score:g}/100 ({html.escape(sig.classification)})",
        f"Session: {html.escape(sig.session)}",
        f"Timeframe: {sig.entry_timeframe}", "",
        f"Setup: {html.escape(sig.setup_type)}",
    ]
    if kind == "published":
        tech = p.get("technical") or []
        if tech:
            lines += ["", "<b>Reason:</b>"] + [f"- {html.escape(t)}" for t in tech]
        if p.get("ai_summary"):
            lines += ["", html.escape(p["ai_summary"])]
        if p.get("confirmation"):
            lines += ["", f"Confirmation: {html.escape(p['confirmation'])}"]
        if p.get("invalidation"):
            lines.append(f"Invalidation: {html.escape(p['invalidation'])}")
        pos = p.get("position")
        if pos:
            lines.append(f"Size: {pos['lots']} lots, risk ${pos['risk_amount']:,.2f}")
        for w in (p.get("warnings") or [])[:3]:
            lines.append(f"Note: {html.escape(w)}")
    else:
        last = sig.events[-1] if sig.events else None
        if last and last.price is not None:
            lines.append(f"Price: {f(last.price)}")
        if last and last.note:
            lines.append(html.escape(last.note))
    lines += ["", f'Chart: <a href="{base_url}/instruments/{sig.symbol}">Open instrument chart</a>',
              f"Generated: {created}", f"Expires: {expiry}",
              "<i>Score = setup quality, not a probability of winning.</i>"]
    return "\n".join(lines)


class Notifier:
    def __init__(self, bot_token: str | None, chat_id: str | None, base_url: str):
        self.token, self.chat_id, self.base_url = bot_token, chat_id, base_url
        self._queue: list[tuple[int, str]] = []

    @property
    def telegram_enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def queue(self, signal_id: int, kind: str) -> None:
        self._queue.append((signal_id, kind))

    async def send_telegram(self, text: str) -> None:
        """Send one message. Errors never contain the bot token (it is part of the URL)."""
        try:
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.post(f"https://api.telegram.org/bot{self.token}/sendMessage",
                                 json={"chat_id": self.chat_id, "text": text, "parse_mode": "HTML",
                                       "disable_web_page_preview": True})
        except httpx.HTTPError as exc:
            raise RuntimeError(f"network error reaching Telegram ({type(exc).__name__})") from None
        if r.status_code != 200:
            try:
                desc = r.json().get("description", "")
            except ValueError:
                desc = r.text[:200]
            hint = {401: " (check TELEGRAM_BOT_TOKEN)", 400: " (check TELEGRAM_CHAT_ID, and send your bot a message first)",
                    403: " (the bot was blocked or removed from the chat)", 404: " (check TELEGRAM_BOT_TOKEN)"}
            raise RuntimeError(f"Telegram HTTP {r.status_code}: {desc}{hint.get(r.status_code, '')}")

    async def flush(self, session_factory) -> list[dict]:
        results = []
        queue, self._queue = self._queue, []
        if not queue:
            return results
        from . import alert_rules
        routing = alert_rules.load(session_factory)
        best = None
        if routing.mode == "rules":
            from ..engine.strategies import load_best_sessions
            best = load_best_sessions(session_factory)
        for signal_id, kind in queue:
            with session_factory() as db:
                sig = db.get(Signal, signal_id)
                if sig is None:
                    continue
                _ = sig.events  # load
                text = format_signal(sig, kind, self.base_url)
                wanted = alert_rules.should_send(routing, sig.symbol, sig.setup_type, sig.session, sig.score, best)
                # In-app notification (always) + Telegram (if configured and your alert routing wants it).
                for channel in ("inapp", "telegram"):
                    if channel == "telegram" and (not self.telegram_enabled or not wanted):
                        continue
                    n = Notification(channel=channel, signal_id=signal_id, kind=kind, body=text,
                                     status="sent" if channel == "inapp" else "pending")
                    db.add(n)
                    try:
                        db.commit()
                    except IntegrityError:
                        db.rollback()
                        continue  # already delivered: duplicate suppressed
                    if channel == "telegram":
                        try:
                            await self.send_telegram(text)
                            n.status = "sent"
                        except Exception as exc:
                            n.status, n.error = "failed", str(exc)[:500]
                            log.warning("telegram send failed: %s", exc)
                        db.commit()
                    results.append({"signal_id": signal_id, "kind": kind, "channel": channel, "status": n.status})
        return results
