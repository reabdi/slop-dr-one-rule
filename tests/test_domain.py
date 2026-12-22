import datetime as dt

import pytest

from stockroom.domain.errors import InvalidTransitionError, ValidationError
from stockroom.domain.models import Order, OrderLine, OrderStatus, Product, StockLevel
from stockroom.domain.money import Money
from stockroom.domain.validation import (
    validate_email,
    validate_name,
    validate_percent,
    validate_quantity,
    validate_sku,
)

T0 = dt.datetime(2024, 1, 1, tzinfo=dt.UTC)


def make_order(status: OrderStatus = OrderStatus.PENDING) -> Order:
    return Order(
        id=7,
        customer_email="a@b.example",
        lines=(OrderLine("BOL-0001", 3, Money(40)),),
        created_at=T0,
        updated_at=T0,
        status=status,
    )


# -- validation -------------------------------------------------------------


def test_sku_is_normalised() -> None:
    assert validate_sku("  bol-0042 ") == "BOL-0042"


@pytest.mark.parametrize("sku", ["", "BOL0042", "BO-0042", "BOL-42", "123-ABCD"])
def test_invalid_skus(sku: str) -> None:
    with pytest.raises(ValidationError):
        validate_sku(sku)


def test_name_whitespace_is_collapsed() -> None:
    assert validate_name("  Hex   bolt\tM8 ") == "Hex bolt M8"


def test_name_limits() -> None:
    with pytest.raises(ValidationError):
        validate_name("   ")
    with pytest.raises(ValidationError):
        validate_name("x" * 121)


def test_email() -> None:
    assert validate_email(" Buyer@Example.COM ") == "buyer@example.com"
    with pytest.raises(ValidationError):
        validate_email("not-an-email")
    with pytest.raises(ValidationError):
        validate_email("a@b")


def test_quantity() -> None:
    assert validate_quantity(5) == 5
    assert validate_quantity(0, allow_zero=True) == 0
    for bad in (0, -1, 10_001, True, 2.0):
        with pytest.raises(ValidationError):
            validate_quantity(bad)


def test_percent_bounds() -> None:
    assert validate_percent(0) == 0
    assert validate_percent(100) == 100
    with pytest.raises(ValidationError):
        validate_percent(101)
    with pytest.raises(ValidationError):
        validate_percent(-1)


# -- products and stock -----------------------------------------------------


def test_product_create_validates() -> None:
    product = Product.create("bol-0001", " Hex  bolt ", Money(40), 10)
    assert product.sku == "BOL-0001"
    assert product.name == "Hex bolt"
    assert product.active


def test_product_rejects_negative_price() -> None:
    with pytest.raises(ValidationError):
        Product.create("BOL-0001", "Bolt", Money(-1))
    product = Product.create("BOL-0001", "Bolt", Money(1))
    with pytest.raises(ValidationError):
        product.with_price(Money(-5))


def test_stock_available_and_reorder() -> None:
    level = StockLevel("BOL-0001", on_hand=10, reserved=4)
    assert level.available == 6
    assert level.needs_reorder(7)
    assert not level.needs_reorder(5)


# -- orders -----------------------------------------------------------------


def test_order_needs_lines() -> None:
    with pytest.raises(ValidationError):
        Order(customer_email="a@b.example", lines=(), created_at=T0, updated_at=T0)


def test_order_happy_path_transitions() -> None:
    order = make_order()
    t1 = T0 + dt.timedelta(hours=1)
    t2 = T0 + dt.timedelta(hours=2)
    confirmed = order.transition(OrderStatus.CONFIRMED, t1)
    shipped = confirmed.transition(OrderStatus.SHIPPED, t2)
    assert shipped.status is OrderStatus.SHIPPED
    assert shipped.updated_at == t2
    assert [s for s, _ in shipped.history] == [OrderStatus.CONFIRMED, OrderStatus.SHIPPED]


@pytest.mark.parametrize(
    ("start", "target"),
    [
        (OrderStatus.PENDING, OrderStatus.SHIPPED),
        (OrderStatus.SHIPPED, OrderStatus.CANCELLED),
        (OrderStatus.CANCELLED, OrderStatus.CONFIRMED),
        (OrderStatus.CONFIRMED, OrderStatus.PENDING),
    ],
)
def test_illegal_transitions(start: OrderStatus, target: OrderStatus) -> None:
    with pytest.raises(InvalidTransitionError):
        make_order(start).transition(target, T0)


def test_holds_reservation() -> None:
    assert make_order(OrderStatus.PENDING).holds_reservation()
    assert make_order(OrderStatus.CONFIRMED).holds_reservation()
    assert not make_order(OrderStatus.SHIPPED).holds_reservation()
    assert not make_order(OrderStatus.CANCELLED).holds_reservation()


def test_order_totals_helpers() -> None:
    order = make_order()
    assert order.item_count == 3
    assert order.currency == "EUR"
    assert order.lines[0].line_total.cents == 120
