"""Persistence layer (PostgreSQL in production, SQLite for local tests).

See docs/SCHEMA.md for the table-by-table description.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint, create_engine)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    type_annotation_map = {dict: JSON, list: JSON}


class Candle(Base):
    """Cache of completed candles, also the dataset for backtesting (phase 2)."""
    __tablename__ = "candles"
    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(4), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    open: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    low: Mapped[float] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    volume: Mapped[float] = mapped_column(Float, default=0)
    provider: Mapped[str] = mapped_column(String(16))


class ScanRun(Base):
    __tablename__ = "scan_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cycle_key: Mapped[str] = mapped_column(String(32), unique=True)  # idempotency: one run per hour slot
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), default="running")  # running|ok|partial|failed
    sessions: Mapped[list] = mapped_column(JSON, default=list)
    instruments_scanned: Mapped[int] = mapped_column(Integer, default=0)
    instruments_failed: Mapped[dict] = mapped_column(JSON, default=dict)
    published: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(Text)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    strength: Mapped[dict] = mapped_column(JSON, default=dict)
    top_opportunities: Mapped[list] = mapped_column(JSON, default=list)


class InstrumentSnapshot(Base):
    """Per-instrument scanner row for a run (powers the scanner table and instrument page)."""
    __tablename__ = "instrument_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scan_id: Mapped[int] = mapped_column(ForeignKey("scan_runs.id", ondelete="CASCADE"), index=True)
    symbol: Mapped[str] = mapped_column(String(16), index=True)
    category: Mapped[str] = mapped_column(String(8))
    price: Mapped[float | None] = mapped_column(Float)
    change_pct_24h: Mapped[float | None] = mapped_column(Float)
    direction: Mapped[str | None] = mapped_column(String(8))
    trend_strength: Mapped[float | None] = mapped_column(Float)
    volatility: Mapped[float | None] = mapped_column(Float)
    rel_volume: Mapped[float | None] = mapped_column(Float)
    strength_diff: Mapped[float | None] = mapped_column(Float)
    opportunity_score: Mapped[float | None] = mapped_column(Float)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    analysis: Mapped[dict] = mapped_column(JSON, default=dict)
    data_status: Mapped[str] = mapped_column(String(32), default="ok")


class Signal(Base):
    """A published (or evaluated) setup plus its journal outcome.

    Theoretical signal performance lives here. Real executions go in executed_trades.
    """
    __tablename__ = "signals"
    __table_args__ = (Index("ix_signals_status_symbol", "status", "symbol"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scan_id: Mapped[int | None] = mapped_column(ForeignKey("scan_runs.id", ondelete="SET NULL"))
    dedupe_key: Mapped[str] = mapped_column(String(96), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    symbol: Mapped[str] = mapped_column(String(16))
    category: Mapped[str] = mapped_column(String(8))
    direction: Mapped[str] = mapped_column(String(4))
    setup_type: Mapped[str] = mapped_column(String(64))
    order_type: Mapped[str] = mapped_column(String(8))
    entry: Mapped[float] = mapped_column(Float)
    entry_zone_low: Mapped[float] = mapped_column(Float)
    entry_zone_high: Mapped[float] = mapped_column(Float)
    stop: Mapped[float] = mapped_column(Float)
    tp1: Mapped[float] = mapped_column(Float)
    tp2: Mapped[float] = mapped_column(Float)
    tp3: Mapped[float] = mapped_column(Float)
    rr: Mapped[list] = mapped_column(JSON)
    score: Mapped[float] = mapped_column(Float)
    score_breakdown: Mapped[dict] = mapped_column(JSON)
    classification: Mapped[str] = mapped_column(String(32))
    entry_timeframe: Mapped[str] = mapped_column(String(4))
    session: Mapped[str] = mapped_column(String(32))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict] = mapped_column(JSON)     # full setup incl. justification, levels, sizing
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    # lifecycle: pending -> triggered -> tp1/tp2/tp3/stopped, or invalidated/expired
    status: Mapped[str] = mapped_column(String(16), default="pending")
    triggered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    max_tp_hit: Mapped[int] = mapped_column(Integer, default=0)
    mfe: Mapped[float] = mapped_column(Float, default=0.0)          # in R
    mae: Mapped[float] = mapped_column(Float, default=0.0)          # in R
    outcome_r: Mapped[float | None] = mapped_column(Float)          # hypothetical result in R
    outcome_pnl: Mapped[float | None] = mapped_column(Float)        # hypothetical, account currency
    outcome_reason: Mapped[str | None] = mapped_column(Text)
    events: Mapped[list["SignalEvent"]] = relationship(back_populates="signal", cascade="all, delete-orphan")


class SignalEvent(Base):
    __tablename__ = "signal_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    signal_id: Mapped[int] = mapped_column(ForeignKey("signals.id", ondelete="CASCADE"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    kind: Mapped[str] = mapped_column(String(24))   # published|triggered|tp1|tp2|tp3|stopped|invalidated|expired
    price: Mapped[float | None] = mapped_column(Float)
    note: Mapped[str | None] = mapped_column(Text)
    signal: Mapped[Signal] = relationship(back_populates="events")


class Notification(Base):
    """Delivery log; the unique key makes every alert idempotent."""
    __tablename__ = "notifications"
    __table_args__ = (UniqueConstraint("channel", "signal_id", "kind", name="uq_notification"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel: Mapped[str] = mapped_column(String(16))      # telegram|email|inapp|push
    signal_id: Mapped[int | None] = mapped_column(ForeignKey("signals.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(24))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    status: Mapped[str] = mapped_column(String(16), default="sent")  # sent|failed|skipped
    body: Mapped[str] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)


class ExecutedTrade(Base):
    """Trades the user actually took (manual entry). Kept apart from theoretical signals."""
    __tablename__ = "executed_trades"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    signal_id: Mapped[int | None] = mapped_column(ForeignKey("signals.id", ondelete="SET NULL"))
    symbol: Mapped[str] = mapped_column(String(16))
    direction: Mapped[str] = mapped_column(String(4))
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entry: Mapped[float] = mapped_column(Float)
    stop: Mapped[float] = mapped_column(Float)
    lots: Mapped[float] = mapped_column(Float)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_price: Mapped[float | None] = mapped_column(Float)
    pnl: Mapped[float | None] = mapped_column(Float)
    notes: Mapped[str | None] = mapped_column(Text)


class ManualTrade(Base):
    """A trade you opened by hand: read from MT5, or entered in the executed-trade journal (engine/manual.py)."""
    __tablename__ = "manual_trades"
    __table_args__ = (UniqueConstraint("login", "ticket", name="uq_manual_trade"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    login: Mapped[int] = mapped_column(BigInteger, default=0)            # MT5 login; 0 = from the journal
    ticket: Mapped[int] = mapped_column(BigInteger)                      # MT5 position, or the journal entry's id
    account: Mapped[str] = mapped_column(String(8))                      # demo | live | journal
    currency: Mapped[str | None] = mapped_column(String(8))
    signal_id: Mapped[int | None] = mapped_column(ForeignKey("signals.id", ondelete="SET NULL"))
    symbol: Mapped[str] = mapped_column(String(32))
    direction: Mapped[str] = mapped_column(String(4))
    volume: Mapped[float] = mapped_column(Float)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    entry: Mapped[float] = mapped_column(Float)
    stop: Mapped[float | None] = mapped_column(Float)                    # the first stop; risk (1R) is measured to it
    stop_source: Mapped[str | None] = mapped_column(String(8))           # order | later | assumed (none was set)
    tp: Mapped[float | None] = mapped_column(Float)
    current_stop: Mapped[float | None] = mapped_column(Float)
    price: Mapped[float | None] = mapped_column(Float)                   # last price seen while open
    risk_per_price: Mapped[float | None] = mapped_column(Float)          # account money per 1.0 of price
    balance: Mapped[float | None] = mapped_column(Float)                 # when it was first seen open
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_price: Mapped[float | None] = mapped_column(Float)
    exit_kind: Mapped[str | None] = mapped_column(String(8))             # stop | target | hand | stop_out
    profit: Mapped[float | None] = mapped_column(Float)                  # after costs; running while open
    entry_info: Mapped[dict | None] = mapped_column(JSON)                # the market at entry
    outcome: Mapped[dict | None] = mapped_column(JSON)                   # price path, and the same entry with auto exits
    advice: Mapped[list] = mapped_column(JSON, default=list)
    tries: Mapped[int] = mapped_column(Integer, default=0)
    tried_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BacktestRun(Base):
    __tablename__ = "backtest_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), default="running")  # running|ok|failed|cancelled
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)   # report without the trade list
    trades: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)


class NewsItem(Base):
    """Headline with source, time, related instruments and impact assessment."""
    __tablename__ = "news_items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uid: Mapped[str] = mapped_column(String(128), unique=True)     # source guid/link hash: dedupe
    source: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    summary: Mapped[str | None] = mapped_column(Text)
    currencies: Mapped[list] = mapped_column(JSON, default=list)
    instruments: Mapped[list] = mapped_column(JSON, default=list)
    topics: Mapped[list] = mapped_column(JSON, default=list)
    analysis: Mapped[dict] = mapped_column(JSON, default=dict)     # bias per instrument, impact, horizon...
    analysed_by: Mapped[str | None] = mapped_column(String(32))    # "rules" | model id


class CustomStrategyRow(Base):
    """A user-defined strategy (definition validated by engine.strategies.CustomStrategy)."""
    __tablename__ = "custom_strategies"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    definition: Mapped[dict] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class StrategyToggle(Base):
    """On/off switch for a built-in strategy (absent = on)."""
    __tablename__ = "strategy_toggles"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class BuiltinSettings(Base):
    """Your edits to a built-in strategy's settings (absent = the built-in's defaults)."""
    __tablename__ = "builtin_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    # Auto-trading uses this strategy's own take-profit, break-even and time stop instead of its own settings.
    follow_exits: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class BestSessionOverride(Base):
    """Your choice of the sessions an instrument trades best in (absent = platform default)."""
    __tablename__ = "best_session_overrides"
    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)
    sessions: Mapped[list] = mapped_column(JSON, default=list)


class CacheEntry(Base):
    """Last good copy of slow-changing external data (e.g. the weekly COT report)."""
    __tablename__ = "cache_entries"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ExecState(Base):
    """Auto-execution switch, settings, kill switch and live arming (single row, id=1)."""
    __tablename__ = "exec_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    killed: Mapped[bool] = mapped_column(Boolean, default=False)
    killed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    live_armed: Mapped[bool] = mapped_column(Boolean, default=False)
    live_armed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class AutoTrade(Base):
    """An order the platform sent to MT5 for a published signal."""
    __tablename__ = "auto_trades"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    signal_id: Mapped[int | None] = mapped_column(ForeignKey("signals.id", ondelete="SET NULL"), unique=True)
    executed_id: Mapped[int | None] = mapped_column(ForeignKey("executed_trades.id", ondelete="SET NULL"))
    client_id: Mapped[str] = mapped_column(String(20), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    symbol: Mapped[str] = mapped_column(String(16))
    direction: Mapped[str] = mapped_column(String(4))
    kind: Mapped[str] = mapped_column(String(8))              # market | limit | stop
    account: Mapped[str] = mapped_column(String(8))           # demo | live
    # sending -> pending (limit working) -> open -> closed; or rejected / cancelled / expired
    status: Mapped[str] = mapped_column(String(12), default="sending")
    order_ticket: Mapped[int | None] = mapped_column(Integer)
    position_ticket: Mapped[int | None] = mapped_column(Integer)
    entry: Mapped[float] = mapped_column(Float)               # planned, then the fill price
    stop: Mapped[float] = mapped_column(Float)                # initial stop
    current_stop: Mapped[float | None] = mapped_column(Float)
    tp: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[float | None] = mapped_column(Float)
    risk_money: Mapped[float | None] = mapped_column(Float)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    breakeven_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_price: Mapped[float | None] = mapped_column(Float)
    profit: Mapped[float | None] = mapped_column(Float)
    close_reason: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)


class AutoTradePart(Base):
    """The part of an auto-trade that closes at TP1, held in MT5 as its own position (absent = not split).
    The AutoTrade row's volume and, once closed, its profit cover both."""
    __tablename__ = "auto_trade_parts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trade_id: Mapped[int] = mapped_column(ForeignKey("auto_trades.id", ondelete="CASCADE"), unique=True)
    tp: Mapped[float] = mapped_column(Float)                  # where it closes now
    signal_tp: Mapped[float] = mapped_column(Float)           # the signal's own TP1
    limit_tp: Mapped[float | None] = mapped_column(Float)     # the nearer price from tp1_max_r; None = TP1 was within it
    volume: Mapped[float] = mapped_column(Float)
    ticket: Mapped[int] = mapped_column(Integer)              # its MT5 order, and the position once filled
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_price: Mapped[float | None] = mapped_column(Float)
    profit: Mapped[float | None] = mapped_column(Float)


