"""Optional Stdio MCP Server exposing safe, risk-guarded OKX trading tools to Antigravity."""

from __future__ import annotations

import json
from typing import Any

from mcp.server.mcpserver import MCPServer

from okx_agent.models import TradeAction, TradeDecision
from okx_agent.runtime import create_runtime

mcp = MCPServer(
    name="okx-ai-trader",
    instructions=(
        "OKX Dual-Engine AI Trading Agent MCP Server. "
        "Always check status and market analysis before proposing trades. "
        "All orders pass through the deterministic RiskEngine. "
        "When manual approval is enabled (always mandatory in okx_live), "
        "AI only drafts proposals into the pending approvals queue; humans approve via Web Dashboard or CLI."
    ),
)


def _to_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool()
async def get_account_and_risk_status() -> str:
    """Fetch current trading mode, active OKX profile, kill switch status, balances, spot positions, risk guardrails, pending approvals, and recent decisions."""
    rt = create_runtime()
    try:
        account = await rt.orchestrator.fetch_account(record_snapshot=False)
        kill_switch, kill_reason = rt.db.get_kill_switch()
        pm = getattr(rt, "profile_manager", None)
        active_profile = pm.get_active_profile().model_dump() if pm is not None else None
        return _to_json(
            {
                "trading_mode": rt.settings.trading_mode,
                "is_simulated": rt.settings.is_simulated,
                "active_profile": active_profile,
                "kill_switch": kill_switch,
                "kill_switch_reason": kill_reason,
                "configured_cloud_llm_providers": rt.llm_router.configured_providers(),
                "account": account.model_dump(),
                "risk": rt.risk_engine.get_config().model_dump(),
                "pending_approvals": rt.db.list_pending_approvals(status="PENDING", limit=20),
                "recent_decisions": rt.db.list_decisions(limit=10),
            }
        )
    finally:
        await rt.close()


@mcp.tool()
async def list_pending_approvals(include_resolved: bool = False) -> str:
    """List human-in-the-loop trade proposals awaiting approval (read-only; humans approve live trades via Web Dashboard or CLI)."""
    rt = create_runtime()
    try:
        status_filter = None if include_resolved else "PENDING"
        approvals = rt.db.list_pending_approvals(status=status_filter, limit=50)
        return _to_json({"approvals": approvals, "count": len(approvals)})
    finally:
        await rt.close()


@mcp.tool()
async def get_market_analysis(symbols: list[str] | None = None) -> str:
    """Fetch live OKX tickers and 1H technical indicators (EMA, RSI, MACD, Bollinger, ATR) for watchlist or given symbols."""
    rt = create_runtime()
    try:
        markets = await rt.orchestrator.fetch_all_markets(symbols)
        return _to_json({"markets": [m.model_dump() for m in markets]})
    finally:
        await rt.close()


@mcp.tool()
async def submit_trade_decision(
    symbol: str,
    action: str,
    usdt_amount: float,
    confidence: float,
    reasoning: str,
    sell_all: bool = False,
    stop_loss_price: float | None = None,
    take_profit_price: float | None = None,
) -> str:
    """Submit a structured SPOT trade decision (BUY, SELL, or HOLD) through the deterministic RiskEngine and execute if approved."""
    rt = create_runtime()
    try:
        decision = TradeDecision(
            symbol=symbol.upper(),
            action=TradeAction(action.upper()),
            usdt_amount=float(usdt_amount),
            sell_all=bool(sell_all),
            confidence=float(confidence),
            reasoning=reasoning,
            stop_loss_price=stop_loss_price,
            take_profit_price=take_profit_price,
            source="antigravity_mcp",
            model_name="antigravity",
        )
        result = await rt.orchestrator.submit_decision(decision)
        return _to_json(result.model_dump())
    finally:
        await rt.close()


@mcp.tool()
async def set_kill_switch(active: bool, reason: str = "") -> str:
    """Enable or disable the global emergency Kill Switch halting all automated trading."""
    rt = create_runtime()
    try:
        rt.db.set_kill_switch(active, reason or ("MCP 觸發緊急停機" if active else ""))
        ks, ks_reason = rt.db.get_kill_switch()
        return _to_json({"kill_switch": ks, "reason": ks_reason})
    finally:
        await rt.close()


@mcp.tool()
async def run_cloud_llm_cycle(symbols: list[str] | None = None) -> str:
    """Trigger one trading analysis cycle using configured external cloud LLM APIs (Gemini / OpenAI-compatible)."""
    rt = create_runtime()
    try:
        results = await rt.orchestrator.run_cloud_llm_cycle(symbols=symbols)
        return _to_json({"results": [r.model_dump() for r in results]})
    finally:
        await rt.close()


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
