"""Runtime configuration. Secrets come only from environment variables / .env, never code."""
from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- general ---
    app_env: str = "development"
    timezone: str = "Africa/Lagos"  # WAT
    database_url: str = "sqlite:///./trading_intel.db"
    redis_url: str | None = None
    log_level: str = "INFO"
    api_token: str | None = None  # required for write endpoints (manual scan etc.)

    # --- data providers ---
    # Order of preference per asset class. "simulated" exists for development only and
    # every artefact produced from it is labelled SIMULATED and never notified.
    fx_providers: list[str] = Field(default_factory=lambda: ["mt5", "oanda", "twelvedata"])
    crypto_providers: list[str] = Field(default_factory=lambda: ["binance", "twelvedata"])
    mt5_bridge_url: str | None = None      # e.g. http://host.docker.internal:8765 (see mt5bridge/README.md)
    mt5_bridge_token: str | None = None
    oanda_api_key: str | None = None
    oanda_account_id: str | None = None
    oanda_environment: str = "practice"  # practice | live
    twelvedata_api_key: str | None = None
    twelvedata_requests_per_minute: int = 8  # free plan; raise on paid plans
    # News Shock Retest market reaction: read DXY / US10Y / VIX from Yahoo Finance when MT5 lacks them
    reaction_fallback: str = "yahoo"         # yahoo | off
    binance_base_url: str = "https://data-api.binance.vision"
    binance_futures_base_url: str = "https://fapi.binance.com"
    binance_futures_weight_per_minute: int = 1800   # Binance allows 2400/min per IP; keep headroom
    gate_base_url: str = "https://api.gateio.ws/api/v4"
    gate_requests_per_10s: int = 150                # Gate allows 200 per 10 s per public endpoint
    allow_simulated_data: bool = False

    # --- calendar ---
    calendar_provider: str | None = "faireconomy"
    cftc_app_token: str | None = None    # optional free Socrata app token for the CFTC COT API
    news_media_feeds: bool = True   # FXStreet/CoinDesk/Investing.com/Myfxbook RSS besides central banks
    news_disabled_feeds: list[str] = []   # e.g. ["Myfxbook", "Investing.com Crypto"]

    # --- notifications ---
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    public_base_url: str = "http://localhost:3000"
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"])

    # --- AI ---
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-opus-5-5"

    # --- risk defaults (user-overridable in DB settings) ---
    account_balance: float = 5_000.0
    account_currency: str = "USD"
    risk_per_trade_pct: float = 1.0
    max_daily_loss_pct: float = 2.0
    max_trades_per_day: int = 2
    min_rr: float = 2.0
    preferred_rr: float = 3.0
    max_currency_exposure_multiple: float = 1.5

    # --- scanner ---
    publish_min_score: int = 75
    # Crypto backtest (Jun-Dec 2026): 75-79 band lost -0.24R/trade, 80-89 made +0.35R; walk-forward chose 80.
    publish_min_score_crypto: int = 80
    max_published_per_cycle: int = 5
    shortlist_size: int = 15
    max_spread_to_stop_ratio: float = 0.15
    scan_minute: int = 1  # minute past each hour (WAT) to run, after the H1 candle closes


@lru_cache
def get_settings() -> Settings:
    return Settings()
