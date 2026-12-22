"""Order lifecycle: place, confirm, ship, cancel."""

from __future__ import annotations

from dataclasses import dataclass

from stockroom.clock import Clock
from stockroom.domain.errors import ValidationError
from stockroom.domain.models import Order, OrderLine, OrderStatus
from stockroom.domain.pricing import PriceBreakdown, price_order, resolve_discount_code
from stockroom.domain.validation import validate_email, validate_quantity, validate_sku
from stockroom.log import get_logger
from stockroom.services.inventory import InventoryService
from stockroom.storage.db import Database
from stockroom.storage.orders import OrderRepository
from stockroom.storage.products import ProductRepository

logger = get_logger(__name__)

MAX_LINES_PER_ORDER = 50
MAX_NOTES_LENGTH = 500


@dataclass(frozen=True)
class LineRequest:
    sku: str
    quantity: int


@dataclass(frozen=True)
class OrderView:
    order: Order
    pricing: PriceBreakdown


class OrderService:
    def __init__(
        self,
        db: Database,
        orders: OrderRepository,
        products: ProductRepository,
        inventory: InventoryService,
        clock: Clock,
        tax_rate_percent: int = 20,
    ) -> None:
        self.db = db
        self.orders = orders
        self.products = products
        self.inventory = inventory
        self.clock = clock
        self.tax_rate_percent = tax_rate_percent

    def place_order(
        self,
        customer_email: str,
        lines: list[LineRequest],
        discount_code: str | None = None,
        notes: str = "",
    ) -> OrderView:
        """Create a pending order and reserve stock for every line."""
        email = validate_email(customer_email)
        if not lines:
            raise ValidationError("an order needs at least one line")
        if len(lines) > MAX_LINES_PER_ORDER:
            raise ValidationError(f"an order may have at most {MAX_LINES_PER_ORDER} lines")
        if len(notes) > MAX_NOTES_LENGTH:
            raise ValidationError(f"notes must be at most {MAX_NOTES_LENGTH} characters")
        discount = resolve_discount_code(discount_code)

        order_lines: list[OrderLine] = []
        for request in lines:
            sku = validate_sku(request.sku)
            quantity = validate_quantity(request.quantity)
            product = self.products.get(sku)
            if not product.active:
                raise ValidationError(f"product {sku} is not available for sale")
            order_lines.append(OrderLine(sku=sku, quantity=quantity, unit_price=product.unit_price))

        for line in order_lines:
            self.inventory.reserve(line.sku, line.quantity)

        now = self.clock.now()
        order = Order(
            customer_email=email,
            lines=tuple(order_lines),
            created_at=now,
            updated_at=now,
            discount_percent=discount,
            notes=notes.strip(),
        )
        saved = self.orders.add(order)
        logger.info("placed order %s for %s (%d items)", saved.id, email, saved.item_count)
        return self._view(saved)

    def get(self, order_id: int) -> OrderView:
        return self._view(self.orders.get(order_id))

    def list_orders(
        self,
        *,
        status: str | None = None,
        customer_email: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> list[Order]:
        """List orders newest first. ``page`` is 1-based."""
        if page < 1:
            raise ValidationError("page must be 1 or greater")
        if not 1 <= page_size <= 200:
            raise ValidationError("page_size must be between 1 and 200")
        parsed_status = _parse_status(status) if status else None
        email = validate_email(customer_email) if customer_email else None
        return self.orders.find(
            status=parsed_status, customer_email=email, page=page - 1, page_size=page_size
        )

    def confirm(self, order_id: int) -> OrderView:
        order = self.orders.get(order_id)
        updated = order.transition(OrderStatus.CONFIRMED, self.clock.now())
        saved = self.orders.update_status(updated)
        logger.info("confirmed order %s", order_id)
        return self._view(saved)

    def ship(self, order_id: int) -> OrderView:
        order = self.orders.get(order_id)
        updated = order.transition(OrderStatus.SHIPPED, self.clock.now())
        with self.db.transaction():
            for line in order.lines:
                self.inventory.ship(line.sku, line.quantity, note=f"order {order_id}")
            saved = self.orders.update_status(updated)
        logger.info("shipped order %s", order_id)
        return self._view(saved)

    def cancel(self, order_id: int, reason: str = "") -> OrderView:
        order = self.orders.get(order_id)
        updated = order.transition(OrderStatus.CANCELLED, self.clock.now())
        with self.db.transaction():
            if order.holds_reservation():
                for line in order.lines:
                    self.inventory.release(line.sku, line.quantity)
            saved = self.orders.update_status(updated)
        logger.info("cancelled order %s: %s", order_id, reason or "no reason given")
        return self._view(saved)

    def quote(self, lines: list[LineRequest], discount_code: str | None = None) -> PriceBreakdown:
        """Price a prospective order without reserving anything."""
        if not lines:
            raise ValidationError("a quote needs at least one line")
        order_lines = []
        for request in lines:
            product = self.products.get(validate_sku(request.sku))
            order_lines.append(
                OrderLine(
                    sku=product.sku,
                    quantity=validate_quantity(request.quantity),
                    unit_price=product.unit_price,
                )
            )
        now = self.clock.now()
        draft = Order(
            customer_email="quote@example.invalid",
            lines=tuple(order_lines),
            created_at=now,
            updated_at=now,
            discount_percent=resolve_discount_code(discount_code),
        )
        return price_order(draft, self.tax_rate_percent)

    def _view(self, order: Order) -> OrderView:
        return OrderView(order=order, pricing=price_order(order, self.tax_rate_percent))


def _parse_status(value: str) -> OrderStatus:
    try:
        return OrderStatus(value.lower())
    except ValueError as exc:
        allowed = ", ".join(s.value for s in OrderStatus)
        raise ValidationError(f"unknown status {value!r}; expected one of {allowed}") from exc