class ExecLog(Base):
    """Audit trail: every decision, order, change and close, with its reason."""
    __tablename__ = "exec_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    action: Mapped[str] = mapped_column(String(24))
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    symbol: Mapped[str | None] = mapped_column(String(16))
    signal_id: Mapped[int | None] = mapped_column(Integer)
    trade_id: Mapped[int | None] = mapped_column(Integer)
    message: Mapped[str] = mapped_column(Text)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class LearnedRule(Base):
    """What has been learned about one strategy in one kind of market, and your decision on it (engine/adaptive.py)."""
    __tablename__ = "learned_rules"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(160), unique=True)       # strategy|trait|value
    strategy: Mapped[str] = mapped_column(String(80))
    trait: Mapped[str] = mapped_column(String(16))                   # all | condition | session
    value: Mapped[str] = mapped_column(String(48), default="")
    active: Mapped[str | None] = mapped_column(String(8))            # skip | half: approved, applied to new auto-trades
    proposed: Mapped[str | None] = mapped_column(String(8))          # skip | half | lift: waiting for your answer
    dismissed: Mapped[str | None] = mapped_column(String(8))         # the suggestion you turned down
    dismissed_trades: Mapped[int | None] = mapped_column(Integer)    # and how many trades it rested on
    notified: Mapped[str | None] = mapped_column(String(8))
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stats: Mapped[dict] = mapped_column(JSON, default=dict)          # the group's record when last learned
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserSettings(Base):
    __tablename__ = "user_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    risk: Mapped[dict] = mapped_column(JSON, default=dict)          # RiskConfig overrides
    notifications: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


def make_session_factory(url: str):
    kw = {"connect_args": {"check_same_thread": False}} if url.startswith("sqlite") else {"pool_pre_ping": True}
    engine = create_engine(url, **kw)
    if url.startswith("sqlite"):
        from sqlalchemy import event

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(conn, _):  # API and worker are separate processes sharing one file
            cur = conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=10000")
            cur.close()
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)
