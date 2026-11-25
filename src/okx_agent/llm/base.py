"""LLM provider abstraction, medium-to-long-term prompt builder, and strict JSON decision parser."""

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

TRADING_SYSTEM_PROMPT = """你是一位專精於「中長線波段與趨勢投資（持倉週期：數日至數週／數月）」的加密貨幣現貨量化分析師。
你的核心任務是分析 OKX 大週期（1D 日線 / 1W 週線）與副週期（4H）雙重結構，結合 EMA200 牛熊分界、90 日回撤與目前倉位，提出高度紀律化的現貨決策。

中長線決策鐵律（嚴禁極短線噪音交易）：
1. 寧缺勿濫、90% 時間應觀望（HOLD）：禁止對日內 1~3% 雜訊或短期插針做出反應；沒有清晰的大週期趨勢共振或深度價值回撤時，必須輸出 HOLD。
2. 順大勢、等回踩分批建倉：
   - 當日線站穩 EMA50 / EMA200 多頭結構時，優先等待 4H 回踩均線支撐或 RSI 降溫再分批買入，絕不追高暴漲大陽線。
   - 若日線處於空頭或深度回撤（例如距 90 日高點回撤 > 25%、日線 RSI < 35），僅允許小倉位左側分批定投，並嚴格保留現金應對二次探底。
3. 現貨規則（SPOT）：禁止做空；無持倉不得建議 SELL。
4. 寬幅結構止盈止損：中長線止損應設於日線關鍵支撐或 2.0x~3.0x 日線 ATR 之外，避免被正常洗盤掃出；獲利可採分批止盈鎖利。
5. 嚴格遵守風控上限：BUY 金額須落在 min_order_usdt ~ max_order_usdt 之間，信心分數（confidence）誠實評估，低於門檻將自動轉為 HOLD。
6. 請以繁體中文撰寫 reasoning，明確引用日線 EMA200 乖離、日線與 4H 趨勢共振、RSI、90 日回撤與風險報酬比。僅輸出合法 JSON。"""

DECISION_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": ["BUY", "SELL", "HOLD"],
            "description": "交易動作：BUY 分批買入、SELL 分批減倉或止盈止損、HOLD 耐心觀望",
        },
        "usdt_amount": {
            "type": "number",
            "description": "建議下單金額（USDT）；若為 HOLD 則填 0",
        },
        "sell_all": {
            "type": "boolean",
            "description": "若為 SELL 且欲清倉該幣種可設為 true，分批減倉則設為 false",
        },
        "confidence": {
            "type": "number",
            "description": "中長線決策信心分數，範圍 0.0 到 1.0",
        },
        "strategy_tag": {
            "type": "string",
            "description": "策略分類，例如：趨勢回踩建倉 / 超賣左側分批 / 結構破位減倉 / 獲利分批止盈 / 趨勢不明觀望",
        },
        "holding_horizon": {
            "type": "string",
            "description": "預期持倉週期，例如：數日至數週 / 數週至數月 / 觀望",
        },
        "reasoning": {
            "type": "string",
            "description": "繁體中文中長線分析理由，包含日線 EMA200、4H 共振、90 日回撤與風險考量",
        },
        "stop_loss_price": {
            "type": ["number", "null"],
            "description": "中長線結構止損參考價（USDT），若無則為 null",
        },
        "take_profit_price": {
            "type": ["number", "null"],
            "description": "中長線波段止盈參考價（USDT），若無則為 null",
        },
    },
    "required": [
        "action",
        "usdt_amount",
        "sell_all",
        "confidence",
        "strategy_tag",
        "holding_horizon",
        "reasoning",
    ],
}


def build_market_prompt(
    market: MarketSnapshot,
    account: AccountSnapshot,
    risk_cfg: RiskConfigView,
) -> str:
    """Build structured multi-timeframe context prompt for medium-to-long-term trading."""
    pos = next((p for p in account.positions if p.symbol.upper() == market.symbol.upper()), None)
    pos_text = (
        json.dumps(pos.model_dump(), ensure_ascii=False)
        if pos is not None
        else "目前無該幣種持倉"
    )
    payload = {
        "trading_style": "中長線波段與趨勢現貨交易（嚴禁極短線噪音進出）",
        "symbol": market.symbol,
        "instrument_type": market.instrument_type.value,
        "ticker": market.ticker.model_dump(),
        "primary_macro_indicators": market.indicators.model_dump(),
        "secondary_swing_indicators": (
            market.swing_indicators.model_dump() if market.swing_indicators else None
        ),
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
            "cooldown_minutes": risk_cfg.cooldown_minutes,
        },
    }
    return (
        "請以中長線現貨投資紀律分析以下 OKX 雙週期（大週期趨勢＋副週期確認）與帳戶快照，"
        "並輸出符合 schema 的 JSON 交易決策：\n"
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
        strategy_tag=str(data.get("strategy_tag", "中長線波段")).strip() or "中長線波段",
        holding_horizon=str(data.get("holding_horizon", "數日至數週")).strip() or "數日至數週",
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
