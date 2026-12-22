import datetime as dt

import pytest

from conftest import lines
from stockroom.clock import FixedClock
from stockroom.domain.errors import (
    InsufficientStockError,
    InvalidTransitionError,
    NotFoundError,
    ValidationError,
)
from stockroom.domain.models import OrderStatus
from stockroom.services.container import Services


def test_place_order_reserves_stock(stocked: Services) -> None:
    view = stocked.orders.place_order(
        "Buyer@Example.com", lines(("BOL-0001", 10), ("NUT-0001", 10))
    )
    order = view.order
    assert order.id is not None
    assert order.status is OrderStatus.PENDING
    assert order.customer_email == "buyer@example.com"
    assert stocked.inventory.level("BOL-0001").reserved == 10
    assert stocked.inventory.level("NUT-0001").reserved == 10


def test_place_order_prices_with_tax(stocked: Services) -> None:
    view = stocked.orders.place_order("a@b.example", lines(("BOL-0001", 10)))
    assert view.pricing.subtotal.cents == 400
    assert view.pricing.tax.cents == 80
    assert view.pricing.total.cents == 480


def test_place_order_with_discount_code(stocked: Services) -> None:
    view = stocked.orders.place_order("a@b.example", lines(("BOL-0001", 10)), "WELCOME5")
    assert view.order.discount_percent == 5
    assert view.pricing.discount.cents == 20


def test_place_order_uses_clock(stocked: Services, clock: FixedClock) -> None:
    clock.set(dt.datetime(2024, 6, 1, 8, 30, tzinfo=dt.UTC))
    view = stocked.orders.place_order("a@b.example", lines(("BOL-0001", 1)))
    assert view.order.created_at == clock.now()


def test_place_order_snapshots_price(stocked: Services) -> None:
    view = stocked.orders.place_order("a@b.example", lines(("BOL-0001", 1)))
    stocked.catalog.update_price("BOL-0001", "9.99")
    assert view.order.id is not None
    reloaded = stocked.orders.get(view.order.id)
    assert reloaded.order.lines[0].unit_price.cents == 40


def test_place_order_insufficient_stock(stocked: Services) -> None:
    with pytest.raises(InsufficientStockError):
        stocked.orders.place_order("a@b.example", lines(("WSH-0001", 41)))
    assert stocked.inventory.level("WSH-0001").reserved == 0


@pytest.mark.parametrize(
    ("email", "requested", "code"),
    [
        ("bad-email", [("BOL-0001", 1)], None),
        ("a@b.example", [], None),
        ("a@b.example", [("BOL-0001", 0)], None),
        ("a@b.example", [("BOL-0001", 1)], "NOPE"),
    ],
)
def test_place_order_validation(
    stocked: Services, email: str, requested: list[tuple[str, int]], code: str | None
) -> None:
    with pytest.raises(ValidationError):
        stocked.orders.place_order(email, lines(*requested), code)


def test_place_order_unknown_or_inactive_product(stocked: Services) -> None:
    with pytest.raises(NotFoundError):
        stocked.orders.place_order("a@b.example", lines(("ZZZ-0001", 1)))
    stocked.catalog.deactivate("NUT-0001")
    with pytest.raises(ValidationError):
        stocked.orders.place_order("a@b.example", lines(("NUT-0001", 1)))


def test_full_lifecycle(stocked: Services, clock: FixedClock) -> None:
    view = stocked.orders.place_order("a@b.example", lines(("BOL-0001", 20)))
    assert view.order.id is not None
    order_id = view.order.id
    clock.advance(hours=1)
    stocked.orders.confirm(order_id)
    clock.advance(hours=1)
    shipped = stocked.orders.ship(order_id).order
    assert shipped.status is OrderStatus.SHIPPED
    assert [s for s, _ in shipped.history] == [
        OrderStatus.PENDING,
        OrderStatus.CONFIRMED,
        OrderStatus.SHIPPED,
    ]
    level = stocked.inventory.level("BOL-0001")
    assert (level.on_hand, level.reserved) == (480, 0)


def test_cannot_ship_pending_order(stocked: Services) -> None:
    view = stocked.orders.place_order("a@b.example", lines(("BOL-0001", 1)))
    assert view.order.id is not None
    with pytest.raises(InvalidTransitionError):
        stocked.orders.ship(view.order.id)


def test_cancel_releases_reservation(stocked: Services) -> None:
    view = stocked.orders.place_order("a@b.example", lines(("NUT-0001", 50)))
    assert view.order.id is not None
    stocked.orders.confirm(view.order.id)
    cancelled = stocked.orders.cancel(view.order.id, "customer changed mind")
    assert cancelled.order.status is OrderStatus.CANCELLED
    assert stocked.inventory.level("NUT-0001").reserved == 0


def test_cannot_cancel_shipped_or_cancelled(stocked: Services) -> None:
    view = stocked.orders.place_order("a@b.example", lines(("NUT-0001", 5)))
    assert view.order.id is not None
    stocked.orders.cancel(view.order.id)
    with pytest.raises(InvalidTransitionError):
        stocked.orders.cancel(view.order.id)


def test_list_orders_filters_and_pages(stocked: Services) -> None:
    for i in range(3):
        stocked.orders.place_order(f"c{i}@b.example", lines(("BOL-0001", 1)))
    first = stocked.orders.list_orders(page=1, page_size=2)
    assert len(first) == 2
    assert first[0].customer_email == "c2@b.example"
    assert len(stocked.orders.list_orders(page=2, page_size=2)) == 1
    assert len(stocked.orders.list_orders(customer_email="c1@b.example")) == 1
    assert len(stocked.orders.list_orders(status="pending")) == 3
    assert stocked.orders.list_orders(status="shipped") == []


def test_list_orders_rejects_bad_arguments(stocked: Services) -> None:
    with pytest.raises(ValidationError):
        stocked.orders.list_orders(status="lost")
    with pytest.raises(ValidationError):
        stocked.orders.list_orders(page=0)
    with pytest.raises(ValidationError):
        stocked.orders.list_orders(page_size=500)


def test_quote_reserves_nothing(stocked: Services) -> None:
    pricing = stocked.orders.quote(lines(("BOL-0001", 150)), "TRADE10")
    assert pricing.subtotal.cents == 6000
    assert pricing.bulk_savings.cents == 600
    assert stocked.inventory.level("BOL-0001").reserved == 0
