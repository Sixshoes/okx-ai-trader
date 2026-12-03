"""Lightweight SQLite dual-person spot ledger with first-run seed data."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from okx_agent.models import (
    LimitOrderRecord,
    PortfolioSummary,
    StakingTrackerRecord,
    utc_now_iso,
)

_SEED_PORTFOLIOS = (
    ("mine", "我的帳戶", 0.00196203, 4.06),
    ("gf", "阿朵帳戶", 0.00114056, 2.28),
)

_SEED_ORDERS = (
    # mine (5 BTC sell orders)
    ("mine", "BTC-USDT", "SELL", 73500.0, 0.00006786, 4.50, "66,250 買單"),
    ("mine", "BTC-USDT", "SELL", 77800.0, 0.00013698, 10.00, "73,000 買單"),
    ("mine", "BTC-USDT", "SELL", 81800.0, 0.00015686, 12.00, "76,500 買單"),
    ("mine", "BTC-USDT", "SELL", 87000.0, 0.00048016, 39.56, ""),
    ("mine", "BTC-USDT", "SELL", 92000.0, 0.00033612, 27.69, ""),
    # gf (5 BTC sell orders)
    ("gf", "BTC-USDT", "SELL", 72800.0, 0.00006790, 4.50, "66,200 買單"),
    ("gf", "BTC-USDT", "SELL", 75800.0, 0.00006720, 4.50, "66,820 買單"),
    ("gf", "BTC-USDT", "SELL", 81800.0, 0.00033053, 25.29, "76,500 買單"),
    ("gf", "BTC-USDT", "SELL", 84500.0, 0.00031400, 25.06, "79,800 買單"),
    ("gf", "BTC-USDT", "SELL", 87000.0, 0.00018000, 14.50, ""),
)

_SEED_STAKING = (
    "MERL-USDT",
    26000.0,
    0.0228,
    "2027-01-19",
    2000.0,
    "首筆 2,000 顆解鎖",
)


class Database:
    """WAL-mode SQLite ledger for dual-person portfolios, limit orders, and MERL staking."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._seed_defaults_if_empty()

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
                CREATE TABLE IF NOT EXISTS portfolios (
                    account_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    total_btc REAL NOT NULL,
                    cash_usdt REAL NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS limit_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    symbol TEXT NOT NULL DEFAULT 'BTC-USDT',
                    side TEXT NOT NULL CHECK(side IN ('BUY', 'SELL')),
                    order_price REAL NOT NULL,
                    current_qty REAL NOT NULL,
                    cost_usdt REAL NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(account_id) REFERENCES portfolios(account_id)
                );

                CREATE TABLE IF NOT EXISTS staking_tracker (
                    symbol TEXT PRIMARY KEY,
                    total_qty REAL NOT NULL,
                    avg_cost REAL NOT NULL,
                    first_unlock_date TEXT NOT NULL,
                    first_unlock_qty REAL NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_limit_orders_account_active
                    ON limit_orders(account_id, is_active, order_price);
                """
            )

    def _seed_defaults_if_empty(self) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            p_count = conn.execute("SELECT COUNT(*) AS c FROM portfolios").fetchone()["c"]
            if p_count == 0:
                for account_id, display_name, total_btc, cash_usdt in _SEED_PORTFOLIOS:
                    conn.execute(
                        """
                        INSERT INTO portfolios (account_id, display_name, total_btc, cash_usdt, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (account_id, display_name, total_btc, cash_usdt, now),
                    )
                for account_id, symbol, side, price, qty, cost, note in _SEED_ORDERS:
                    conn.execute(
                        """
                        INSERT INTO limit_orders (
                            account_id, symbol, side, order_price, current_qty,
                            cost_usdt, note, is_active, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                        """,
                        (account_id, symbol, side, price, qty, cost, note, now, now),
                    )

            s_count = conn.execute("SELECT COUNT(*) AS c FROM staking_tracker").fetchone()["c"]
            if s_count == 0:
                sym, total_qty, avg_cost, unlock_date, unlock_qty, note = _SEED_STAKING
                conn.execute(
                    """
                    INSERT INTO staking_tracker (
                        symbol, total_qty, avg_cost, first_unlock_date,
                        first_unlock_qty, note, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (sym, total_qty, avg_cost, unlock_date, unlock_qty, note, now),
                )

    @staticmethod
    def _row_to_order(row: sqlite3.Row) -> LimitOrderRecord:
        return LimitOrderRecord(
            id=int(row["id"]),
            account_id=str(row["account_id"]),
            symbol=str(row["symbol"]),
            side=str(row["side"]).upper(),  # type: ignore[arg-type]
            order_price=float(row["order_price"]),
            current_qty=float(row["current_qty"]),
            cost_usdt=float(row["cost_usdt"]),
            note=str(row["note"]),
            is_active=bool(row["is_active"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _build_portfolio_summary(conn: sqlite3.Connection, row: sqlite3.Row) -> PortfolioSummary:
        account_id = str(row["account_id"])
        frozen_row = conn.execute(
            """
            SELECT COALESCE(SUM(current_qty), 0.0) AS frozen
            FROM limit_orders
            WHERE account_id = ? AND is_active = 1 AND side = 'SELL'
            """,
            (account_id,),
        ).fetchone()
        total_btc = round(float(row["total_btc"]), 8)
        frozen_btc = round(float(frozen_row["frozen"]) if frozen_row else 0.0, 8)
        permanent_btc = round(total_btc - frozen_btc, 8)
        return PortfolioSummary(
            account_id=account_id,
            display_name=str(row["display_name"]),
            total_btc=total_btc,
            cash_usdt=round(float(row["cash_usdt"]), 2),
            frozen_btc=frozen_btc,
            permanent_btc=permanent_btc,
            updated_at=str(row["updated_at"]),
        )

    # --- Portfolios ---

    def list_portfolios(self) -> list[PortfolioSummary]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM portfolios
                ORDER BY CASE account_id WHEN 'mine' THEN 0 WHEN 'gf' THEN 1 ELSE 2 END, account_id
                """
            ).fetchall()
            return [self._build_portfolio_summary(conn, r) for r in rows]

    def get_portfolio(self, account_id: str) -> PortfolioSummary | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM portfolios WHERE account_id = ?", (account_id,)
            ).fetchone()
            return self._build_portfolio_summary(conn, row) if row is not None else None

    def update_portfolio(
        self,
        account_id: str,
        *,
        total_btc: float | None = None,
        cash_usdt: float | None = None,
        display_name: str | None = None,
    ) -> PortfolioSummary:
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM portfolios WHERE account_id = ?", (account_id,)
            ).fetchone()
            if existing is None:
                raise ValueError(f"找不到帳戶：{account_id}")

            new_btc = float(existing["total_btc"]) if total_btc is None else max(0.0, float(total_btc))
            new_cash = float(existing["cash_usdt"]) if cash_usdt is None else max(0.0, float(cash_usdt))
            new_name = (
                str(existing["display_name"])
                if display_name is None or not display_name.strip()
                else display_name.strip()
            )
            now = utc_now_iso()
            conn.execute(
                """
                UPDATE portfolios
                SET display_name = ?, total_btc = ?, cash_usdt = ?, updated_at = ?
                WHERE account_id = ?
                """,
                (new_name, round(new_btc, 8), round(new_cash, 2), now, account_id),
            )
            row = conn.execute(
                "SELECT * FROM portfolios WHERE account_id = ?", (account_id,)
            ).fetchone()
            assert row is not None
            return self._build_portfolio_summary(conn, row)

    # --- Limit Orders ---

    def list_limit_orders(
        self,
        account_id: str | None = None,
        *,
        active_only: bool = False,
        symbol: str | None = None,
    ) -> list[LimitOrderRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if account_id is not None:
            clauses.append("account_id = ?")
            params.append(account_id)
        if active_only:
            clauses.append("is_active = 1")
        if symbol is not None:
            clauses.append("symbol = ?")
            params.append(symbol.upper())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM limit_orders
                {where_sql}
                ORDER BY is_active DESC, order_price ASC, id ASC
                """,
                tuple(params),
            ).fetchall()
            return [self._row_to_order(r) for r in rows]

    def get_limit_order(self, order_id: int) -> LimitOrderRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM limit_orders WHERE id = ?", (int(order_id),)
            ).fetchone()
            return self._row_to_order(row) if row is not None else None

    def create_limit_order(
        self,
        *,
        account_id: str,
        side: str,
        order_price: float,
        current_qty: float,
        cost_usdt: float,
        note: str = "",
        symbol: str = "BTC-USDT",
    ) -> LimitOrderRecord:
        norm_side = side.strip().upper()
        if norm_side not in ("BUY", "SELL"):
            raise ValueError("掛單方向 side 僅支援 BUY 或 SELL。")
        if order_price <= 0 or current_qty <= 0 or cost_usdt < 0:
            raise ValueError("掛單價格與顆數必須大於 0，投入本金不可為負數。")

        now = utc_now_iso()
        with self._connect() as conn:
            p = conn.execute(
                "SELECT account_id FROM portfolios WHERE account_id = ?", (account_id,)
            ).fetchone()
            if p is None:
                raise ValueError(f"找不到帳戶：{account_id}")
            cur = conn.execute(
                """
                INSERT INTO limit_orders (
                    account_id, symbol, side, order_price, current_qty,
                    cost_usdt, note, is_active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    account_id,
                    symbol.strip().upper() or "BTC-USDT",
                    norm_side,
                    float(order_price),
                    round(float(current_qty), 8),
                    round(float(cost_usdt), 4),
                    note.strip(),
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM limit_orders WHERE id = ?", (int(cur.lastrowid),)
            ).fetchone()
            assert row is not None
            return self._row_to_order(row)

    def update_limit_order(
        self,
        order_id: int,
        *,
        side: str | None = None,
        order_price: float | None = None,
        current_qty: float | None = None,
        cost_usdt: float | None = None,
        note: str | None = None,
        is_active: bool | None = None,
    ) -> LimitOrderRecord:
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM limit_orders WHERE id = ?", (int(order_id),)
            ).fetchone()
            if existing is None:
                raise ValueError(f"找不到掛單 #{order_id}")

            new_side = str(existing["side"]) if side is None else side.strip().upper()
            if new_side not in ("BUY", "SELL"):
                raise ValueError("掛單方向 side 僅支援 BUY 或 SELL。")
            new_price = float(existing["order_price"]) if order_price is None else float(order_price)
            new_qty = float(existing["current_qty"]) if current_qty is None else float(current_qty)
            new_cost = float(existing["cost_usdt"]) if cost_usdt is None else float(cost_usdt)
            new_note = str(existing["note"]) if note is None else note.strip()
            new_active = int(existing["is_active"]) if is_active is None else (1 if is_active else 0)

            if new_price <= 0 or new_qty <= 0 or new_cost < 0:
                raise ValueError("掛單價格與顆數必須大於 0，投入本金不可為負數。")

            now = utc_now_iso()
            conn.execute(
                """
                UPDATE limit_orders
                SET side = ?, order_price = ?, current_qty = ?, cost_usdt = ?,
                    note = ?, is_active = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_side,
                    new_price,
                    round(new_qty, 8),
                    round(new_cost, 4),
                    new_note,
                    new_active,
                    now,
                    int(order_id),
                ),
            )
            row = conn.execute(
                "SELECT * FROM limit_orders WHERE id = ?", (int(order_id),)
            ).fetchone()
            assert row is not None
            return self._row_to_order(row)

    def settle_limit_order(
        self,
        order_id: int,
        *,
        apply_to_balance: bool = True,
        executed_qty: float | None = None,
        fee_rate: float = 0.001,
    ) -> tuple[LimitOrderRecord, PortfolioSummary]:
        """Mark an active order settled and optionally sync portfolio BTC/USDT balances."""
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM limit_orders WHERE id = ?", (int(order_id),)
            ).fetchone()
            if existing is None:
                raise ValueError(f"找不到掛單 #{order_id}")

            was_active = bool(existing["is_active"])
            account_id = str(existing["account_id"])
            side = str(existing["side"]).upper()
            order_price = float(existing["order_price"])
            qty = float(existing["current_qty"]) if executed_qty is None else max(0.0, float(executed_qty))
            now = utc_now_iso()

            conn.execute(
                "UPDATE limit_orders SET is_active = 0, updated_at = ? WHERE id = ?",
                (now, int(order_id)),
            )

            p_row = conn.execute(
                "SELECT * FROM portfolios WHERE account_id = ?", (account_id,)
            ).fetchone()
            assert p_row is not None

            if was_active and apply_to_balance and qty > 0:
                total_btc = float(p_row["total_btc"])
                cash_usdt = float(p_row["cash_usdt"])
                if side == "SELL":
                    new_btc = max(0.0, total_btc - qty)
                    proceeds = qty * order_price * (1.0 - fee_rate)
                    new_cash = cash_usdt + proceeds
                else:
                    new_btc = total_btc + qty
                    spent = qty * order_price
                    new_cash = max(0.0, cash_usdt - spent)

                conn.execute(
                    """
                    UPDATE portfolios
                    SET total_btc = ?, cash_usdt = ?, updated_at = ?
                    WHERE account_id = ?
                    """,
                    (round(new_btc, 8), round(new_cash, 2), now, account_id),
                )
                p_row = conn.execute(
                    "SELECT * FROM portfolios WHERE account_id = ?", (account_id,)
                ).fetchone()
                assert p_row is not None

            o_row = conn.execute(
                "SELECT * FROM limit_orders WHERE id = ?", (int(order_id),)
            ).fetchone()
            assert o_row is not None
            return self._row_to_order(o_row), self._build_portfolio_summary(conn, p_row)

    def delete_limit_order(self, order_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM limit_orders WHERE id = ?", (int(order_id),))
            return cur.rowcount > 0

    # --- MERL Staking Tracker ---

    def get_staking(self, symbol: str = "MERL-USDT") -> StakingTrackerRecord:
        sym = symbol.upper()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM staking_tracker WHERE symbol = ?", (sym,)
            ).fetchone()
            if row is None:
                raise ValueError(f"找不到質押追蹤項目：{sym}")
            return StakingTrackerRecord(
                symbol=str(row["symbol"]),
                total_qty=float(row["total_qty"]),
                avg_cost=float(row["avg_cost"]),
                first_unlock_date=str(row["first_unlock_date"]),
                first_unlock_qty=float(row["first_unlock_qty"]),
                note=str(row["note"]),
                updated_at=str(row["updated_at"]),
            )

    def update_staking(
        self,
        symbol: str = "MERL-USDT",
        *,
        total_qty: float | None = None,
        avg_cost: float | None = None,
        first_unlock_date: str | None = None,
        first_unlock_qty: float | None = None,
        note: str | None = None,
    ) -> StakingTrackerRecord:
        sym = symbol.upper()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM staking_tracker WHERE symbol = ?", (sym,)
            ).fetchone()
            if existing is None:
                raise ValueError(f"找不到質押追蹤項目：{sym}")

            new_total = float(existing["total_qty"]) if total_qty is None else max(0.0, float(total_qty))
            new_cost = float(existing["avg_cost"]) if avg_cost is None else max(0.0, float(avg_cost))
            new_date = (
                str(existing["first_unlock_date"])
                if first_unlock_date is None or not first_unlock_date.strip()
                else first_unlock_date.strip()
            )
            new_unlock_qty = (
                float(existing["first_unlock_qty"])
                if first_unlock_qty is None
                else max(0.0, float(first_unlock_qty))
            )
            new_note = str(existing["note"]) if note is None else note.strip()
            now = utc_now_iso()
            conn.execute(
                """
                UPDATE staking_tracker
                SET total_qty = ?, avg_cost = ?, first_unlock_date = ?,
                    first_unlock_qty = ?, note = ?, updated_at = ?
                WHERE symbol = ?
                """,
                (new_total, new_cost, new_date, new_unlock_qty, new_note, now, sym),
            )
            row = conn.execute(
                "SELECT * FROM staking_tracker WHERE symbol = ?", (sym,)
            ).fetchone()
            assert row is not None
            return StakingTrackerRecord(
                symbol=str(row["symbol"]),
                total_qty=float(row["total_qty"]),
                avg_cost=float(row["avg_cost"]),
                first_unlock_date=str(row["first_unlock_date"]),
                first_unlock_qty=float(row["first_unlock_qty"]),
                note=str(row["note"]),
                updated_at=str(row["updated_at"]),
            )
