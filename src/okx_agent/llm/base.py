"""LLM provider abstraction, prompt builder, and strict JSON decision parser."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from typing import Any

from okx_agent.models import (
    AccountSnapshot,
    MarketSnapshot,
    RiskConfigView,
    TradeAction,
    TradeDecision,
)

TRADING_SYSTEM_PROMPT = """你是一位嚴謹、重視資本保護的加密貨幣現貨量化交易分析師。
你的任務是根據即時 OKX 行情、技術指標、目前帳戶倉位與硬風控上限，對指定交易對提出單一結構化交易建議。

決策紀律：
1. 資本保護優先：訊號不夠明確、震盪盤整、或風險報酬比不佳時，務必選擇 HOLD（觀望）。
2. 現貨規則：目前僅操作 SPOT 現貨，不可做空；若無該幣種持倉不可建議 SELL。
3. 嚴格遵守風控範圍：BUY 時建議的 usdt_amount 必須介於 min_order_usdt 與 max_order_usdt 之間，且須留意可用餘額與單幣種倉位上限。
4. 信心分數（confidence，0.0 到 1.0）請誠實評估；系統會自動把低於門檻的建議降級為 HOLD。
5. 請一律使用繁體中文撰寫簡潔具體的 reasoning，引用關鍵指標數值（如 EMA 趨勢、RSI、MACD、布林位置、ATR）。
6. 僅輸出合法 JSON，不得包含額外說明文字。"""

DECISION_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": ["BUY", "SELL", "HOLD"],
            "description": "交易動作：BUY 買入、SELL 賣出、HOLD 觀望",
        },
        "usdt_amount": {
            "type": "number",
            "description": "建議下單金額（USDT）；若為 HOLD 則填 0",
        },
        "sell_all": {
            "type": "boolean",
            "description": "若為 SELL 且欲清倉該幣種可設為 true，否則 false",
        },
        "confidence": {
            "type": "number",
            "description": "決策信心分數，範圍 0.0 到 1.0",
        },
        "reasoning": {
            "type": "string",
            "description": "繁體中文分析理由，包含指標依據與風險考量",
        },
        "stop_loss_price": {
            "type": ["number", "null"],
            "description": "參考止損價（USDT），若無則為 null",
        },
        "take_profit_price": {
            "type": ["number", "null"],
            "description": "參考止盈價（USDT），若無則為 null",
        },
    },
    "required": ["action", "usdt_amount", "sell_all", "confidence", "reasoning"],
}


def build_market_prompt(
    market: MarketSnapshot,
    account: AccountSnapshot,
    risk_cfg: RiskConfigView,
) -> str:
    """Build structured context prompt for a single symbol decision."""
    pos = next((p for p in account.positions if p.symbol.upper() == market.symbol.upper()), None)
    pos_text = (
        json.dumps(pos.model_dump(), ensure_ascii=False)
        if pos is not None
        else "目前無該幣種持倉"
    )
    payload = {
        "symbol": market.symbol,
        "instrument_type": market.instrument_type.value,
        "ticker": market.ticker.model_dump(),
        "indicators": market.indicators.model_dump(),
        "account_summary": {
            "trading_mode": account.trading_mode,
            "total_equity_usdt": account.total_equity_usdt,
            "available_usdt": account.available_usdt,
            "daily_pnl_usdt": account.daily_pnl_usdt,
            "daily_pnl_pct": account.daily_pnl_pct,
            "current_symbol_position": pos_text,
        },
        "risk_limits": {
            "min_order_usdt": risk_cfg.min_order_usdt,
            "max_order_usdt": risk_cfg.max_order_usdt,
            "max_position_pct": risk_cfg.max_position_pct,
            "min_cash_reserve_pct": risk_cfg.min_cash_reserve_pct,
            "min_confidence": risk_cfg.min_confidence,
        },
    }
    return (
        "請分析以下即時 OKX 市場與帳戶快照，並輸出符合 schema 的 JSON 交易決策：\n"
        f"{json.dumps(payload, ensure_ascii=False, indent=2)}"
    )


def parse_decision_json(
    raw_text: str,
    *,
    symbol: str,
    source: str,
    model_name: str,
) -> TradeDecision:
    """Parse raw LLM JSON text (including optional code fences) into a validated TradeDecision."""
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    elif not cleaned.startswith("{"):
        brace_start = cleaned.find("{")
        brace_end = cleaned.rfind("}")
        if brace_start != -1 and brace_end > brace_start:
            cleaned = cleaned[brace_start : brace_end + 1]

    data = json.loads(cleaned)
    raw_action = str(data.get("action", "HOLD")).strip().upper()
    action = TradeAction(raw_action) if raw_action in ("BUY", "SELL", "HOLD") else TradeAction.HOLD
    confidence = max(0.0, min(1.0, float(data.get("confidence", 0.0))))
    usdt_amount = max(0.0, float(data.get("usdt_amount", 0.0)))
    if action == TradeAction.HOLD:
        usdt_amount = 0.0

    def _opt_float(val: Any) -> float | None:
        if val is None or val == "":
            return None
        try:
            f = float(val)
            return f if f > 0 else None
        except (TypeError, ValueError):
            return None

    return TradeDecision(
        symbol=symbol.upper(),
        action=action,
        usdt_amount=round(usdt_amount, 2),
        sell_all=bool(data.get("sell_all", False)),
        confidence=round(confidence, 4),
        reasoning=str(data.get("reasoning", "")).strip() or "未提供分析理由",
        stop_loss_price=_opt_float(data.get("stop_loss_price")),
        take_profit_price=_opt_float(data.get("take_profit_price")),
        source=source,
        model_name=model_name,
    )


class LLMProviderError(RuntimeError):
    """Raised when an LLM API provider fails or hits quota limits."""


class NoLLMProviderError(LLMProviderError):
    """Raised when no external cloud LLM API key is configured."""


class LLMProvider(ABC):
    """Abstract interface for cloud LLM decision backends."""

    name: str
    model_name: str

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if credentials are configured for this provider."""

    @abstractmethod
    async def decide(
        self,
        market: MarketSnapshot,
        account: AccountSnapshot,
        risk_cfg: RiskConfigView,
    ) -> TradeDecision:
        """Generate a structured TradeDecision for the given market and account state."""
