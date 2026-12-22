"""Stock levels and the movement ledger."""

from __future__ import annotations

import sqlite3

from stockroom.clock import from_iso, to_iso
from stockroom.domain.errors import NotFoundError
from stockroom.domain.models import MovementKind, StockLevel, StockMovement
from stockroom.storage.db import Database


def _row_to_level(row: sqlite3.Row) -> StockLevel:
    return StockLevel(sku=row["sku"], on_hand=int(row["on_hand"]), reserved=int(row["reserved"]))


class StockRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def get(self, sku: str) -> StockLevel:
        row = self.db.execute("SELECT * FROM stock WHERE sku = ?", (sku,)).fetchone()
        if row is None:
            raise NotFoundError(f"no stock record for {sku}")
        return _row_to_level(row)

    def save(self, level: StockLevel) -> StockLevel:
        cursor = self.db.execute(
            "UPDATE stock SET on_hand = ?, reserved = ? WHERE sku = ?",
            (level.on_hand, level.reserved, level.sku),
        )
        if cursor.rowcount == 0:
            raise NotFoundError(f"no stock record for {level.sku}")
        return level

    def all_levels(self) -> list[StockLevel]:
        rows = self.db.execute("SELECT * FROM stock ORDER BY sku").fetchall()
        return [_row_to_level(row) for row in rows]

    def record_movement(self, movement: StockMovement) -> StockMovement:
        cursor = self.db.execute(
            "INSERT INTO stock_movements (sku, kind, quantity, note, at) VALUES (?, ?, ?, ?, ?)",
            (
                movement.sku,
                movement.kind.value,
                movement.quantity,
                movement.note,
                to_iso(movement.at),
            ),
        )
        return StockMovement(
            sku=movement.sku,
            kind=movement.kind,
            quantity=movement.quantity,
            note=movement.note,
            at=movement.at,
            id=cursor.lastrowid,
        )

    def movements_for(self, sku: str, limit: int = 100) -> list[StockMovement]:
        rows = self.db.execute(
            "SELECT * FROM stock_movements WHERE sku = ? ORDER BY id DESC LIMIT ?",
            (sku, limit),
        ).fetchall()
        return [
            StockMovement(
                sku=row["sku"],
                kind=MovementKind(row["kind"]),
                quantity=int(row["quantity"]),
                note=row["note"],
                at=from_iso(row["at"]),
                id=int(row["id"]),
            )
            for row in rows
        ]
