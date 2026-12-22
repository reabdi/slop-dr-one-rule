"""Read-only reports for the warehouse manager."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from stockroom.clock import Clock
from stockroom.domain.errors import ValidationError
from stockroom.domain.models import OrderStatus
from stockroom.domain.money import Money
from stockroom.domain.pricing import price_order
from stockroom.storage.orders import OrderRepository
from stockroom.storage.products import ProductRepository
from stockroom.storage.stock import StockRepository


@dataclass(frozen=True)
class ValuationLine:
    sku: str
    name: str
    on_hand: int
    unit_price: Money
    value: Money


@dataclass(frozen=True)
class Valuation:
    lines: list[ValuationLine]
    total: Money


@dataclass(frozen=True)
class SalesSummary:
    start: dt.datetime
    end: dt.datetime
    order_count: int
    units: int
    revenue: Money
    top_skus: list[tuple[str, int]]


class ReportService:
    def __init__(
        self,
        products: ProductRepository,
        stock: StockRepository,
        orders: OrderRepository,
        clock: Clock,
        tax_rate_percent: int = 20,
        currency: str = "EUR",
    ) -> None:
        self.products = products
        self.stock = stock
        self.orders = orders
        self.clock = clock
        self.tax_rate_percent = tax_rate_percent
        self.currency = currency

    def valuation(self) -> Valuation:
        """Value of on-hand stock at current list prices."""
        lines: list[ValuationLine] = []
        grand_total = Money.zero(self.currency)
        for product in self.products.find(active_only=False):
            level = self.stock.get(product.sku)
            if level.on_hand == 0:
                continue
            value = product.unit_price.times(level.on_hand)
            lines.append(
                ValuationLine(
                    sku=product.sku,
                    name=product.name,
                    on_hand=level.on_hand,
                    unit_price=product.unit_price,
                    value=value,
                )
            )
            grand_total = grand_total + value
        return Valuation(lines=lines, total=grand_total)

    def sales_summary(
        self, start: dt.datetime | None = None, end: dt.datetime | None = None, top: int = 5
    ) -> SalesSummary:
        """Orders created in ``[start, end)``. Defaults to the last 30 days."""
        if end is None:
            end = self.clock.now()
        if start is None:
            start = end - dt.timedelta(days=30)
        if start >= end:
            raise ValidationError("start must be before end")
        orders = self.orders.created_between(start, end)
        revenue = Money.zero(self.currency)
        units_by_sku: dict[str, int] = {}
        for order in orders:
            revenue = revenue + price_order(order, self.tax_rate_percent).total
            for line in order.lines:
                units_by_sku[line.sku] = units_by_sku.get(line.sku, 0) + line.quantity
        ranked = sorted(units_by_sku.items(), key=lambda item: (-item[1], item[0]))
        return SalesSummary(
            start=start,
            end=end,
            order_count=len(orders),
            units=sum(units_by_sku.values()),
            revenue=revenue,
            top_skus=ranked[:top],
        )

    def status_counts(self) -> dict[str, int]:
        return {status.value: n for status, n in self.orders.count_by_status().items()}

    def open_order_age_hours(self) -> dict[int, float]:
        """Age in hours of every order still waiting to ship."""
        now = self.clock.now()
        result: dict[int, float] = {}
        for status in (OrderStatus.PENDING, OrderStatus.CONFIRMED):
            for order in self.orders.find(status=status, page_size=1000):
                assert order.id is not None
                result[order.id] = round((now - order.created_at).total_seconds() / 3600, 1)
        return result
