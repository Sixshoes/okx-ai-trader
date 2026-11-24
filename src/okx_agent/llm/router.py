"""Multi-provider LLM router with automatic quota/error fallback."""

from __future__ import annotations

import logging

from okx_agent.config import Settings
from okx_agent.llm.base import LLMProvider, LLMProviderError, NoLLMProviderError
from okx_agent.llm.gemini_provider import GeminiProvider
from okx_agent.llm.openai_compat import OpenAICompatProvider
from okx_agent.models import AccountSnapshot, MarketSnapshot, RiskConfigView, TradeDecision

logger = logging.getLogger(__name__)


class LLMRouter:
    """Tries configured cloud LLM providers in priority order with automatic fallback."""

    def __init__(self, providers: list[LLMProvider]) -> None:
        self.providers = providers

    @classmethod
    def from_settings(cls, settings: Settings) -> "LLMRouter":
        registry: dict[str, LLMProvider] = {
            "gemini": GeminiProvider(
                api_key=settings.gemini_api_key,
                model_name=settings.gemini_model,
            ),
            "openai_compat": OpenAICompatProvider(
                api_key=settings.openai_compat_api_key,
                base_url=settings.openai_compat_base_url,
                model_name=settings.openai_compat_model,
            ),
        }
        ordered: list[LLMProvider] = []
        for name in settings.provider_order:
            if name in registry:
                ordered.append(registry[name])
        return cls(ordered)

    def configured_providers(self) -> list[str]:
        return [f"{p.name}:{p.model_name}" for p in self.providers if p.is_configured()]

    def has_available_provider(self) -> bool:
        return any(p.is_configured() for p in self.providers)

    async def decide(
        self,
        market: MarketSnapshot,
        account: AccountSnapshot,
        risk_cfg: RiskConfigView,
    ) -> TradeDecision:
        active = [p for p in self.providers if p.is_configured()]
        if not active:
            raise NoLLMProviderError(
                "尚未設定自有雲端 LLM API Key。你可以直接在 Antigravity 對話中進行分析與下單，"
                "或在 .env 填入 GEMINI_API_KEY / OPENAI_COMPAT_API_KEY 啟用自動備援引擎。"
            )

        errors: list[str] = []
        for provider in active:
            try:
                return await provider.decide(market, account, risk_cfg)
            except Exception as exc:
                logger.warning("LLM provider %s failed, trying fallback: %s", provider.name, exc)
                errors.append(f"{provider.name}: {exc}")

        raise LLMProviderError("所有已設定的雲端 LLM Provider 皆失敗：" + " | ".join(errors))
