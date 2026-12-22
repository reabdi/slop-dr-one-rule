import json
from typing import Any

import pytest

from stockroom.api.routes import Router
from stockroom.clock import FixedClock
from stockroom.services.container import Services
from stockroom.storage.db import MIGRATIONS


@pytest.fixture
def router(stocked: Services) -> Router:
    return Router(stocked)


def call(router: Router, method: str, path: str, body: Any = None, **query: str) -> tuple[int, Any]:
    raw = json.dumps(body).encode() if body is not None else b""
    return router.handle(method, path, query, raw)


def place(router: Router, *pairs: tuple[str, int]) -> int:
    status, payload = call(
        router,
        "POST",
        "/orders",
        {"customer_email": "a@b.example", "lines": [{"sku": s, "quantity": q} for s, q in pairs]},
    )
    assert status == 201, payload
    return int(payload["id"])


def test_health(router: Router) -> None:
    status, payload = call(router, "GET", "/health")
    assert status == 200
    assert payload == {
        "status": "ok",
        "schema_version": len(MIGRATIONS),
        "expected_schema_version": len(MIGRATIONS),
    }


def test_health_reports_schema_mismatch_as_degraded(router: Router) -> None:
    router.services.db.conn.execute("PRAGMA user_version = 1")

    status, payload = call(router, "GET", "/health")

    assert status == 200
    assert payload == {
        "status": "degraded",
        "schema_version": 1,
        "expected_schema_version": len(MIGRATIONS),
    }


def test_unknown_route_and_method(router: Router) -> None:
    assert call(router, "GET", "/nope")[0] == 404
    status, payload = call(router, "DELETE", "/products")
    assert status == 405
    assert payload["allowed"] == ["GET", "POST"]


def test_trailing_slash_is_ignored(router: Router) -> None:
    assert call(router, "GET", "/products/")[0] == 200


def test_list_and_get_products(router: Router) -> None:
    status, payload = call(router, "GET", "/products")
    assert status == 200
    assert [p["sku"] for p in payload] == ["BOL-0001", "NUT-0001", "WSH-0001"]
    status, payload = call(router, "GET", "/products/bol-0001")
    assert payload["unit_price"] == "0.40"


def test_create_product(router: Router) -> None:
    body = {"sku": "SCR-0001", "name": "Wood screw", "unit_price": "0.08", "reorder_point": 200}
    status, payload = call(router, "POST", "/products", body)
    assert status == 201
    assert payload["sku"] == "SCR-0001"
    assert call(router, "POST", "/products", body)[0] == 409


def test_create_product_missing_field(router: Router) -> None:
    status, payload = call(router, "POST", "/products", {"sku": "SCR-0001"})
    assert status == 400
    assert "bad request" in payload["error"]


def test_create_product_invalid_sku(router: Router) -> None:
    body = {"sku": "screw", "name": "Wood screw", "unit_price": "0.08"}
    assert call(router, "POST", "/products", body)[0] == 400


def test_patch_product(router: Router) -> None:
    status, payload = call(
        router, "PATCH", "/products/NUT-0001", {"unit_price": "0.20", "name": "Nyloc nut M8"}
    )
    assert status == 200
    assert payload["unit_price"] == "0.20"
    assert payload["name"] == "Nyloc nut M8"
    status, payload = call(router, "PATCH", "/products/NUT-0001", {"active": False})
    assert payload["active"] is False


def test_stock_endpoints(router: Router) -> None:
    status, payload = call(router, "POST", "/stock/WSH-0001/receive", {"quantity": 100})
    assert status == 200
    assert payload["on_hand"] == 140
    status, payload = call(router, "POST", "/stock/WSH-0001/adjust", {"delta": -10, "reason": "x"})
    assert payload["on_hand"] == 130
    status, payload = call(router, "GET", "/stock/WSH-0001/movements", limit="1")
    assert len(payload) == 1
    assert payload[0]["kind"] == "adjusted"


def test_low_stock_endpoint(router: Router) -> None:
    status, payload = call(router, "GET", "/stock/low")
    assert status == 200
    assert payload == [
        {"sku": "WSH-0001", "on_hand": 40, "reserved": 0, "available": 40, "reorder_point": 50}
    ]


def test_order_flow_over_api(router: Router) -> None:
    order_id = place(router, ("BOL-0001", 5))
    assert call(router, "POST", f"/orders/{order_id}/confirm")[0] == 200
    status, payload = call(router, "POST", f"/orders/{order_id}/ship")
    assert status == 200
    assert payload["status"] == "shipped"
    assert payload["pricing"]["total"] == "2.40"
    assert [h["status"] for h in payload["history"]] == ["pending", "confirmed", "shipped"]


def test_order_errors_map_to_status_codes(router: Router) -> None:
    order_id = place(router, ("BOL-0001", 5))
    assert call(router, "POST", f"/orders/{order_id}/ship")[0] == 409
    assert call(router, "GET", "/orders/999")[0] == 404
    assert call(router, "GET", "/orders/abc")[0] == 404
    status, _ = call(
        router,
        "POST",
        "/orders",
        {"customer_email": "a@b.example", "lines": [{"sku": "WSH-0001", "quantity": 999}]},
    )
    assert status == 409


def test_cancel_with_reason(router: Router) -> None:
    order_id = place(router, ("NUT-0001", 3))
    status, payload = call(router, "POST", f"/orders/{order_id}/cancel", {"reason": "dup"})
    assert status == 200
    assert payload["status"] == "cancelled"


def test_list_orders_endpoint(router: Router) -> None:
    place(router, ("BOL-0001", 1))
    place(router, ("NUT-0001", 1))
    status, payload = call(router, "GET", "/orders", status="pending")
    assert status == 200
    assert len(payload) == 2
    assert call(router, "GET", "/orders", page="x")[0] == 400


def test_quote_endpoint(router: Router) -> None:
    status, payload = call(
        router, "POST", "/orders/quote", {"lines": [{"sku": "BOL-0001", "quantity": 10}]}
    )
    assert status == 200
    assert payload["total"] == "4.80"


def test_lines_must_be_a_list(router: Router) -> None:
    status, _ = call(router, "POST", "/orders", {"customer_email": "a@b.example", "lines": "x"})
    assert status == 400


def test_reports_endpoints(router: Router, clock: FixedClock) -> None:
    place(router, ("BOL-0001", 2))
    clock.advance(minutes=5)
    status, payload = call(router, "GET", "/reports/valuation")
    assert status == 200
    assert payload["total"] == "247.00"
    status, payload = call(router, "GET", "/reports/sales", top="2")
    assert payload["order_count"] == 1
    status, payload = call(router, "GET", "/reports/status")
    assert payload["pending"] == 1
