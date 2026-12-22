"""Product catalogue management."""

from __future__ import annotations

from stockroom.domain.errors import ValidationError
from stockroom.domain.models import Product
from stockroom.domain.money import Money
from stockroom.domain.validation import validate_name, validate_quantity, validate_sku
from stockroom.log import get_logger
from stockroom.storage.products import ProductRepository

logger = get_logger(__name__)


class CatalogService:
    def __init__(self, products: ProductRepository, currency: str = "EUR") -> None:
        self.products = products
        self.currency = currency

    def create_product(
        self, sku: str, name: str, unit_price: str, reorder_point: int = 0
    ) -> Product:
        price = Money.parse(unit_price, self.currency)
        product = Product.create(sku, name, price, reorder_point)
        self.products.add(product)
        logger.info("created product %s (%s)", product.sku, product.name)
        return product

    def get(self, sku: str) -> Product:
        return self.products.get(validate_sku(sku))

    def list_products(
        self, *, include_inactive: bool = False, search: str | None = None
    ) -> list[Product]:
        return self.products.find(active_only=not include_inactive, name_contains=search)

    def update_price(self, sku: str, unit_price: str) -> Product:
        product = self.get(sku)
        updated = product.with_price(Money.parse(unit_price, self.currency))
        self.products.update(updated)
        logger.info(
            "price of %s changed from %s to %s",
            product.sku,
            product.unit_price.format(),
            updated.unit_price.format(),
        )
        return updated

    def rename(self, sku: str, name: str) -> Product:
        product = self.get(sku)
        updated = Product(
            sku=product.sku,
            name=validate_name(name),
            unit_price=product.unit_price,
            reorder_point=product.reorder_point,
            active=product.active,
        )
        return self.products.update(updated)

    def set_reorder_point(self, sku: str, reorder_point: int) -> Product:
        product = self.get(sku)
        updated = Product(
            sku=product.sku,
            name=product.name,
            unit_price=product.unit_price,
            reorder_point=validate_quantity(reorder_point, allow_zero=True),
            active=product.active,
        )
        return self.products.update(updated)

    def deactivate(self, sku: str) -> Product:
        product = self.get(sku)
        if not product.active:
            raise ValidationError(f"product {product.sku} is already inactive")
        updated = product.deactivated()
        self.products.update(updated)
        logger.info("deactivated product %s", product.sku)
        return updated
