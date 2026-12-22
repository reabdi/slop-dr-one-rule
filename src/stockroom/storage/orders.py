"""Order persistence, including lines and status history."""

from __future__ import annotations

import datetime as dt
import sqlite3

from stockroom.clock import from_iso, to_iso
from stockroom.domain.errors import NotFoundError
from stockroom.domain.models import Order, OrderLine, OrderStatus
from stockroom.domain.money import Money
from stockroom.storage.db import Database


class OrderRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def add(self, order: Order) -> Order:
        with self.db.transaction():
            cursor = self.db.execute(
                "INSERT INTO orders (customer_email, status, discount_percent, notes,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    order.customer_email,
                    order.status.value,
                    order.discount_percent,
                    order.notes,
                    to_iso(order.created_at),
                    to_iso(order.updated_at),
                ),
            )
            order_id = cursor.lastrowid
            assert order_id is not None
            for position, line in enumerate(order.lines):
                self.db.execute(
                    "INSERT INTO order_lines (order_id, position, sku, quantity,"
                    " unit_price_cents, currency) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        order_id,
                        position,
                        line.sku,
                        line.quantity,
                        line.unit_price.cents,
                        line.unit_price.currency,
                    ),
                )
            self._record_event(order_id, order.status, order.created_at)
        return self.get(order_id)

    def get(self, order_id: int) -> Order:
        row = self.db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"order {order_id} not found")
        return self._hydrate(row)

    def update_status(self, order: Order) -> Order:
        if order.id is None:
            raise ValueError("cannot update an order that has not been saved")
        with self.db.transaction():
            cursor = self.db.execute(
                "UPDATE orders SET status = ?, updated_at = ? WHERE id = ?",
                (order.status.value, to_iso(order.updated_at), order.id),
            )
            if cursor.rowcount == 0:
                raise NotFoundError(f"order {order.id} not found")
            self._record_event(order.id, order.status, order.updated_at)
        return self.get(order.id)

    def find(
        self,
        *,
        status: OrderStatus | None = None,
        customer_email: str | None = None,
        page: int = 0,
        page_size: int = 50,
    ) -> list[Order]:
        """Return one page of orders, newest first. Pages are 0-based."""
        clauses: list[str] = []
        params: list[object] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        if customer_email is not None:
            clauses.append("customer_email = ?")
            params.append(customer_email)
        sql = "SELECT * FROM orders"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        params.extend([page_size, page * page_size])
        rows = self.db.execute(sql, tuple(params)).fetchall()
        return [self._hydrate(row) for row in rows]

    def created_between(self, start: dt.datetime, end: dt.datetime) -> list[Order]:
        rows = self.db.execute(
            "SELECT * FROM orders WHERE created_at >= ? AND created_at < ? ORDER BY id",
            (to_iso(start), to_iso(end)),
        ).fetchall()
        return [self._hydrate(row) for row in rows]

    def count_by_status(self) -> dict[OrderStatus, int]:
        rows = self.db.execute(
            "SELECT status, COUNT(*) AS n FROM orders GROUP BY status"
        ).fetchall()
        counts = {status: 0 for status in OrderStatus}
        for row in rows:
            counts[OrderStatus(row["status"])] = int(row["n"])
        return counts

    def _record_event(self, order_id: int, status: OrderStatus, at: dt.datetime) -> None:
        self.db.execute(
            "INSERT INTO order_events (order_id, status, at) VALUES (?, ?, ?)",
            (order_id, status.value, to_iso(at)),
        )

    def _hydrate(self, row: sqlite3.Row) -> Order:
        order_id = int(row["id"])
        line_rows = self.db.execute(
            "SELECT * FROM order_lines WHERE order_id = ? ORDER BY position", (order_id,)
        ).fetchall()
        lines = tuple(
            OrderLine(
                sku=lr["sku"],
                quantity=int(lr["quantity"]),
                unit_price=Money(int(lr["unit_price_cents"]), lr["currency"]),
            )
            for lr in line_rows
        )
        event_rows = self.db.execute(
            "SELECT status, at FROM order_events WHERE order_id = ? ORDER BY rowid",
            (order_id,),
        ).fetchall()
        history = tuple((OrderStatus(er["status"]), from_iso(er["at"])) for er in event_rows)
        return Order(
            id=order_id,
            customer_email=row["customer_email"],
            lines=lines,
            status=OrderStatus(row["status"]),
            discount_percent=int(row["discount_percent"]),
            notes=row["notes"],
            created_at=from_iso(row["created_at"]),
            updated_at=from_iso(row["updated_at"]),
            history=history,
        )
