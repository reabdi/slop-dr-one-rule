import pytest

from stockroom.domain.errors import ValidationError
from stockroom.domain.models import OrderLine
from stockroom.domain.money import Money
from stockroom.domain.pricing import bulk_percent, price_lines, resolve_discount_code


def test_no_bulk_discount_for_small_quantities() -> None:
    assert bulk_percent(1) == 0
    assert bulk_percent(10) == 0


def test_bulk_tiers() -> None:
    assert bulk_percent(30) == 2
    assert bulk_percent(75) == 5
    assert bulk_percent(250) == 10


def test_discount_codes() -> None:
    assert resolve_discount_code(None) == 0
    assert resolve_discount_code("") == 0
    assert resolve_discount_code(" trade10 ") == 10
    with pytest.raises(ValidationError):
        resolve_discount_code("FREESTUFF")


def test_price_simple_order() -> None:
    lines = [OrderLine("BOL-0001", 10, Money(100))]
    breakdown = price_lines(lines, discount_percent=0, tax_rate_percent=20)
    assert breakdown.subtotal.cents == 1000
    assert breakdown.bulk_savings.cents == 0
    assert breakdown.discount.cents == 0
    assert breakdown.tax.cents == 200
    assert breakdown.total.cents == 1200


def test_price_with_bulk_and_code() -> None:
    lines = [
        OrderLine("BOL-0001", 200, Money(40)),  # 80.00, 10% bulk -> 72.00
        OrderLine("NUT-0001", 5, Money(200)),  # 10.00, no bulk
    ]
    breakdown = price_lines(lines, discount_percent=10, tax_rate_percent=20)
    assert breakdown.subtotal.cents == 9000
    assert breakdown.bulk_savings.cents == 800
    assert breakdown.discount.cents == 820
    assert breakdown.tax.cents == 1476
    assert breakdown.total.cents == 8856


def test_price_as_dict() -> None:
    breakdown = price_lines([OrderLine("BOL-0001", 1, Money(1000))], 0, 0)
    assert breakdown.as_dict() == {
        "subtotal": "10.00",
        "bulk_savings": "0.00",
        "discount": "0.00",
        "tax": "0.00",
        "total": "10.00",
        "currency": "EUR",
    }


def test_price_rejects_empty_and_bad_rates() -> None:
    with pytest.raises(ValidationError):
        price_lines([], 0, 20)
    with pytest.raises(ValidationError):
        price_lines([OrderLine("BOL-0001", 1, Money(1))], 150, 20)
