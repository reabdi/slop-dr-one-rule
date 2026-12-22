"""Product persistence."""

from __future__ import annotations

import sqlite3

from stockroom.domain.errors import ConflictError, NotFoundError
from stockroom.domain.models import Product
from stockroom.domain.money import Money
from stockroom.storage.db import Database


def _row_to_product(row: sqlite3.Row) -> Product:
    return Product(
        sku=row["sku"],
        name=row["name"],
        unit_price=Money(int(row["unit_price_cents"]), row["currency"]),
        reorder_point=int(row["reorder_point"]),
        active=bool(row["active"]),
    )


class ProductRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def add(self, product: Product) -> Product:
        try:
            with self.db.transaction():
                self.db.execute(
                    "INSERT INTO products (sku, name, unit_price_cents, currency,"
                    " reorder_point, active) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        product.sku,
                        product.name,
                        product.unit_price.cents,
                        product.unit_price.currency,
                        product.reorder_point,
                        int(product.active),
                    ),
                )
                self.db.execute("INSERT INTO stock (sku) VALUES (?)", (product.sku,))
        except sqlite3.IntegrityError as exc:
            raise ConflictError(f"product {product.sku} already exists") from exc
        return product

    def get(self, sku: str) -> Product:
        row = self.db.execute("SELECT * FROM products WHERE sku = ?", (sku,)).fetchone()
        if row is None:
            raise NotFoundError(f"product {sku} not found")
        return _row_to_product(row)

    def exists(self, sku: str) -> bool:
        row = self.db.execute("SELECT 1 FROM products WHERE sku = ?", (sku,)).fetchone()
        return row is not None

    def update(self, product: Product) -> Product:
        cursor = self.db.execute(
            "UPDATE products SET name = ?, unit_price_cents = ?, currency = ?,"
            " reorder_point = ?, active = ? WHERE sku = ?",
            (
                product.name,
                product.unit_price.cents,
                product.unit_price.currency,
                product.reorder_point,
                int(product.active),
                product.sku,
            ),
        )
        if cursor.rowcount == 0:
            raise NotFoundError(f"product {product.sku} not found")
        return product

    def find(self, *, active_only: bool = True, name_contains: str | None = None) -> list[Product]:
        sql = "SELECT * FROM products"
        clauses: list[str] = []
        params: list[object] = []
        if active_only:
            clauses.append("active = 1")
        if name_contains:
            clauses.append("name LIKE ?")
            params.append(f"%{name_contains}%")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY sku"
        return [_row_to_product(row) for row in self.db.execute(sql, tuple(params))]
