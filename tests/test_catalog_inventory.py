import pytest

from stockroom.clock import FixedClock
from stockroom.domain.errors import (
    ConflictError,
    InsufficientStockError,
    NotFoundError,
    ValidationError,
)
from stockroom.domain.models import MovementKind
from stockroom.services.container import Services

# -- catalog ----------------------------------------------------------------


def test_create_and_get_product(services: Services) -> None:
    product = services.catalog.create_product("bol-0001", "Hex bolt", "0.40", 25)
    assert product.sku == "BOL-0001"
    assert services.catalog.get("bol-0001").unit_price.cents == 40


def test_create_duplicate_product(services: Services) -> None:
    services.catalog.create_product("BOL-0001", "Hex bolt", "0.40")
    with pytest.raises(ConflictError):
        services.catalog.create_product("BOL-0001", "Other", "1.00")


def test_create_product_bad_price(services: Services) -> None:
    with pytest.raises(ValidationError):
        services.catalog.create_product("BOL-0001", "Hex bolt", "cheap")


def test_update_price_and_rename(stocked: Services) -> None:
    stocked.catalog.update_price("BOL-0001", "0.45")
    stocked.catalog.rename("BOL-0001", "Hex bolt M8 zinc")
    product = stocked.catalog.get("BOL-0001")
    assert product.unit_price.cents == 45
    assert product.name == "Hex bolt M8 zinc"


def test_set_reorder_point(stocked: Services) -> None:
    assert stocked.catalog.set_reorder_point("WSH-0001", 10).reorder_point == 10


def test_deactivate_hides_from_listing(stocked: Services) -> None:
    stocked.catalog.deactivate("NUT-0001")
    assert [p.sku for p in stocked.catalog.list_products()] == ["BOL-0001", "WSH-0001"]
    assert len(stocked.catalog.list_products(include_inactive=True)) == 3
    with pytest.raises(ValidationError):
        stocked.catalog.deactivate("NUT-0001")


def test_search_products(stocked: Services) -> None:
    assert [p.sku for p in stocked.catalog.list_products(search="nut")] == ["NUT-0001"]


def test_get_unknown_product(services: Services) -> None:
    with pytest.raises(NotFoundError):
        services.catalog.get("ABC-0000")


# -- inventory --------------------------------------------------------------


def test_receive_increases_on_hand(stocked: Services) -> None:
    level = stocked.inventory.receive("BOL-0001", 100, note="PO 1182")
    assert level.on_hand == 600
    assert stocked.inventory.level("BOL-0001").on_hand == 600


def test_receive_records_movement_with_clock_time(stocked: Services, clock: FixedClock) -> None:
    clock.advance(hours=3)
    stocked.inventory.receive("BOL-0001", 5, note="top-up")
    latest = stocked.inventory.history("BOL-0001")[0]
    assert latest.kind is MovementKind.RECEIVED
    assert latest.quantity == 5
    assert latest.note == "top-up"
    assert latest.at == clock.now()


def test_receive_rejects_inactive_product(stocked: Services) -> None:
    stocked.catalog.deactivate("BOL-0001")
    with pytest.raises(ValidationError):
        stocked.inventory.receive("BOL-0001", 1)


def test_receive_rejects_bad_quantity(stocked: Services) -> None:
    with pytest.raises(ValidationError):
        stocked.inventory.receive("BOL-0001", 0)


def test_adjust_down_and_up(stocked: Services) -> None:
    assert stocked.inventory.adjust("BOL-0001", -20, "damaged").on_hand == 480
    assert stocked.inventory.adjust("BOL-0001", 5, "found in bin").on_hand == 485
    kinds = [m.kind for m in stocked.inventory.history("BOL-0001")]
    assert kinds[:2] == [MovementKind.ADJUSTED, MovementKind.ADJUSTED]


def test_adjust_requires_reason_and_delta(stocked: Services) -> None:
    with pytest.raises(ValidationError):
        stocked.inventory.adjust("BOL-0001", -1, "  ")
    with pytest.raises(ValidationError):
        stocked.inventory.adjust("BOL-0001", 0, "count")


def test_adjust_cannot_go_below_reserved(stocked: Services) -> None:
    stocked.inventory.reserve("WSH-0001", 30)
    with pytest.raises(InsufficientStockError):
        stocked.inventory.adjust("WSH-0001", -15, "count")


def test_reserve_and_release(stocked: Services) -> None:
    level = stocked.inventory.reserve("NUT-0001", 120)
    assert (level.reserved, level.available) == (120, 180)
    level = stocked.inventory.release("NUT-0001", 20)
    assert level.reserved == 100


def test_reserve_more_than_available(stocked: Services) -> None:
    with pytest.raises(InsufficientStockError) as info:
        stocked.inventory.reserve("WSH-0001", 41)
    assert info.value.available == 40


def test_ship_consumes_reservation(stocked: Services) -> None:
    stocked.inventory.reserve("BOL-0001", 50)
    level = stocked.inventory.ship("BOL-0001", 50, note="order 1")
    assert (level.on_hand, level.reserved) == (450, 0)
    assert stocked.inventory.history("BOL-0001")[0].quantity == -50


def test_ship_without_reservation_fails(stocked: Services) -> None:
    with pytest.raises(InsufficientStockError):
        stocked.inventory.ship("BOL-0001", 1)


def test_low_stock(stocked: Services) -> None:
    low = stocked.inventory.low_stock()
    assert [(level.sku, point) for level, point in low] == [("WSH-0001", 50)]
    stocked.inventory.reserve("NUT-0001", 250)
    assert [level.sku for level, _ in stocked.inventory.low_stock()] == ["NUT-0001", "WSH-0001"]


def test_unknown_sku_in_inventory(services: Services) -> None:
    with pytest.raises(NotFoundError):
        services.inventory.level("ABC-0000")
