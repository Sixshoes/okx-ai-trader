"""Command-line interface used by humans and Antigravity's okx-trader Workspace Skill."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

from okx_agent.models import TradeAction, TradeDecision
from okx_agent.runtime import create_runtime


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


async def _cmd_status(_args: argparse.Namespace) -> int:
    rt = create_runtime()
    try:
        account = await rt.orchestrator.fetch_account(record_snapshot=False)
        kill_switch, kill_reason = rt.db.get_kill_switch()
        pm = getattr(rt, "profile_manager", None)
        active_profile = pm.get_active_profile().model_dump() if pm is not None else None
        payload = {
            "trading_mode": rt.settings.trading_mode,
            "is_simulated": rt.settings.is_simulated,
            "instrument_type": rt.settings.instrument_type,
            "active_profile": active_profile,
            "kill_switch": kill_switch,
            "kill_switch_reason": kill_reason,
            "configured_cloud_llm_providers": rt.llm_router.configured_providers(),
            "account": account.model_dump(),
            "risk": rt.risk_engine.get_config().model_dump(),
            "pending_approvals": rt.db.list_pending_approvals(status="PENDING", limit=20),
            "recent_decisions": rt.db.list_decisions(limit=5),
        }
        _print_json(payload)
        return 0
    finally:
        await rt.close()


async def _cmd_profiles(_args: argparse.Namespace) -> int:
    rt = create_runtime()
    try:
        pm = getattr(rt, "profile_manager", None)
        if pm is None:
            _print_json({"active_profile_id": None, "profiles": []})
            return 0
        active = pm.get_active_profile()
        profiles = [p.model_dump() for p in pm.list_profiles()]
        _print_json({"active_profile_id": active.id, "profiles": profiles})
        return 0
    finally:
        await rt.close()


async def _cmd_approvals(args: argparse.Namespace) -> int:
    rt = create_runtime()
    try:
        status_filter = None if args.all else "PENDING"
        approvals = rt.db.list_pending_approvals(status=status_filter, limit=50)
        _print_json({"approvals": approvals, "count": len(approvals)})
        return 0
    finally:
        await rt.close()


async def _cmd_approve(args: argparse.Namespace) -> int:
    rt = create_runtime()
    try:
        result = await rt.orchestrator.approve_pending(int(args.id))
        _print_json(result)
        return 0
    finally:
        await rt.close()


async def _cmd_reject(args: argparse.Namespace) -> int:
    rt = create_runtime()
    try:
        updated = await rt.orchestrator.reject_pending(int(args.id), reason=args.reason)
        _print_json({"approval": updated})
        return 0
    finally:
        await rt.close()


async def _cmd_market(args: argparse.Namespace) -> int:
    rt = create_runtime()
    try:
        symbols = [s.upper() for s in args.symbols] if args.symbols else None
        markets = await rt.orchestrator.fetch_all_markets(symbols)
        _print_json({"markets": [m.model_dump() for m in markets]})
        return 0
    finally:
        await rt.close()


async def _cmd_decide(args: argparse.Namespace) -> int:
    rt = create_runtime()
    try:
        decision = TradeDecision(
            symbol=args.symbol.upper(),
            action=TradeAction(args.action.upper()),
            usdt_amount=float(args.usdt),
            sell_all=bool(args.sell_all),
            confidence=float(args.confidence),
            reasoning=args.reasoning,
            stop_loss_price=args.stop_loss,
            take_profit_price=args.take_profit,
            source=args.source,
            model_name=args.model_name or args.source,
        )
        result = await rt.orchestrator.submit_decision(decision)
        _print_json(result.model_dump())
        return 0
    finally:
        await rt.close()


async def _cmd_run_cloud(args: argparse.Namespace) -> int:
    rt = create_runtime()
    try:
        symbols = (
            [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
            if args.symbols
            else None
        )
        results = await rt.orchestrator.run_cloud_llm_cycle(symbols=symbols)
        _print_json({"results": [r.model_dump() for r in results]})
        return 0
    finally:
        await rt.close()


async def _cmd_kill_switch(args: argparse.Namespace) -> int:
    rt = create_runtime()
    try:
        active = args.state.lower() == "on"
        reason = args.reason or ("CLI 手動觸發緊急停機" if active else "")
        rt.db.set_kill_switch(active, reason)
        _print_json({"kill_switch": active, "reason": reason if active else ""})
        return 0
    finally:
        await rt.close()


async def _cmd_reset_paper(_args: argparse.Namespace) -> int:
    rt = create_runtime()
    try:
        if rt.settings.trading_mode != "paper":
            print("Error: reset-paper is only allowed in TRADING_MODE=paper.", file=sys.stderr)
            return 1
        rt.db.reset_paper_account(rt.settings.paper_initial_usdt)
        account = await rt.orchestrator.fetch_account(record_snapshot=True)
        _print_json({"status": "reset", "account": account.model_dump()})
        return 0
    finally:
        await rt.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="okx-agent",
        description="OKX Dual-Engine AI Trading Agent CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Show account balances, positions, risk limits, active profile, and pending approvals")
    sub.add_parser("profiles", help="List configured OKX key profiles (masked only, zero secrets)")

    p_app = sub.add_parser("approvals", help="List human-in-the-loop pending trade proposals")
    p_app.add_argument("--all", action="store_true", help="Include already approved/rejected/failed proposals")

    p_approve = sub.add_parser("approve", help="Manually approve and execute a pending trade proposal")
    p_approve.add_argument("id", type=int, help="Pending approval ID")

    p_reject = sub.add_parser("reject", help="Reject a pending trade proposal")
    p_reject.add_argument("id", type=int, help="Pending approval ID")
    p_reject.add_argument("--reason", default="", help="Optional rejection note")

    p_mkt = sub.add_parser("market", help="Fetch live OKX ticker and technical indicators")
    p_mkt.add_argument("symbols", nargs="*", help="Symbols such as BTC-USDT ETH-USDT (defaults to watchlist)")

    p_dec = sub.add_parser("decide", help="Submit a structured trade decision through RiskEngine")
    p_dec.add_argument("--symbol", required=True, help="Symbol e.g. BTC-USDT")
    p_dec.add_argument("--action", required=True, choices=["BUY", "SELL", "HOLD", "buy", "sell", "hold"])
    p_dec.add_argument("--usdt", type=float, default=0.0, help="Order size in USDT")
    p_dec.add_argument("--sell-all", action="store_true", help="Sell entire spot position of symbol")
    p_dec.add_argument("--confidence", type=float, required=True, help="Confidence score 0.0 - 1.0")
    p_dec.add_argument("--reasoning", required=True, help="Analysis rationale")
    p_dec.add_argument("--stop-loss", type=float, default=None, help="Optional stop loss price")
    p_dec.add_argument("--take-profit", type=float, default=None, help="Optional take profit price")
    p_dec.add_argument("--source", default="antigravity", help="Decision source label")
    p_dec.add_argument("--model-name", default="", help="Optional model name")

    p_cloud = sub.add_parser("run-cloud", help="Run one analysis cycle using configured cloud LLM APIs")
    p_cloud.add_argument("--symbols", default=None, help="Comma-separated symbols override")

    p_ks = sub.add_parser("kill-switch", help="Turn global emergency Kill Switch on or off")
    p_ks.add_argument("state", choices=["on", "off"])
    p_ks.add_argument("--reason", default="", help="Reason for activating kill switch")

    sub.add_parser("reset-paper", help="Reset paper trading balances to initial USDT")

    p_web = sub.add_parser("web", help="Launch local Web Dashboard server")
    p_web.add_argument("--host", default=None)
    p_web.add_argument("--port", type=int, default=None)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "web":
        from okx_agent.web.app import run

        run(host=args.host, port=args.port)
        return

    handlers = {
        "status": _cmd_status,
        "profiles": _cmd_profiles,
        "approvals": _cmd_approvals,
        "approve": _cmd_approve,
        "reject": _cmd_reject,
        "market": _cmd_market,
        "decide": _cmd_decide,
        "run-cloud": _cmd_run_cloud,
        "kill-switch": _cmd_kill_switch,
        "reset-paper": _cmd_reset_paper,
    }
    try:
        code = asyncio.run(handlers[args.command](args))
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
    sys.exit(code)


if __name__ == "__main__":
    main()
