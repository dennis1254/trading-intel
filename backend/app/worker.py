"""Background worker: timezone-aware hourly scan + 5-minute signal monitor.

Run with:  python -m app.worker
"""
from __future__ import annotations

import asyncio
import logging
import signal
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from .runtime import Runtime

log = logging.getLogger("worker")


async def main() -> None:
    rt = Runtime()
    logging.basicConfig(level=rt.settings.log_level,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sched = AsyncIOScheduler(timezone=rt.settings.timezone)

    async def scan_job():
        try:
            res = await rt.scheduled_scan()
            log.info("scan result: %s", {k: v for k, v in res.items() if k != "published"})
        except Exception:
            log.exception("scan job failed")

    async def monitor_job():
        try:
            events = await rt.monitor()
            if events:
                log.info("monitor events: %s", events)
        except Exception:
            log.exception("monitor job failed")

    # Minute past every hour in WAT, after the H1 candle has closed. max_instances=1 +
    # coalesce prevent overlapping runs; the DB cycle key makes reruns idempotent.
    sched.add_job(scan_job, CronTrigger(minute=rt.settings.scan_minute, timezone=rt.settings.timezone),
                  id="hourly_scan", max_instances=1, coalesce=True, misfire_grace_time=600)
    # Also scan once right after start-up, so the dashboard has data without waiting for :01.
    # The hourly cycle key makes this a no-op if this hour's scan already ran.
    sched.add_job(scan_job, "date", run_date=datetime.now(timezone.utc) + timedelta(seconds=10), id="startup_scan")
    sched.add_job(monitor_job, "interval", minutes=5, id="monitor", max_instances=1, coalesce=True)

    async def manage_job():
        try:
            events = await rt.executor.manage()
            if events:
                log.info("trade management: %s", events)
        except Exception:
            log.exception("trade management failed")

    # Auto-executed trades: fills, breakeven, change-of-direction exits, expiry (no-op when none).
    sched.add_job(manage_job, "interval", minutes=1, id="manage_trades", max_instances=1, coalesce=True)

    async def manual_job():
        try:
            await rt.manual_trades()
        except Exception:
            log.exception("manual trades job failed")

    # Trades you open by hand in MT5: read, analysed and commented on, never touched.
    sched.add_job(manual_job, "interval", minutes=1, id="manual_trades", max_instances=1, coalesce=True)

    async def learn_job():
        try:
            for n in await rt.learn():
                log.info("learning: new suggestion: %s", n["text"])
        except Exception:
            log.exception("learning job failed")

    # Learn from closed trades and update the suggestions; nothing is applied without approval.
    sched.add_job(learn_job, CronTrigger(minute=(rt.settings.scan_minute + 20) % 60, timezone=rt.settings.timezone),
                  id="learn", max_instances=1, coalesce=True, misfire_grace_time=600)

    async def news_job():
        try:
            n = await rt.news.refresh()
            if n:
                log.info("news: %d new items", n)
        except Exception:
            log.exception("news job failed")

    sched.add_job(news_job, "interval", minutes=15, id="news", max_instances=1, coalesce=True)
    sched.start()
    log.info("worker started (tz=%s)", rt.settings.timezone)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            # Windows event loops have no signal handlers; Ctrl+C arrives as KeyboardInterrupt,
            # which cancels this task and runs the cleanup below.
            pass
    try:
        await stop.wait()
    finally:
        sched.shutdown(wait=False)
        await rt.aclose()
        log.info("worker stopped")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
