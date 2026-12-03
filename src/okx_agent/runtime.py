"""Lean zero-key runtime wiring public OKX market telemetry with the local SQLite ledger."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date
from typing import Any

from okx_agent.calculator import (
    calculate_principal_recovery,
    classify_btc_regime,
    compute_7d_high_low,
    detect_order_touch,
    evaluate_staking,
    evaluate_volatility_radar,
)
from okx_agent.config import Settings, load_settings
from okx_agent.db import Database
from okx_agent.exchange import PublicExchangeAdapter, build_public_client
from okx_agent.market.indicators import compute_indicators
from okx_agent.models import utc_now_iso


@dataclass
class AppRuntime:
    settings: Settings
    db: Database
    client: PublicExchangeAdapter

    async def build_dashboard_snapshot(self, *, today: date | None = None) -> dict[str, Any]:
        """Fetch live BTC/MERL public telemetry and merge with local SQLite ledger & calculators."""
        btc_ticker, btc_1d, btc_4h, merl_ticker = await asyncio.gather(
            self.client.get_ticker("BTC-USDT"),
            self.client.get_candles("BTC-USDT", bar="1D", limit=240),
            self.client.get_candles("BTC-USDT", bar="4H", limit=180),
            self.client.get_ticker("MERL-USDT"),
        )

        indicators_1d = compute_indicators(btc_1d, bar="1D")
        indicators_4h = compute_indicators(btc_4h, bar="4H")
        high_7d, low_7d = compute_7d_high_low(btc_1d, btc_ticker)

        regime = classify_btc_regime(
            current_price=btc_ticker.last,
            ema_200_1d=indicators_1d.ema_200,
            drawdown_90d_pct=indicators_1d.drawdown_from_high_pct,
            rsi_4h=indicators_4h.rsi_14,
        )
        radar = evaluate_volatility_radar(
            change_24h_pct=btc_ticker.change_24h_pct,
            rsi_4h=indicators_4h.rsi_14,
            high_7d=high_7d,
            low_7d=low_7d,
        )

        portfolios = self.db.list_portfolios()
        all_orders = self.db.list_limit_orders()
        orders_by_account: dict[str, list[dict[str, Any]]] = {p.account_id: [] for p in portfolios}

        for order in all_orders:
            dist_pct = (
                round(((order.order_price - btc_ticker.last) / btc_ticker.last) * 100.0, 2)
                if btc_ticker.last > 0
                else 0.0
            )
            touch = detect_order_touch(
                side=order.side,
                order_price=order.order_price,
                high_7d=high_7d,
                low_7d=low_7d,
                is_active=order.is_active,
            )
            recovery = None
            if order.side == "SELL" and order.cost_usdt > 0 and order.current_qty > 0:
                recovery = calculate_principal_recovery(
                    cost_usdt=order.cost_usdt,
                    original_qty=order.current_qty,
                    target_price=order.order_price,
                    fee_rate=self.settings.fee_rate,
                ).model_dump()

            orders_by_account.setdefault(order.account_id, []).append(
                {
                    **order.model_dump(),
                    "distance_pct": dist_pct,
                    "touch": touch.model_dump(),
                    "recovery": recovery,
                }
            )

        accounts_payload: list[dict[str, Any]] = []
        for p in portfolios:
            acct_orders = orders_by_account.get(p.account_id, [])
            active_orders = [o for o in acct_orders if o["is_active"]]
            touched_count = sum(1 for o in active_orders if o["touch"]["touched"])
            total_value_usdt = round(p.total_btc * btc_ticker.last + p.cash_usdt, 2)
            accounts_payload.append(
                {
                    **p.model_dump(),
                    "btc_value_usdt": round(p.total_btc * btc_ticker.last, 2),
                    "total_value_usdt": total_value_usdt,
                    "active_order_count": len(active_orders),
                    "touched_order_count": touched_count,
                    "orders": acct_orders,
                }
            )

        staking_rec = self.db.get_staking("MERL-USDT")
        staking_val = evaluate_staking(staking_rec, merl_ticker.last, today=today)

        return {
            "mode": "zero-key-public",
            "fee_rate": self.settings.fee_rate,
            "fetched_at": utc_now_iso(),
            "btc": {
                "ticker": btc_ticker.model_dump(),
                "indicators_1d": indicators_1d.model_dump(),
                "indicators_4h": indicators_4h.model_dump(),
                "high_7d": high_7d,
                "low_7d": low_7d,
                "regime": regime.model_dump(),
                "radar": radar.model_dump(),
            },
            "accounts": accounts_payload,
            "merl": {
                "ticker": merl_ticker.model_dump(),
                "staking": staking_val.model_dump(),
            },
        }

    async def close(self) -> None:
        await self.client.close()


def create_runtime(
    settings: Settings | None = None,
    *,
    client: PublicExchangeAdapter | None = None,
) -> AppRuntime:
    """Create a zero-key runtime backed by SQLite and OKX public endpoints."""
    cfg = settings or load_settings()
    db = Database(cfg.resolved_db_path)
    market_client = client or build_public_client(cfg)
    return AppRuntime(settings=cfg, db=db, client=market_client)
