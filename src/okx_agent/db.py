"""SQLite persistence for audit logs, orders, paper balances, equity history, and risk state."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from okx_agent.models import (
    ApprovalStatus,
    OrderRecord,
    RiskEvaluation,
    TradeAction,
    TradeDecision,
    utc_now_iso,
)

_UNSET = object()


class Database:
    """Lightweight WAL-mode SQLite ledger shared by CLI, MCP, scheduler, and Web dashboard."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runtime_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS paper_balances (
                    ccy TEXT PRIMARY KEY,
                    quantity REAL NOT NULL,
                    avg_entry_price REAL NOT NULL DEFAULT 0.0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    market_price REAL NOT NULL,
                    action TEXT NOT NULL,
                    usdt_amount REAL NOT NULL,
                    confidence REAL NOT NULL,
                    reasoning TEXT NOT NULL,
                    stop_loss_price REAL,
                    take_profit_price REAL,
                    source TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    risk_approved INTEGER NOT NULL,
                    effective_action TEXT NOT NULL,
                    adjusted_usdt_amount REAL NOT NULL,
                    risk_reasons_json TEXT NOT NULL,
                    risk_checks_json TEXT NOT NULL,
                    order_id TEXT,
                    order_status TEXT,
                    trading_mode TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS orders (
                    order_id TEXT PRIMARY KEY,
                    decision_id INTEGER,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    status TEXT NOT NULL,
                    requested_usdt REAL NOT NULL,
                    filled_qty REAL NOT NULL,
                    filled_price REAL NOT NULL,
                    fee_usdt REAL NOT NULL,
                    trading_mode TEXT NOT NULL,
                    external_order_id TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (decision_id) REFERENCES decisions(id)
                );

                CREATE TABLE IF NOT EXISTS equity_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trading_mode TEXT NOT NULL,
                    total_equity_usdt REAL NOT NULL,
                    available_usdt REAL NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pending_approvals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    decision_id INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    action TEXT NOT NULL,
                    usdt_amount REAL NOT NULL,
                    sell_all INTEGER NOT NULL DEFAULT 0,
                    confidence REAL NOT NULL,
                    strategy_tag TEXT NOT NULL DEFAULT '',
                    holding_horizon TEXT NOT NULL DEFAULT '',
                    reasoning TEXT NOT NULL DEFAULT '',
                    stop_loss_price REAL,
                    take_profit_price REAL,
                    market_price REAL NOT NULL,
                    source TEXT NOT NULL,
                    trading_mode TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    order_id TEXT,
                    resolution_note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    resolved_at TEXT,
                    FOREIGN KEY (decision_id) REFERENCES decisions(id)
                );

                CREATE TABLE IF NOT EXISTS position_guards (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    trading_mode TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    stop_loss_price REAL,
                    take_profit_price REAL,
                    take_profit_sell_pct REAL NOT NULL DEFAULT 0.5,
                    trailing_stop_pct REAL,
                    peak_price REAL NOT NULL DEFAULT 0.0,
                    last_triggered_at TEXT,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(symbol, trading_mode)
                );

                CREATE INDEX IF NOT EXISTS idx_decisions_created ON decisions(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_orders_created ON orders(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_orders_symbol_mode ON orders(symbol, trading_mode, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_equity_mode_created ON equity_snapshots(trading_mode, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_pending_approvals_status_created ON pending_approvals(status, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_position_guards_mode ON position_guards(trading_mode, symbol);
                """
            )

    # --- Runtime key-value state ---

    def get_state(self, key: str, default: str | None = None) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM runtime_state WHERE key = ?", (key,)
            ).fetchone()
            return str(row["value"]) if row is not None else default

    def set_state(self, key: str, value: str) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runtime_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, value, now),
            )

    # --- Kill switch ---

    def get_kill_switch(self) -> tuple[bool, str]:
        active = (self.get_state("kill_switch", "false") or "false").lower() == "true"
        reason = self.get_state("kill_switch_reason", "") or ""
        return active, reason

    def set_kill_switch(self, active: bool, reason: str = "") -> None:
        self.set_state("kill_switch", "true" if active else "false")
        self.set_state("kill_switch_reason", reason if active else "")

    # --- Live risk config overrides ---

    def get_risk_overrides(self) -> dict[str, Any]:
        raw = self.get_state("risk_overrides")
        if not raw:
            return {}
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}

    def update_risk_overrides(self, updates: dict[str, Any]) -> dict[str, Any]:
        current = self.get_risk_overrides()
        for k, v in updates.items():
            if v is not None:
                current[k] = v
        self.set_state("risk_overrides", json.dumps(current))
        return current

    # --- Paper balances ---

    def init_paper_account_if_empty(self, initial_usdt: float) -> None:
        with self._connect() as conn:
            count = conn.execute("SELECT COUNT(*) AS c FROM paper_balances").fetchone()["c"]
            if count == 0:
                now = utc_now_iso()
                conn.execute(
                    "INSERT INTO paper_balances (ccy, quantity, avg_entry_price, updated_at) VALUES (?, ?, ?, ?)",
                    ("USDT", float(initial_usdt), 1.0, now),
                )

    def reset_paper_account(self, initial_usdt: float) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute("DELETE FROM paper_balances")
            conn.execute(
                "INSERT INTO paper_balances (ccy, quantity, avg_entry_price, updated_at) VALUES (?, ?, ?, ?)",
                ("USDT", float(initial_usdt), 1.0, now),
            )

    def get_paper_balances(self) -> dict[str, dict[str, float]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT ccy, quantity, avg_entry_price FROM paper_balances"
            ).fetchall()
            return {
                row["ccy"]: {
                    "quantity": float(row["quantity"]),
                    "avg_entry_price": float(row["avg_entry_price"]),
                }
                for row in rows
            }

    def upsert_paper_balance(self, ccy: str, quantity: float, avg_entry_price: float) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            if quantity <= 1e-12 and ccy != "USDT":
                conn.execute("DELETE FROM paper_balances WHERE ccy = ?", (ccy,))
            else:
                conn.execute(
                    """
                    INSERT INTO paper_balances (ccy, quantity, avg_entry_price, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(ccy) DO UPDATE SET
                        quantity = excluded.quantity,
                        avg_entry_price = excluded.avg_entry_price,
                        updated_at = excluded.updated_at
                    """,
                    (ccy, max(0.0, float(quantity)), float(avg_entry_price), now),
                )

    # --- Decisions & Orders ---

    def record_decision(
        self,
        *,
        symbol: str,
        market_price: float,
        decision: TradeDecision,
        risk: RiskEvaluation,
        trading_mode: str,
        order: OrderRecord | None = None,
    ) -> int:
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO decisions (
                    symbol, market_price, action, usdt_amount, confidence, reasoning,
                    stop_loss_price, take_profit_price, source, model_name,
                    risk_approved, effective_action, adjusted_usdt_amount,
                    risk_reasons_json, risk_checks_json, order_id, order_status,
                    trading_mode, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol,
                    float(market_price),
                    decision.action.value,
                    float(decision.usdt_amount),
                    float(decision.confidence),
                    decision.reasoning,
                    decision.stop_loss_price,
                    decision.take_profit_price,
                    decision.source,
                    decision.model_name,
                    1 if risk.approved else 0,
                    risk.effective_action.value,
                    float(risk.adjusted_usdt_amount),
                    json.dumps(risk.reasons, ensure_ascii=False),
                    json.dumps([c.model_dump() for c in risk.checks], ensure_ascii=False),
                    order.order_id if order else None,
                    order.status.value if order else None,
                    trading_mode,
                    now,
                ),
            )
            decision_id = int(cur.lastrowid)
            if order is not None:
                conn.execute(
                    """
                    INSERT INTO orders (
                        order_id, decision_id, symbol, side, status, requested_usdt,
                        filled_qty, filled_price, fee_usdt, trading_mode,
                        external_order_id, error_message, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        order.order_id,
                        decision_id,
                        order.symbol,
                        order.side.value,
                        order.status.value,
                        float(order.requested_usdt),
                        float(order.filled_qty),
                        float(order.filled_price),
                        float(order.fee_usdt),
                        order.trading_mode,
                        order.external_order_id,
                        order.error_message,
                        order.created_at,
                    ),
                )
            return decision_id

    def list_decisions(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM decisions ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            results: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                item["risk_approved"] = bool(item["risk_approved"])
                item["risk_reasons"] = json.loads(item.pop("risk_reasons_json"))
                item["risk_checks"] = json.loads(item.pop("risk_checks_json"))
                results.append(item)
            return results

    def list_orders(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM orders ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]

    def record_standalone_order(
        self, order: OrderRecord, decision_id: int | None = None
    ) -> None:
        """Persist an order executed asynchronously (e.g. after manual approval) and link to its decision."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO orders (
                    order_id, decision_id, symbol, side, status, requested_usdt,
                    filled_qty, filled_price, fee_usdt, trading_mode,
                    external_order_id, error_message, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order.order_id,
                    decision_id,
                    order.symbol,
                    order.side.value,
                    order.status.value,
                    float(order.requested_usdt),
                    float(order.filled_qty),
                    float(order.filled_price),
                    float(order.fee_usdt),
                    order.trading_mode,
                    order.external_order_id,
                    order.error_message,
                    order.created_at,
                ),
            )
            if decision_id is not None:
                conn.execute(
                    """
                    UPDATE decisions
                    SET order_id = ?, order_status = ?
                    WHERE id = ?
                    """,
                    (order.order_id, order.status.value, int(decision_id)),
                )

    # --- Pending approvals ---

    @staticmethod
    def _row_to_approval(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["sell_all"] = bool(item["sell_all"])
        return item

    def create_pending_approval(
        self,
        *,
        decision_id: int,
        symbol: str,
        action: str | TradeAction,
        usdt_amount: float,
        sell_all: bool = False,
        confidence: float,
        strategy_tag: str = "",
        holding_horizon: str = "",
        reasoning: str = "",
        stop_loss_price: float | None = None,
        take_profit_price: float | None = None,
        market_price: float,
        source: str,
        trading_mode: str,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        action_val = action.value if isinstance(action, TradeAction) else str(action)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO pending_approvals (
                    decision_id, symbol, action, usdt_amount, sell_all, confidence,
                    strategy_tag, holding_horizon, reasoning, stop_loss_price,
                    take_profit_price, market_price, source, trading_mode,
                    status, order_id, resolution_note, created_at, resolved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(decision_id),
                    symbol.upper(),
                    action_val,
                    float(usdt_amount),
                    1 if sell_all else 0,
                    float(confidence),
                    strategy_tag,
                    holding_horizon,
                    reasoning,
                    stop_loss_price,
                    take_profit_price,
                    float(market_price),
                    source,
                    trading_mode,
                    ApprovalStatus.PENDING.value,
                    None,
                    "",
                    now,
                    None,
                ),
            )
            approval_id = int(cur.lastrowid)
            row = conn.execute(
                "SELECT * FROM pending_approvals WHERE id = ?", (approval_id,)
            ).fetchone()
            assert row is not None
            return self._row_to_approval(row)

    def list_pending_approvals(
        self, status: str | ApprovalStatus | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if status is not None:
                status_val = status.value if isinstance(status, ApprovalStatus) else str(status)
                rows = conn.execute(
                    "SELECT * FROM pending_approvals WHERE status = ? ORDER BY id DESC LIMIT ?",
                    (status_val, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM pending_approvals ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_approval(row) for row in rows]

    def get_pending_approval(self, approval_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM pending_approvals WHERE id = ?", (int(approval_id),)
            ).fetchone()
            return self._row_to_approval(row) if row is not None else None

    def resolve_pending_approval(
        self,
        approval_id: int,
        status: str | ApprovalStatus,
        *,
        order_id: str | None = None,
        note: str = "",
    ) -> dict[str, Any] | None:
        now = utc_now_iso()
        status_val = status.value if isinstance(status, ApprovalStatus) else str(status)
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE pending_approvals
                SET status = ?,
                    order_id = COALESCE(?, order_id),
                    resolution_note = ?,
                    resolved_at = ?
                WHERE id = ?
                """,
                (status_val, order_id, note, now, int(approval_id)),
            )
            row = conn.execute(
                "SELECT * FROM pending_approvals WHERE id = ?", (int(approval_id),)
            ).fetchone()
            return self._row_to_approval(row) if row is not None else None

    def count_executed_orders_today(self, trading_mode: str) -> int:
        today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS c FROM orders
                WHERE trading_mode = ?
                  AND status IN ('FILLED', 'SUBMITTED')
                  AND created_at LIKE ?
                """,
                (trading_mode, f"{today_prefix}%"),
            ).fetchone()
            return int(row["c"]) if row else 0

    def last_executed_order_time(self, symbol: str, trading_mode: str) -> datetime | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT created_at FROM orders
                WHERE symbol = ?
                  AND trading_mode = ?
                  AND status IN ('FILLED', 'SUBMITTED')
                ORDER BY created_at DESC LIMIT 1
                """,
                (symbol, trading_mode),
            ).fetchone()
            if not row:
                return None
            return datetime.fromisoformat(str(row["created_at"]))

    # --- Equity snapshots & daily PnL baseline ---

    def get_or_init_daily_baseline(self, trading_mode: str, current_equity_usdt: float) -> float:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        key = f"daily_baseline:{trading_mode}:{today}"
        existing = self.get_state(key)
        if existing is not None:
            return float(existing)
        self.set_state(key, f"{current_equity_usdt:.6f}")
        return float(current_equity_usdt)

    def record_equity_snapshot(
        self, trading_mode: str, total_equity_usdt: float, available_usdt: float
    ) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO equity_snapshots (trading_mode, total_equity_usdt, available_usdt, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (trading_mode, float(total_equity_usdt), float(available_usdt), now),
            )

    def list_equity_snapshots(self, trading_mode: str, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT total_equity_usdt, available_usdt, created_at
                FROM equity_snapshots
                WHERE trading_mode = ?
                ORDER BY id DESC LIMIT ?
                """,
                (trading_mode, limit),
            ).fetchall()
            return list(reversed([dict(row) for row in rows]))

    # --- Symbol orders lookup ---

    def list_orders_for_symbol(
        self, symbol: str, trading_mode: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM orders
                WHERE symbol = ? AND trading_mode = ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (symbol.upper(), trading_mode, limit),
            ).fetchall()
            return [dict(row) for row in rows]

    # --- Position TP/SL & Trailing Stop Guards ---

    @staticmethod
    def _row_to_guard(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["enabled"] = bool(item["enabled"])
        return item

    def upsert_position_guard(
        self,
        *,
        symbol: str,
        trading_mode: str,
        enabled: bool = True,
        stop_loss_price: float | None = None,
        take_profit_price: float | None = None,
        take_profit_sell_pct: float = 0.5,
        trailing_stop_pct: float | None = None,
        peak_price: float = 0.0,
        note: str = "",
    ) -> dict[str, Any]:
        sym = symbol.upper()
        now = utc_now_iso()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT peak_price FROM position_guards WHERE symbol = ? AND trading_mode = ?",
                (sym, trading_mode),
            ).fetchone()
            effective_peak = max(
                float(peak_price or 0.0),
                float(existing["peak_price"] or 0.0) if existing is not None else 0.0,
            )
            conn.execute(
                """
                INSERT INTO position_guards (
                    symbol, trading_mode, enabled, stop_loss_price, take_profit_price,
                    take_profit_sell_pct, trailing_stop_pct, peak_price,
                    last_triggered_at, note, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)
                ON CONFLICT(symbol, trading_mode) DO UPDATE SET
                    enabled = excluded.enabled,
                    stop_loss_price = excluded.stop_loss_price,
                    take_profit_price = excluded.take_profit_price,
                    take_profit_sell_pct = excluded.take_profit_sell_pct,
                    trailing_stop_pct = excluded.trailing_stop_pct,
                    peak_price = excluded.peak_price,
                    note = excluded.note,
                    updated_at = excluded.updated_at
                """,
                (
                    sym,
                    trading_mode,
                    1 if enabled else 0,
                    stop_loss_price,
                    take_profit_price,
                    float(take_profit_sell_pct),
                    trailing_stop_pct,
                    effective_peak,
                    note,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM position_guards WHERE symbol = ? AND trading_mode = ?",
                (sym, trading_mode),
            ).fetchone()
            assert row is not None
            return self._row_to_guard(row)

    def list_position_guards(self, trading_mode: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM position_guards
                WHERE trading_mode = ?
                ORDER BY enabled DESC, symbol ASC
                """,
                (trading_mode,),
            ).fetchall()
            return [self._row_to_guard(row) for row in rows]

    def get_position_guard(self, symbol: str, trading_mode: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM position_guards WHERE symbol = ? AND trading_mode = ?",
                (symbol.upper(), trading_mode),
            ).fetchone()
            return self._row_to_guard(row) if row is not None else None

    def delete_position_guard(self, symbol: str, trading_mode: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM position_guards WHERE symbol = ? AND trading_mode = ?",
                (symbol.upper(), trading_mode),
            )
            return cur.rowcount > 0

    def update_position_guard_runtime(
        self,
        symbol: str,
        trading_mode: str,
        *,
        peak_price: Any = _UNSET,
        enabled: Any = _UNSET,
        take_profit_price: Any = _UNSET,
        last_triggered_at: Any = _UNSET,
    ) -> dict[str, Any] | None:
        fields: list[str] = []
        params: list[Any] = []
        if peak_price is not _UNSET:
            fields.append("peak_price = ?")
            params.append(float(peak_price))
        if enabled is not _UNSET:
            fields.append("enabled = ?")
            params.append(1 if enabled else 0)
        if take_profit_price is not _UNSET:
            fields.append("take_profit_price = ?")
            params.append(take_profit_price)
        if last_triggered_at is not _UNSET:
            fields.append("last_triggered_at = ?")
            params.append(last_triggered_at)

        if not fields:
            return self.get_position_guard(symbol, trading_mode)

        fields.append("updated_at = ?")
        params.append(utc_now_iso())
        params.extend([symbol.upper(), trading_mode])

        with self._connect() as conn:
            conn.execute(
                f"UPDATE position_guards SET {', '.join(fields)} WHERE symbol = ? AND trading_mode = ?",
                tuple(params),
            )
            row = conn.execute(
                "SELECT * FROM position_guards WHERE symbol = ? AND trading_mode = ?",
                (symbol.upper(), trading_mode),
            ).fetchone()
            return self._row_to_guard(row) if row is not None else None
