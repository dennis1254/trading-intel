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
