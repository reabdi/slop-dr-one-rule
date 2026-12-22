"""Order pricing: bulk tiers, discount codes and tax.

All arithmetic is in integer cents via ``Money``.
"""

from __future__ import annotations

from dataclasses import dataclass

from stockroom.domain.errors import ValidationError
from stockroom.domain.models import Order, OrderLine
from stockroom.domain.money import Money, total
from stockroom.domain.validation import validate_percent

# (minimum quantity on a single line, percent off that line)
BULK_TIERS: tuple[tuple[int, int], ...] = (
    (100, 10),
    (50, 5),
    (20, 2),
)

DISCOUNT_CODES: dict[str, int] = {
    "WELCOME5": 5,
    "TRADE10": 10,
    "CLEARANCE25": 25,
}


@dataclass(frozen=True)
class PriceBreakdown:
    subtotal: Money
    bulk_savings: Money
    discount: Money
    tax: Money
    total: Money

    def as_dict(self) -> dict[str, str]:
        return {
            "subtotal": self.subtotal.to_decimal_str(),
            "bulk_savings": self.bulk_savings.to_decimal_str(),
            "discount": self.discount.to_decimal_str(),
            "tax": self.tax.to_decimal_str(),
            "total": self.total.to_decimal_str(),
            "currency": self.total.currency,
        }


def bulk_percent(quantity: int) -> int:
    """Percent off a line for ordering ``quantity`` units of one SKU."""
    for minimum, pct in BULK_TIERS:
        if quantity > minimum:
            return pct
    return 0


def line_bulk_saving(line: OrderLine) -> Money:
    return line.line_total.percent(bulk_percent(line.quantity))


def resolve_discount_code(code: str | None) -> int:
    if code is None or code.strip() == "":
        return 0
    key = code.strip().upper()
    if key not in DISCOUNT_CODES:
        raise ValidationError(f"unknown discount code {code!r}")
    return DISCOUNT_CODES[key]


def price_lines(
    lines: tuple[OrderLine, ...] | list[OrderLine],
    discount_percent: int,
    tax_rate_percent: int,
) -> PriceBreakdown:
    if not lines:
        raise ValidationError("cannot price an empty order")
    validate_percent(discount_percent, "discount_percent")
    validate_percent(tax_rate_percent, "tax_rate_percent")
    currency = lines[0].unit_price.currency

    subtotal = total([line.line_total for line in lines], currency)
    bulk_savings = total([line_bulk_saving(line) for line in lines], currency)
    after_bulk = subtotal - bulk_savings
    discount = after_bulk.percent(discount_percent)
    taxable = after_bulk - discount
    tax = taxable.percent(tax_rate_percent)
    return PriceBreakdown(
        subtotal=subtotal,
        bulk_savings=bulk_savings,
        discount=discount,
        tax=tax,
        total=taxable + tax,
    )


def price_order(order: Order, tax_rate_percent: int) -> PriceBreakdown:
    return price_lines(order.lines, order.discount_percent, tax_rate_percent)
