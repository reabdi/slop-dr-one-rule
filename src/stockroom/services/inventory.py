"""Stock receiving, adjustments and reservations."""

from __future__ import annotations

from dataclasses import replace

from stockroom.clock import Clock
from stockroom.domain.errors import InsufficientStockError, ValidationError
from stockroom.domain.models import MovementKind, StockLevel, StockMovement
from stockroom.domain.validation import validate_quantity, validate_sku
from stockroom.log import get_logger
from stockroom.storage.db import Database
from stockroom.storage.products import ProductRepository
from stockroom.storage.stock import StockRepository

logger = get_logger(__name__)


class InventoryService:
    def __init__(
        self,
        db: Database,
        stock: StockRepository,
        products: ProductRepository,
        clock: Clock,
    ) -> None:
        self.db = db
        self.stock = stock
        self.products = products
        self.clock = clock

    def level(self, sku: str) -> StockLevel:
        sku = validate_sku(sku)
        self.products.get(sku)
        return self.stock.get(sku)

    def receive(self, sku: str, quantity: int, note: str = "") -> StockLevel:
        """Book incoming goods."""
        sku = validate_sku(sku)
        validate_quantity(quantity)
        product = self.products.get(sku)
        if not product.active:
            raise ValidationError(f"cannot receive stock for inactive product {sku}")
        with self.db.transaction():
            level = self.stock.get(sku)
            updated = replace(level, on_hand=level.on_hand + quantity)
            self.stock.save(updated)
            self._movement(sku, MovementKind.RECEIVED, quantity, note)
        logger.info("received %d x %s", quantity, sku)
        return updated

    def adjust(self, sku: str, delta: int, reason: str) -> StockLevel:
        """Correct on-hand stock after a count, breakage, etc."""
        sku = validate_sku(sku)
        if delta == 0:
            raise ValidationError("adjustment delta must not be zero")
        if not reason.strip():
            raise ValidationError("an adjustment needs a reason")
        with self.db.transaction():
            level = self.stock.get(sku)
            new_on_hand = level.on_hand + delta
            if new_on_hand < level.reserved:
                raise InsufficientStockError(sku, -delta, level.available)
            updated = replace(level, on_hand=new_on_hand)
            self.stock.save(updated)
            self._movement(sku, MovementKind.ADJUSTED, delta, reason.strip())
        logger.info("adjusted %s by %d: %s", sku, delta, reason)
        return updated

    def reserve(self, sku: str, quantity: int) -> StockLevel:
        sku = validate_sku(sku)
        validate_quantity(quantity)
        with self.db.transaction():
            level = self.stock.get(sku)
            if level.available < quantity:
                raise InsufficientStockError(sku, quantity, level.available)
            updated = replace(level, reserved=level.reserved + quantity)
            self.stock.save(updated)
        return updated

    def release(self, sku: str, quantity: int) -> StockLevel:
        sku = validate_sku(sku)
        validate_quantity(quantity)
        with self.db.transaction():
            level = self.stock.get(sku)
            updated = replace(level, reserved=max(0, level.reserved - quantity))
            self.stock.save(updated)
        return updated

    def ship(self, sku: str, quantity: int, note: str = "") -> StockLevel:
        """Turn a reservation into an outgoing movement."""
        sku = validate_sku(sku)
        validate_quantity(quantity)
        with self.db.transaction():
            level = self.stock.get(sku)
            if level.reserved < quantity or level.on_hand < quantity:
                raise InsufficientStockError(sku, quantity, level.reserved)
            updated = StockLevel(
                sku=sku,
                on_hand=level.on_hand - quantity,
                reserved=level.reserved - quantity,
            )
            self.stock.save(updated)
            self._movement(sku, MovementKind.SHIPPED, -quantity, note)
        return updated

    def history(self, sku: str, limit: int = 100) -> list[StockMovement]:
        sku = validate_sku(sku)
        self.products.get(sku)
        return self.stock.movements_for(sku, limit)

    def low_stock(self) -> list[tuple[StockLevel, int]]:
        """Active products whose available stock is under their reorder point."""
        result = []
        for product in self.products.find(active_only=True):
            level = self.stock.get(product.sku)
            if level.needs_reorder(product.reorder_point):
                result.append((level, product.reorder_point))
        return result

    def _movement(self, sku: str, kind: MovementKind, quantity: int, note: str) -> None:
        self.stock.record_movement(
            StockMovement(sku=sku, kind=kind, quantity=quantity, note=note, at=self.clock.now())
        )
