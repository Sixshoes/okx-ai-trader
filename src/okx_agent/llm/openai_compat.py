"""OpenAI-compatible cloud API provider (OpenAI, DeepSeek, OpenRouter, Groq, Ollama, etc.)."""

from __future__ import annotations

from openai import AsyncOpenAI

from okx_agent.llm.base import (
    TRADING_SYSTEM_PROMPT,
    LLMProvider,
    LLMProviderError,
    build_market_prompt,
    parse_decision_json,
)
from okx_agent.models import AccountSnapshot, MarketSnapshot, RiskConfigView, TradeDecision


class OpenAICompatProvider(LLMProvider):
    """Calls any OpenAI-compatible /chat/completions endpoint."""

    name = "openai_compat"

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        model_name: str = "gpt-4o-mini",
    ) -> None:
        self.api_key = api_key.strip()
        self.base_url = base_url.strip().rstrip("/")
        self.model_name = model_name.strip() or "gpt-4o-mini"

    def is_configured(self) -> bool:
        return bool(self.api_key)

    async def decide(
        self,
        market: MarketSnapshot,
        account: AccountSnapshot,
        risk_cfg: RiskConfigView,
    ) -> TradeDecision:
        if not self.is_configured():
            raise LLMProviderError("OPENAI_COMPAT_API_KEY is not configured.")

        prompt = build_market_prompt(market, account, risk_cfg)
        client = AsyncOpenAI(api_key=self.api_key, base_url=self.base_url)
        messages = [
            {"role": "system", "content": TRADING_SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ]

        try:
            try:
                resp = await client.chat.completions.create(
                    model=self.model_name,
                    messages=messages,
                    response_format={"type": "json_object"},
                    temperature=0.2,
                )
            except Exception:
                # Fallback for OpenAI-compatible gateways that don't support response_format
                resp = await client.chat.completions.create(
                    model=self.model_name,
                    messages=messages,
                    temperature=0.2,
                )
            content = resp.choices[0].message.content if resp.choices else ""
            if not content:
                raise LLMProviderError("OpenAI-compatible API returned empty content.")
            return parse_decision_json(
                content,
                symbol=market.symbol,
                source=f"openai_compat:{self.model_name}",
                model_name=self.model_name,
            )
        except Exception as exc:
            raise LLMProviderError(
                f"OpenAI-compatible provider ({self.model_name}) failed: {exc}"
            ) from exc
        finally:
            await client.close()
