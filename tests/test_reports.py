import datetime as dt

import pytest

from conftest import lines
from stockroom.clock import FixedClock
from stockroom.domain.errors import ValidationError
from stockroom.services.container import Services


def test_valuation(stocked: Services) -> None:
    valuation = stocked.reports.valuation()
    # 500 * 0.40 + 300 * 0.15 + 40 * 0.05
    assert valuation.total.cents == 20000 + 4500 + 200
    assert [line.sku for line in valuation.lines] == ["BOL-0001", "NUT-0001", "WSH-0001"]


def test_valuation_skips_empty_stock(services: Services) -> None:
    services.catalog.create_product("BOL-0001", "Bolt", "1.00")
    assert services.reports.valuation().lines == []


def test_sales_summary(stocked: Services, clock: FixedClock) -> None:
    stocked.orders.place_order("a@b.example", lines(("BOL-0001", 10), ("NUT-0001", 5)))
    stocked.orders.place_order("c@d.example", lines(("NUT-0001", 10)))
    clock.advance(minutes=1)
    summary = stocked.reports.sales_summary(top=1)
    assert summary.order_count == 2
    assert summary.units == 25
    assert summary.top_skus == [("NUT-0001", 15)]
    # (4.00 + 0.75) * 1.2 + 1.50 * 1.2
    assert summary.revenue.cents == 570 + 180


def test_sales_summary_window(stocked: Services, clock: FixedClock) -> None:
    stocked.orders.place_order("a@b.example", lines(("BOL-0001", 1)))
    clock.advance(days=40)
    assert stocked.reports.sales_summary().order_count == 0


def test_sales_summary_rejects_inverted_range(stocked: Services) -> None:
    now = dt.datetime(2024, 1, 2, tzinfo=dt.UTC)
    with pytest.raises(ValidationError):
        stocked.reports.sales_summary(start=now, end=now)


def test_status_counts(stocked: Services) -> None:
    view = stocked.orders.place_order("a@b.example", lines(("BOL-0001", 1)))
    stocked.orders.place_order("a@b.example", lines(("BOL-0001", 1)))
    assert view.order.id is not None
    stocked.orders.confirm(view.order.id)
    counts = stocked.reports.status_counts()
    assert counts["pending"] == 1
    assert counts["confirmed"] == 1
    assert counts["shipped"] == 0


def test_open_order_age(stocked: Services, clock: FixedClock) -> None:
    view = stocked.orders.place_order("a@b.example", lines(("BOL-0001", 1)))
    clock.advance(hours=5, minutes=30)
    assert stocked.reports.open_order_age_hours() == {view.order.id: 5.5}
