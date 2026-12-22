"""Core entities: products, stock levels, orders."""

from __future__ import annotations

import datetime as dt
import enum
from dataclasses import dataclass, field, replace

from stockroom.domain.errors import InvalidTransitionError, ValidationError
from stockroom.domain.money import Money
from stockroom.domain.validation import (
    validate_name,
    validate_quantity,
    validate_sku,
)


@dataclass(frozen=True)
class Product:
    sku: str
    name: str
    unit_price: Money
    reorder_point: int = 0
    active: bool = True

    @classmethod
    def create(cls, sku: str, name: str, unit_price: Money, reorder_point: int = 0) -> Product:
        if unit_price.is_negative():
            raise ValidationError("unit price must not be negative")
        return cls(
            sku=validate_sku(sku),
            name=validate_name(name),
            unit_price=unit_price,
            reorder_point=validate_quantity(reorder_point, allow_zero=True),
        )

    def with_price(self, price: Money) -> Product:
        if price.is_negative():
            raise ValidationError("unit price must not be negative")
        return replace(self, unit_price=price)

    def deactivated(self) -> Product:
        return replace(self, active=False)


@dataclass(frozen=True)
class StockLevel:
    sku: str
    on_hand: int = 0
    reserved: int = 0

    @property
    def available(self) -> int:
        return self.on_hand - self.reserved

    def needs_reorder(self, reorder_point: int) -> bool:
        return self.available < reorder_point


class MovementKind(enum.StrEnum):
    RECEIVED = "received"
    ADJUSTED = "adjusted"
    SHIPPED = "shipped"


@dataclass(frozen=True)
class StockMovement:
    sku: str
    kind: MovementKind
    quantity: int
    note: str
    at: dt.datetime
    id: int | None = None


class OrderStatus(enum.StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    SHIPPED = "shipped"
    CANCELLED = "cancelled"


_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.PENDING: frozenset({OrderStatus.CONFIRMED, OrderStatus.CANCELLED}),
    OrderStatus.CONFIRMED: frozenset({OrderStatus.SHIPPED, OrderStatus.CANCELLED}),
    OrderStatus.SHIPPED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
}

# Statuses whose lines still hold a stock reservation.
RESERVING_STATUSES = frozenset({OrderStatus.PENDING, OrderStatus.CONFIRMED})


@dataclass(frozen=True)
class OrderLine:
    sku: str
    quantity: int
    unit_price: Money

    @property
    def line_total(self) -> Money:
        return self.unit_price.times(self.quantity)


@dataclass(frozen=True)
class Order:
    customer_email: str
    lines: tuple[OrderLine, ...]
    created_at: dt.datetime
    updated_at: dt.datetime
    status: OrderStatus = OrderStatus.PENDING
    discount_percent: int = 0
    id: int | None = None
    notes: str = ""
    history: tuple[tuple[OrderStatus, dt.datetime], ...] = field(default=())

    def __post_init__(self) -> None:
        if not self.lines:
            raise ValidationError("an order needs at least one line")

    @property
    def currency(self) -> str:
        return self.lines[0].unit_price.currency

    @property
    def item_count(self) -> int:
        return sum(line.quantity for line in self.lines)

    def can_transition_to(self, target: OrderStatus) -> bool:
        return target in _TRANSITIONS[self.status]

    def transition(self, target: OrderStatus, at: dt.datetime) -> Order:
        if not self.can_transition_to(target):
            raise InvalidTransitionError(self.id or 0, self.status.value, target.value)
        return replace(
            self,
            status=target,
            updated_at=at,
            history=(*self.history, (target, at)),
        )

    def holds_reservation(self) -> bool:
        return self.status in RESERVING_STATUSES
