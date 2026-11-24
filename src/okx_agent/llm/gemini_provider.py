"""Gemini API provider using the current google-genai Interactions API."""

from __future__ import annotations

import asyncio

from google import genai

from okx_agent.llm.base import (
    DECISION_JSON_SCHEMA,
    TRADING_SYSTEM_PROMPT,
    LLMProvider,
    LLMProviderError,
    build_market_prompt,
    parse_decision_json,
)
from okx_agent.models import AccountSnapshot, MarketSnapshot, RiskConfigView, TradeDecision


class GeminiProvider(LLMProvider):
    """Calls Gemini via google-genai client.interactions.create with JSON structured output."""

    name = "gemini"

    def __init__(self, api_key: str, model_name: str = "gemini-4-hydrogen") -> None:
        self.api_key = api_key.strip()
        self.model_name = model_name.strip() or "gemini-4-hydrogen"

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _call_sync(self, prompt: str) -> str:
        client = genai.Client(api_key=self.api_key)
        interaction = client.interactions.create(
            model=self.model_name,
            system_instruction=TRADING_SYSTEM_PROMPT,
            input=prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": DECISION_JSON_SCHEMA,
            },
            store=False,
        )
        text = interaction.output_text
        if not text:
            raise LLMProviderError("Gemini API returned empty output_text.")
        return text

    async def decide(
        self,
        market: MarketSnapshot,
        account: AccountSnapshot,
        risk_cfg: RiskConfigView,
    ) -> TradeDecision:
        if not self.is_configured():
            raise LLMProviderError("GEMINI_API_KEY is not configured.")
        prompt = build_market_prompt(market, account, risk_cfg)
        try:
            raw_text = await asyncio.to_thread(self._call_sync, prompt)
            return parse_decision_json(
                raw_text,
                symbol=market.symbol,
                source=f"gemini:{self.model_name}",
                model_name=self.model_name,
            )
        except Exception as exc:
            raise LLMProviderError(f"Gemini provider ({self.model_name}) failed: {exc}") from exc
