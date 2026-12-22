"""Wires repositories and services together.

The API layer gets everything it needs from here and never touches storage.
"""

from __future__ import annotations

from dataclasses import dataclass

from stockroom.clock import Clock, SystemClock
from stockroom.config import Settings
from stockroom.services.catalog import CatalogService
from stockroom.services.inventory import InventoryService
from stockroom.services.orders import OrderService
from stockroom.services.reports import ReportService
from stockroom.storage.db import Database, open_database
from stockroom.storage.orders import OrderRepository
from stockroom.storage.products import ProductRepository
from stockroom.storage.stock import StockRepository


@dataclass
class Services:
    catalog: CatalogService
    inventory: InventoryService
    orders: OrderService
    reports: ReportService
    db: Database
    settings: Settings

    def close(self) -> None:
        self.db.close()


def build_services(settings: Settings, clock: Clock | None = None) -> Services:
    clock = clock or SystemClock()
    db = open_database(settings.db_path)
    products = ProductRepository(db)
    stock = StockRepository(db)
    orders = OrderRepository(db)
    inventory = InventoryService(db, stock, products, clock)
    return Services(
        catalog=CatalogService(products, settings.currency),
        inventory=inventory,
        orders=OrderService(db, orders, products, inventory, clock, settings.tax_rate_percent),
        reports=ReportService(
            products, stock, orders, clock, settings.tax_rate_percent, settings.currency
        ),
        db=db,
        settings=settings,
    )
