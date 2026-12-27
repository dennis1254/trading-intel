"""Claude-written trade rationale.

The AI never decides prices, levels, scores or risk: those are computed
deterministically. Claude only turns the computed facts into a short plain-English
rationale, and is instructed to use no number that is not in the facts. If the API is
unavailable or declines, the signal is still published with its deterministic
justification and no AI text.
"""
from __future__ import annotations

import json
import logging

import anthropic
from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

SYSTEM = (
    "You are a disciplined institutional FX analyst writing a 2-4 sentence rationale for a trade setup. "
    "Use ONLY the facts in the JSON you are given. Never introduce a price, level, statistic, news item or "
    "probability that is not in the facts. Mention the higher-timeframe bias, the setup trigger, what confirms "
    "it and what invalidates it, and name any conflicting signal or warning. The score is a quality rating, "
    "not a win probability: never describe it as a probability. Plain text, no headings, no bullet points."
)

FACT_KEYS = ["symbol", "direction", "setup_type", "order_type", "status", "entry", "entry_zone", "stop",
             "targets", "target_sources", "rr", "entry_timeframe", "htf_bias", "technical", "confirmation",
             "invalidation", "score", "classification", "score_breakdown", "warnings", "fundamental",
             "session", "spread_note"]


class _CcyBias(BaseModel):
    asset: str = Field(description="Currency code (USD, EUR...) or asset (XAU, BTC, NAS100, USOIL, UKOIL, XNG "
                                   "natural gas, XPT, XPD, XCU copper, XAL aluminium, XNI nickel, XPB lead, XZN zinc...)")
    bias: str = Field(description="bullish or bearish")


class _NewsAssessment(BaseModel):
    relevant: bool
    assets: list[_CcyBias]
    topics: list[str]
    impact: str = Field(description="high, medium or low")
    horizon: str = Field(description="short-term or long-term")
    confirmed: bool = Field(description="false if rumour, speculation or unnamed sources")
    explanation: str = Field(description="One or two sentences on why the item moves these assets")


NEWS_SYSTEM = (
    "You classify financial headlines for an FX/metals/commodities/indices/crypto desk. Judge only from the headline and "
    "summary given; do not add facts. List only assets whose price the item plausibly moves, with direction. "
    "Mark confirmed=false for rumours, unnamed sources or speculation. Official central-bank releases are confirmed. "
    "If the item is administrative or market-irrelevant, set relevant=false and assets=[]."
)


class AIAnalyst:
    def __init__(self, api_key: str | None, model: str = "claude-opus-5-5"):
        self.client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
        self.model = model

    def summarise_sync(self, payload: dict) -> str | None:
        facts = {k: payload.get(k) for k in FACT_KEYS}
        try:
            resp = self.client.beta.messages.create(
                model=self.model,
                max_tokens=2000,
                system=SYSTEM,
                output_config={"effort": "low"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                messages=[{"role": "user", "content": "Facts:\n" + json.dumps(facts, default=str)}],
            )
        except anthropic.APIConnectionError as exc:
            log.warning("Claude unreachable: %s", exc)
            return None
        except anthropic.RateLimitError as exc:
            log.warning("Claude rate limited: %s", exc)
            return None
        except anthropic.APIStatusError as exc:
            log.warning("Claude API error %s: %s", exc.status_code, exc.message)
            return None
        if resp.stop_reason == "refusal":
            return None
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        return text or None

    def assess_news(self, title: str, summary: str, source: str, official: bool):
        from ..data.news import Assessment, instrument_bias
        try:
            resp = self.client.messages.parse(
                model=self.model, max_tokens=4000, system=NEWS_SYSTEM, output_config={"effort": "low"},
                messages=[{"role": "user", "content": json.dumps(
                    {"source": source, "official": official, "headline": title, "summary": summary[:600]})}],
                output_format=_NewsAssessment,
            )
        except anthropic.APIError as exc:
            log.warning("Claude news assessment failed: %s", exc)
            return None
        if resp.stop_reason == "refusal" or resp.parsed_output is None:
            return None
        o = resp.parsed_output
        if not o.relevant:
            return Assessment(confirmed=o.confirmed, explanation=o.explanation, impact="low")
        ccy_bias = {a.asset.upper(): a.bias.lower() for a in o.assets if a.bias.lower() in ("bullish", "bearish")}
        ib = instrument_bias(ccy_bias)
        return Assessment(currencies=sorted(ccy_bias), instruments=sorted(ib), topics=o.topics,
                          currency_bias=ccy_bias, instrument_bias=ib, impact=o.impact.lower(),
                          horizon=o.horizon, confirmed=o.confirmed or official, explanation=o.explanation)
