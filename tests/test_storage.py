import datetime as dt
from collections.abc import Iterator

import pytest

from stockroom.domain.errors import ConflictError, NotFoundError
from stockroom.domain.models import (
    MovementKind,
    Order,
    OrderLine,
    OrderStatus,
    Product,
    StockLevel,
    StockMovement,
)
from stockroom.domain.money import Money
from stockroom.storage.db import MIGRATIONS, Database, open_database
from stockroom.storage.orders import OrderRepository
from stockroom.storage.products import ProductRepository
from stockroom.storage.stock import StockRepository

T0 = dt.datetime(2024, 5, 1, 12, 0, tzinfo=dt.UTC)


@pytest.fixture
def db() -> Iterator[Database]:
    database = open_database(":memory:")
    yield database
    database.close()


@pytest.fixture
def products(db: Database) -> ProductRepository:
    repo = ProductRepository(db)
    repo.add(Product("BOL-0001", "Hex bolt", Money(40), 10))
    repo.add(Product("NUT-0001", "Hex nut", Money(15), 10))
    return repo


def make_order(email: str = "a@b.example", at: dt.datetime = T0) -> Order:
    return Order(
        customer_email=email,
        lines=(OrderLine("BOL-0001", 2, Money(40)), OrderLine("NUT-0001", 4, Money(15))),
        created_at=at,
        updated_at=at,
    )


def test_migrations_are_applied_once(tmp_path) -> None:
    path = str(tmp_path / "s.db")
    first = open_database(path)
    assert first.schema_version() == len(MIGRATIONS)
    first.close()
    second = Database(path)
    assert second.migrate() == 0
    second.close()


def test_transaction_rolls_back(db: Database, products: ProductRepository) -> None:
    with pytest.raises(RuntimeError), db.transaction():
        products.update(Product("BOL-0001", "Renamed", Money(40), 10))
        raise RuntimeError("boom")
    assert products.get("BOL-0001").name == "Hex bolt"


def test_nested_transaction_joins_outer(db: Database, products: ProductRepository) -> None:
    with pytest.raises(RuntimeError), db.transaction():
        with db.transaction():
            products.update(Product("BOL-0001", "Inner", Money(40), 10))
        raise RuntimeError("outer fails")
    assert products.get("BOL-0001").name == "Hex bolt"


def test_product_roundtrip(products: ProductRepository) -> None:
    product = products.get("BOL-0001")
    assert product == Product("BOL-0001", "Hex bolt", Money(40), 10, True)
    assert products.exists("BOL-0001")
    assert not products.exists("XXX-0000")


def test_duplicate_product_conflicts(products: ProductRepository) -> None:
    with pytest.raises(ConflictError):
        products.add(Product("BOL-0001", "Again", Money(1)))


def test_product_find_filters(products: ProductRepository) -> None:
    products.update(Product("NUT-0001", "Hex nut", Money(15), 10, active=False))
    assert [p.sku for p in products.find()] == ["BOL-0001"]
    assert [p.sku for p in products.find(active_only=False)] == ["BOL-0001", "NUT-0001"]
    assert [p.sku for p in products.find(active_only=False, name_contains="nut")] == ["NUT-0001"]


def test_missing_product(products: ProductRepository) -> None:
    with pytest.raises(NotFoundError):
        products.get("ZZZ-9999")
    with pytest.raises(NotFoundError):
        products.update(Product("ZZZ-9999", "Ghost", Money(1)))


def test_stock_row_created_with_product(db: Database, products: ProductRepository) -> None:
    stock = StockRepository(db)
    assert stock.get("BOL-0001") == StockLevel("BOL-0001", 0, 0)
    stock.save(StockLevel("BOL-0001", 10, 3))
    assert stock.get("BOL-0001").available == 7
    assert [lvl.sku for lvl in stock.all_levels()] == ["BOL-0001", "NUT-0001"]


def test_movements_newest_first(db: Database, products: ProductRepository) -> None:
    stock = StockRepository(db)
    for i in range(3):
        stock.record_movement(StockMovement("BOL-0001", MovementKind.RECEIVED, 10 + i, f"n{i}", T0))
    moves = stock.movements_for("BOL-0001", limit=2)
    assert [m.quantity for m in moves] == [12, 11]
    assert moves[0].at == T0


def test_order_roundtrip(db: Database, products: ProductRepository) -> None:
    orders = OrderRepository(db)
    saved = orders.add(make_order())
    assert saved.id is not None
    loaded = orders.get(saved.id)
    assert loaded.lines == make_order().lines
    assert loaded.status is OrderStatus.PENDING
    assert loaded.history == ((OrderStatus.PENDING, T0),)


def test_order_status_update_records_history(db: Database, products: ProductRepository) -> None:
    orders = OrderRepository(db)
    saved = orders.add(make_order())
    later = T0 + dt.timedelta(hours=2)
    updated = orders.update_status(saved.transition(OrderStatus.CONFIRMED, later))
    assert updated.status is OrderStatus.CONFIRMED
    assert updated.updated_at == later
    assert len(updated.history) == 2


def test_order_find_and_paging(db: Database, products: ProductRepository) -> None:
    orders = OrderRepository(db)
    for i in range(5):
        orders.add(make_order(email=f"c{i % 2}@b.example"))
    first = orders.find(page=0, page_size=2)
    second = orders.find(page=1, page_size=2)
    assert [o.id for o in first] == [5, 4]
    assert [o.id for o in second] == [3, 2]
    assert len(orders.find(customer_email="c0@b.example")) == 3


def test_created_between_is_half_open(db: Database, products: ProductRepository) -> None:
    orders = OrderRepository(db)
    orders.add(make_order(at=T0))
    orders.add(make_order(at=T0 + dt.timedelta(days=1)))
    found = orders.created_between(T0, T0 + dt.timedelta(days=1))
    assert len(found) == 1


def test_count_by_status(db: Database, products: ProductRepository) -> None:
    orders = OrderRepository(db)
    saved = orders.add(make_order())
    orders.add(make_order())
    orders.update_status(saved.transition(OrderStatus.CANCELLED, T0))
    counts = orders.count_by_status()
    assert counts[OrderStatus.PENDING] == 1
    assert counts[OrderStatus.CANCELLED] == 1
    assert counts[OrderStatus.SHIPPED] == 0


def test_missing_order(db: Database) -> None:
    with pytest.raises(NotFoundError):
        OrderRepository(db).get(99)
