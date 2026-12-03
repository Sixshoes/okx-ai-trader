"""Lean Zero-Key CLI for PokéTrade OKX (status, calc, web)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

from okx_agent.calculator import calculate_principal_recovery
from okx_agent.runtime import create_runtime


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def format_status_report(snapshot: dict[str, Any]) -> str:
    """Format the 3-section Traditional Chinese weekly ledger & market report."""
    btc = snapshot["btc"]
    ticker = btc["ticker"]
    ind1d = btc["indicators_1d"]
    regime = btc["regime"]
    radar = btc["radar"]
    merl = snapshot["merl"]
    staking = merl["staking"]

    lines: list[str] = []
    lines.append("=================================================================")
    lines.append("【一、牛熊趨勢 ＆ 暴跌暴漲雷達】")
    lines.append("=================================================================")
    lines.append(
        f"BTC-USDT 現價: ${ticker['last']:,.2f} (24h: {ticker['change_24h_pct']:+.2f}%) | "
        f"近 7 日區間: ${btc['low_7d']:,.2f} ~ ${btc['high_7d']:,.2f}"
    )
    lines.append(
        f"1D EMA 200: ${ind1d['ema_200']:,.2f} (乖離 {regime['dist_ema200_pct']:+.2f}%) | "
        f"90 日高點回撤: {ind1d['drawdown_from_high_pct']:+.2f}% | 4H RSI(14): {btc['indicators_4h']['rsi_14']:.1f}"
    )
    lines.append(f"趨勢定調: {regime['label']}")
    radar_prefix = "[警示]" if radar["alert"] else "[平穩]"
    radar_reason_txt = f" ({'；'.join(radar['reasons'])})" if radar["reasons"] else ""
    lines.append(f"波動雷達: {radar_prefix} {radar['label']}{radar_reason_txt}")
    lines.append("")

    lines.append("=================================================================")
    lines.append("【二、雙人倉位與掛單算單表】")
    lines.append("=================================================================")
    for acc in snapshot["accounts"]:
        lines.append(
            f"\n[{acc['display_name']} ({acc['account_id']})] "
            f"總持倉: {acc['total_btc']:.8f} BTC | 掛單凍結: {acc['frozen_btc']:.8f} BTC | "
            f"永久底倉: {acc['permanent_btc']:.8f} BTC | 現金尾倉: ${acc['cash_usdt']:.2f} USDT"
        )
        active_orders = [o for o in acc["orders"] if o["is_active"]]
        if not active_orders:
            lines.append("  (目前無啟用中掛單)")
            continue
        for idx, o in enumerate(active_orders, start=1):
            note_txt = f" ({o['note']})" if o["note"] else ""
            dist_txt = f"{o['distance_pct']:+.2f}%"
            rec = o.get("recovery")
            if rec and rec["valid"]:
                rec_txt = (
                    f"建議改填賣 {rec['suggested_sell_qty']:.8f} BTC "
                    f"-> 多留免費 +{rec['free_btc']:.8f} BTC ({rec['keep_pct']:.1f}%)"
                )
            elif rec:
                rec_txt = f"[警告] {rec['warning']}"
            else:
                rec_txt = "BUY 低吸單"
            touch_txt = f"  {o['touch']['message']}" if o["touch"]["touched"] else ""
            lines.append(
                f"  {idx}. [{o['side']}] ${o['order_price']:,.2f} ({dist_txt}) | "
                f"現掛 {o['current_qty']:.8f} BTC (本金 ${o['cost_usdt']:.2f}){note_txt} | "
                f"{rec_txt}{touch_txt}"
            )

    lines.append("")
    lines.append("=================================================================")
    lines.append("【三、MERL 質押一行巡檢】")
    lines.append("=================================================================")
    days_txt = (
        f"倒數 {staking['days_until_unlock']} 天"
        if staking["days_until_unlock"] >= 0
        else f"已到期 {abs(staking['days_until_unlock'])} 天"
    )
    lines.append(
        f"MERL-USDT 現價: ${staking['current_price']:.6f} (24h: {merl['ticker']['change_24h_pct']:+.2f}%) | "
        f"質押: {staking['total_qty']:,.0f} 顆 (均價 ${staking['avg_cost']:.4f}) | "
        f"總現值: ${staking['total_value_usd']:,.2f} USD ({staking['unrealized_pnl_pct']:+.2f}%) | "
        f"首筆解鎖 {staking['first_unlock_date']} ({staking['first_unlock_qty']:,.0f} 顆 / {days_txt})"
    )
    return "\n".join(lines)


async def _cmd_status(args: argparse.Namespace) -> int:
    rt = create_runtime()
    try:
        snapshot = await rt.build_dashboard_snapshot()
        if args.json:
            _print_json(snapshot)
        else:
            print(format_status_report(snapshot))
        return 0
    finally:
        await rt.close()


def _cmd_calc(args: argparse.Namespace) -> int:
    result = calculate_principal_recovery(
        cost_usdt=float(args.cost),
        original_qty=float(args.qty),
        target_price=float(args.target),
        fee_rate=float(args.fee),
        entry_price=args.entry,
    )
    if args.json:
        _print_json(result.model_dump())
        return 0 if result.valid else 1

    if not result.valid:
        print(f"[違反不賣虧或無法回本] {result.warning}")
        print(
            f"隱含買入價: ${result.implied_entry_price:,.2f} | "
            f"含費保本價: ${result.breakeven_price:,.2f} | "
            f"目標止盈價: ${result.target_price:,.2f}"
        )
        return 1

    print("=== 回本留幣鉛筆試算結果 ===")
    print(f"投入本金       : {result.cost_usdt:,.2f} USDT")
    print(f"原買入顆數     : {result.original_qty:.8f} BTC")
    print(f"目標止盈價     : {result.target_price:,.2f} USDT (手續費率 {result.fee_rate * 100:.2f}%)")
    print(f"隱含買入 / 保本: ${result.implied_entry_price:,.2f} / ${result.breakeven_price:,.2f}")
    print(f"建議改單賣出   : {result.suggested_sell_qty:.8f} BTC")
    print(f"免費留存底倉   : {result.free_btc:.8f} BTC (留存比例 {result.keep_pct:.2f}%)")
    print(f"扣費實拿回本   : {result.net_usdt_recovered:,.4f} USDT")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="okx-agent",
        description="PokéTrade OKX 零金鑰雙人現貨屯幣看板與算單助手",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="抓取 OKX 公開行情與本機雙人帳本，輸出三段式巡檢週報")
    p_status.add_argument("--json", action="store_true", help="以 JSON 格式輸出完整報表")

    p_calc = sub.add_parser("calc", help="回本留幣鉛筆試算（含 0.1%% 手續費無條件進位至小數第 8 位）")
    p_calc.add_argument("--cost", type=float, required=True, help="投入本金 USDT")
    p_calc.add_argument("--qty", type=float, required=True, help="原買入顆數 BTC")
    p_calc.add_argument("--target", type=float, required=True, help="目標止盈賣出價 USDT")
    p_calc.add_argument("--fee", type=float, default=0.001, help="手續費率（預設 0.001）")
    p_calc.add_argument("--entry", type=float, default=None, help="選填買入單價供不賣虧檢查")
    p_calc.add_argument("--json", action="store_true", help="以 JSON 格式輸出試算結果")

    p_web = sub.add_parser("web", help="啟動本地 PokéTrade 雙人現貨看板")
    p_web.add_argument("--host", default=None, help="監聽位址（預設 127.0.0.1）")
    p_web.add_argument("--port", type=int, default=None, help="監聽埠號（預設 8000）")

    return parser


def main(argv: list[str] | None = None) -> None:
    _configure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "web":
        from okx_agent.web.app import run

        run(host=args.host, port=args.port)
        return

    if args.command == "calc":
        try:
            code = _cmd_calc(args)
        except Exception as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            sys.exit(1)
        sys.exit(code)

    try:
        code = asyncio.run(_cmd_status(args))
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
    sys.exit(code)


if __name__ == "__main__":
    main()
