from __future__ import annotations

import datetime as dt
from collections.abc import Iterator

import pytest

from stockroom.clock import FixedClock
from stockroom.config import Settings
from stockroom.services.container import Services, build_services
from stockroom.services.orders import LineRequest


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(dt.datetime(2024, 3, 4, 10, 0, tzinfo=dt.UTC))


@pytest.fixture
def settings() -> Settings:
    return Settings(db_path=":memory:", tax_rate_percent=20, currency="EUR")


@pytest.fixture
def services(settings: Settings, clock: FixedClock) -> Iterator[Services]:
    svc = build_services(settings, clock)
    yield svc
    svc.close()


@pytest.fixture
def stocked(services: Services) -> Services:
    """A catalogue of three products with some stock on hand."""
    services.catalog.create_product("BOL-0001", "Hex bolt M8", "0.40", reorder_point=100)
    services.catalog.create_product("NUT-0001", "Hex nut M8", "0.15", reorder_point=100)
    services.catalog.create_product("WSH-0001", "Washer M8", "0.05", reorder_point=50)
    services.inventory.receive("BOL-0001", 500)
    services.inventory.receive("NUT-0001", 300)
    services.inventory.receive("WSH-0001", 40)
    return services


def lines(*pairs: tuple[str, int]) -> list[LineRequest]:
    return [LineRequest(sku=sku, quantity=qty) for sku, qty in pairs]
