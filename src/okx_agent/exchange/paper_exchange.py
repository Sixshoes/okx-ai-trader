"""Local paper-trading exchange powered by live OKX public market prices."""

from __future__ import annotations

import uuid

from okx_agent.db import Database
from okx_agent.exchange.base import ExchangeAdapter
from okx_agent.exchange.okx_client import OKXClient
from okx_agent.models import (
    AccountSnapshot,
    Candle,
    InstrumentType,
    OrderRecord,
    OrderStatus,
    SpotPosition,
    TickerSnapshot,
    TradeAction,
)


class PaperExchange(ExchangeAdapter):
    """Simulates Spot market execution locally in SQLite while pulling real OKX market data."""

    def __init__(
        self,
        *,
        db: Database,
        market_client: OKXClient,
        initial_usdt: float = 10000.0,
        fee_rate: float = 0.001,
    ) -> None:
        self.db = db
        self.market_client = market_client
        self.initial_usdt = initial_usdt
        self.fee_rate = fee_rate
        self.trading_mode = "paper"
        self.instrument_type = InstrumentType.SPOT
        self.db.init_paper_account_if_empty(initial_usdt)

    async def close(self) -> None:
        await self.market_client.close()

    async def get_ticker(self, symbol: str) -> TickerSnapshot:
        return await self.market_client.get_ticker(symbol)

    async def get_candles(self, symbol: str, bar: str = "1H", limit: int = 120) -> list[Candle]:
        return await self.market_client.get_candles(symbol, bar=bar, limit=limit)

    async def get_account_snapshot(self, watchlist: list[str]) -> AccountSnapshot:
        balances = self.db.get_paper_balances()
        available_usdt = balances.get("USDT", {}).get("quantity", 0.0)
        positions: list[SpotPosition] = []
        total_positions_value = 0.0

        for ccy, bal in balances.items():
            if ccy == "USDT":
                continue
            qty = bal["quantity"]
            if qty <= 1e-10:
                continue
            symbol = f"{ccy}-USDT"
            avg_entry = bal["avg_entry_price"]
            try:
                ticker = await self.get_ticker(symbol)
                mark_price = ticker.last
            except Exception:
                mark_price = avg_entry
            mkt_val = qty * mark_price
            total_positions_value += mkt_val
            unrealized = (mark_price - avg_entry) * qty if avg_entry > 0 else 0.0
            unrealized_pct = ((mark_price - avg_entry) / avg_entry * 100.0) if avg_entry > 0 else 0.0
            positions.append(
                SpotPosition(
                    symbol=symbol,
                    base_ccy=ccy,
                    quantity=round(qty, 8),
                    avg_entry_price=round(avg_entry, 6),
                    mark_price=round(mark_price, 6),
                    market_value_usdt=round(mkt_val, 2),
                    unrealized_pnl_usdt=round(unrealized, 2),
                    unrealized_pnl_pct=round(unrealized_pct, 2),
                )
            )

        total_equity = available_usdt + total_positions_value
        baseline = self.db.get_or_init_daily_baseline(self.trading_mode, total_equity)
        daily_pnl = total_equity - baseline
        daily_pnl_pct = (daily_pnl / baseline * 100.0) if baseline > 0 else 0.0

        return AccountSnapshot(
            trading_mode=self.trading_mode,
            total_equity_usdt=round(total_equity, 2),
            available_usdt=round(available_usdt, 2),
            positions=positions,
            daily_start_equity_usdt=round(baseline, 2),
            daily_pnl_usdt=round(daily_pnl, 2),
            daily_pnl_pct=round(daily_pnl_pct, 2),
        )

    async def place_spot_market_order(
        self,
        symbol: str,
        side: TradeAction,
        usdt_amount: float,
        sell_all: bool = False,
    ) -> OrderRecord:
        inst_id = symbol.upper()
        base_ccy = inst_id.split("-")[0]
        order_id = f"paper_{uuid.uuid4().hex[:12]}"

        if side not in (TradeAction.BUY, TradeAction.SELL):
            return OrderRecord(
                order_id=order_id,
                symbol=inst_id,
                side=side,
                status=OrderStatus.SKIPPED,
                trading_mode=self.trading_mode,
            )

        ticker = await self.get_ticker(inst_id)
        price = ticker.ask if (side == TradeAction.BUY and ticker.ask > 0) else (
            ticker.bid if (side == TradeAction.SELL and ticker.bid > 0) else ticker.last
        )
        if price <= 0:
            return OrderRecord(
                order_id=order_id,
                symbol=inst_id,
                side=side,
                status=OrderStatus.FAILED,
                requested_usdt=usdt_amount,
                trading_mode=self.trading_mode,
                error_message=f"Invalid market price for {inst_id}",
            )

        balances = self.db.get_paper_balances()
        usdt_bal = balances.get("USDT", {}).get("quantity", 0.0)
        base_info = balances.get(base_ccy, {"quantity": 0.0, "avg_entry_price": 0.0})
        base_qty = base_info["quantity"]
        base_avg = base_info["avg_entry_price"]

        if side == TradeAction.BUY:
            if usdt_amount <= 0 or usdt_amount > usdt_bal:
                return OrderRecord(
                    order_id=order_id,
                    symbol=inst_id,
                    side=side,
                    status=OrderStatus.FAILED,
                    requested_usdt=usdt_amount,
                    trading_mode=self.trading_mode,
                    error_message=f"Insufficient paper USDT balance ({usdt_bal:.2f} < {usdt_amount:.2f}).",
                )
            fee_usdt = usdt_amount * self.fee_rate
            net_spend = usdt_amount - fee_usdt
            bought_qty = net_spend / price
            new_qty = base_qty + bought_qty
            new_avg = (
                (base_qty * base_avg + bought_qty * price) / new_qty if new_qty > 0 else price
            )
            self.db.upsert_paper_balance("USDT", usdt_bal - usdt_amount, 1.0)
            self.db.upsert_paper_balance(base_ccy, new_qty, new_avg)
            return OrderRecord(
                order_id=order_id,
                symbol=inst_id,
                side=side,
                status=OrderStatus.FILLED,
                requested_usdt=round(usdt_amount, 2),
                filled_qty=round(bought_qty, 8),
                filled_price=round(price, 6),
                fee_usdt=round(fee_usdt, 4),
                trading_mode=self.trading_mode,
                external_order_id=order_id,
            )

        # SELL
        if base_qty <= 1e-10:
            return OrderRecord(
                order_id=order_id,
                symbol=inst_id,
                side=side,
                status=OrderStatus.FAILED,
                requested_usdt=usdt_amount,
                trading_mode=self.trading_mode,
                error_message=f"No {base_ccy} position available to sell.",
            )

        sell_qty = base_qty if sell_all else min(base_qty, usdt_amount / price)
        gross_usdt = sell_qty * price
        fee_usdt = gross_usdt * self.fee_rate
        net_usdt = gross_usdt - fee_usdt
        remaining_qty = max(0.0, base_qty - sell_qty)

        self.db.upsert_paper_balance("USDT", usdt_bal + net_usdt, 1.0)
        self.db.upsert_paper_balance(base_ccy, remaining_qty, base_avg if remaining_qty > 1e-10 else 0.0)
        return OrderRecord(
            order_id=order_id,
            symbol=inst_id,
            side=side,
            status=OrderStatus.FILLED,
            requested_usdt=round(gross_usdt, 2),
            filled_qty=round(sell_qty, 8),
            filled_price=round(price, 6),
            fee_usdt=round(fee_usdt, 4),
            trading_mode=self.trading_mode,
            external_order_id=order_id,
        )
