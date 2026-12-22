"""Connection handling and schema management."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from stockroom.log import get_logger

logger = get_logger(__name__)

# Each entry is applied once, in order. Never edit a migration that has shipped;
# append a new one instead.
MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE products (
        sku TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0),
        currency TEXT NOT NULL,
        reorder_point INTEGER NOT NULL DEFAULT 0,
        active INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE stock (
        sku TEXT PRIMARY KEY REFERENCES products(sku),
        on_hand INTEGER NOT NULL DEFAULT 0 CHECK (on_hand >= 0),
        reserved INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0)
    );
    CREATE TABLE stock_movements (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sku TEXT NOT NULL REFERENCES products(sku),
        kind TEXT NOT NULL,
        quantity INTEGER NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_email TEXT NOT NULL,
        status TEXT NOT NULL,
        discount_percent INTEGER NOT NULL DEFAULT 0,
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE order_lines (
        order_id INTEGER NOT NULL REFERENCES orders(id),
        position INTEGER NOT NULL,
        sku TEXT NOT NULL REFERENCES products(sku),
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        unit_price_cents INTEGER NOT NULL,
        currency TEXT NOT NULL,
        PRIMARY KEY (order_id, position)
    );
    CREATE TABLE order_events (
        order_id INTEGER NOT NULL REFERENCES orders(id),
        status TEXT NOT NULL,
        at TEXT NOT NULL
    );
    CREATE INDEX idx_orders_status ON orders(status);
    """,
)


class Database:
    """Thin wrapper around one sqlite3 connection.

    Use ``":memory:"`` as the path for tests.
    """

    def __init__(self, path: str) -> None:
        self.path = path
        self.conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._depth = 0

    def close(self) -> None:
        self.conn.close()

    def schema_version(self) -> int:
        row = self.conn.execute("PRAGMA user_version").fetchone()
        return int(row[0])

    def migrate(self) -> int:
        """Apply pending migrations. Returns the number applied."""
        current = self.schema_version()
        pending = MIGRATIONS[current:]
        for offset, script in enumerate(pending, start=current + 1):
            logger.info("applying migration %d", offset)
            with self.transaction():
                for statement in _split_statements(script):
                    self.conn.execute(statement)
                self.conn.execute(f"PRAGMA user_version = {offset}")
        return len(pending)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run a block atomically. Nested calls join the outer transaction."""
        if self._depth > 0:
            self._depth += 1
            try:
                yield self.conn
            finally:
                self._depth -= 1
            return
        self.conn.execute("BEGIN")
        self._depth = 1
        try:
            yield self.conn
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        else:
            self.conn.execute("COMMIT")
        finally:
            self._depth = 0

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Cursor:
        return self.conn.execute(sql, params)


def _split_statements(script: str) -> list[str]:
    return [part.strip() for part in script.split(";") if part.strip()]


def open_database(path: str) -> Database:
    db = Database(path)
    applied = db.migrate()
    if applied:
        logger.info("database %s migrated to version %d", path, db.schema_version())
    return db
