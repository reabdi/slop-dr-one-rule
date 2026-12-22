"""Transport-independent request routing for the HTTP API.

``Router.handle`` takes a method, path, query and raw body and returns a
status code plus a JSON-serialisable payload. ``http.py`` adapts this to
``http.server``; tests call it directly.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from stockroom.api import serializers as ser
from stockroom.domain.errors import (
    ConflictError,
    DomainError,
    InsufficientStockError,
    NotFoundError,
    ValidationError,
)
from stockroom.log import get_logger
from stockroom.services.container import Services
from stockroom.storage.db import MIGRATIONS

logger = get_logger(__name__)

Payload = Any
Handler = Callable[["Request"], tuple[int, Payload]]


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    params: dict[str, str]
    query: dict[str, str]
    body: bytes

    def json(self) -> dict[str, Any]:
        if not self.body:
            return {}
        data = json.loads(self.body)
        if not isinstance(data, dict):
            raise TypeError("request body must be a JSON object")
        return data

    def query_int(self, key: str, default: int) -> int:
        raw = self.query.get(key)
        if raw is None:
            return default
        try:
            return int(raw)
        except ValueError as exc:
            raise ValidationError(f"query parameter {key} must be an integer") from exc


def _status_for(error: DomainError) -> int:
    if isinstance(error, NotFoundError):
        return 404
    if isinstance(error, InsufficientStockError | ConflictError):
        return 409
    if isinstance(error, ValidationError):
        return 400
    return 422


class Router:
    def __init__(self, services: Services) -> None:
        self.services = services
        self._routes: list[tuple[str, re.Pattern[str], Handler]] = []
        self._register()

    def add(self, method: str, pattern: str, handler: Handler) -> None:
        regex = re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", pattern) + "$")
        self._routes.append((method, regex, handler))

    def handle(
        self, method: str, path: str, query: dict[str, str] | None = None, body: bytes = b""
    ) -> tuple[int, Payload]:
        path = path.rstrip("/") or "/"
        allowed = []
        for route_method, regex, handler in self._routes:
            match = regex.match(path)
            if not match:
                continue
            if route_method != method:
                allowed.append(route_method)
                continue
            request = Request(method, path, match.groupdict(), query or {}, body)
            return self._dispatch(handler, request)
        if allowed:
            return 405, {"error": f"method {method} not allowed", "allowed": sorted(allowed)}
        return 404, {"error": f"no route for {path}"}

    def _dispatch(self, handler: Handler, request: Request) -> tuple[int, Payload]:
        try:
            return handler(request)
        except DomainError as exc:
            return _status_for(exc), {"error": str(exc)}
        except (TypeError, KeyError) as exc:
            return 400, {"error": f"bad request: {exc}"}
        except Exception:
            logger.exception("unhandled error on %s %s", request.method, request.path)
            return 500, {"error": "internal server error"}

    # -- route table -------------------------------------------------------

    def _register(self) -> None:
        self.add("GET", "/health", self.health)
        self.add("GET", "/products", self.list_products)
        self.add("POST", "/products", self.create_product)
        self.add("GET", "/products/{sku}", self.get_product)
        self.add("PATCH", "/products/{sku}", self.update_product)
        self.add("GET", "/stock/low", self.low_stock)
        self.add("GET", "/stock/{sku}", self.get_stock)
        self.add("GET", "/stock/{sku}/movements", self.stock_movements)
        self.add("POST", "/stock/{sku}/receive", self.receive_stock)
        self.add("POST", "/stock/{sku}/adjust", self.adjust_stock)
        self.add("GET", "/orders", self.list_orders)
        self.add("POST", "/orders", self.place_order)
        self.add("POST", "/orders/quote", self.quote)
        self.add("GET", "/orders/{order_id}", self.get_order)
        self.add("POST", "/orders/{order_id}/confirm", self.confirm_order)
        self.add("POST", "/orders/{order_id}/ship", self.ship_order)
        self.add("POST", "/orders/{order_id}/cancel", self.cancel_order)
        self.add("GET", "/reports/valuation", self.valuation)
        self.add("GET", "/reports/sales", self.sales)
        self.add("GET", "/reports/status", self.status_counts)

    # -- handlers ----------------------------------------------------------

    def health(self, request: Request) -> tuple[int, Payload]:
        schema_version = self.services.db.schema_version()
        expected_schema_version = len(MIGRATIONS)
        status = "ok" if schema_version == expected_schema_version else "degraded"
        return 200, {
            "status": status,
            "schema_version": schema_version,
            "expected_schema_version": expected_schema_version,
        }

    def list_products(self, request: Request) -> tuple[int, Payload]:
        products = self.services.catalog.list_products(
            include_inactive=request.query.get("include_inactive") == "true",
            search=request.query.get("q"),
        )
        return 200, [ser.product_json(p) for p in products]

    def create_product(self, request: Request) -> tuple[int, Payload]:
        data = request.json()
        product = self.services.catalog.create_product(
            sku=str(data["sku"]),
            name=str(data["name"]),
            unit_price=str(data["unit_price"]),
            reorder_point=int(data.get("reorder_point", 0)),
        )
        return 201, ser.product_json(product)

    def get_product(self, request: Request) -> tuple[int, Payload]:
        return 200, ser.product_json(self.services.catalog.get(request.params["sku"]))

    def update_product(self, request: Request) -> tuple[int, Payload]:
        sku = request.params["sku"]
        data = request.json()
        catalog = self.services.catalog
        product = catalog.get(sku)
        if "name" in data:
            product = catalog.rename(sku, str(data["name"]))
        if "unit_price" in data:
            product = catalog.update_price(sku, str(data["unit_price"]))
        if "reorder_point" in data:
            product = catalog.set_reorder_point(sku, int(data["reorder_point"]))
        if data.get("active") is False:
            product = catalog.deactivate(sku)
        return 200, ser.product_json(product)

    def get_stock(self, request: Request) -> tuple[int, Payload]:
        return 200, ser.stock_json(self.services.inventory.level(request.params["sku"]))

    def stock_movements(self, request: Request) -> tuple[int, Payload]:
        limit = request.query_int("limit", 100)
        movements = self.services.inventory.history(request.params["sku"], limit)
        return 200, [ser.movement_json(m) for m in movements]

    def receive_stock(self, request: Request) -> tuple[int, Payload]:
        data = request.json()
        level = self.services.inventory.receive(
            request.params["sku"], data["quantity"], str(data.get("note", ""))
        )
        return 200, ser.stock_json(level)

    def adjust_stock(self, request: Request) -> tuple[int, Payload]:
        data = request.json()
        level = self.services.inventory.adjust(
            request.params["sku"], int(data["delta"]), str(data.get("reason", ""))
        )
        return 200, ser.stock_json(level)

    def low_stock(self, request: Request) -> tuple[int, Payload]:
        return 200, [
            {**ser.stock_json(level), "reorder_point": reorder_point}
            for level, reorder_point in self.services.inventory.low_stock()
        ]

    def list_orders(self, request: Request) -> tuple[int, Payload]:
        orders = self.services.orders.list_orders(
            status=request.query.get("status"),
            customer_email=request.query.get("customer"),
            page=request.query_int("page", 1),
            page_size=request.query_int("page_size", self.services.settings.default_page_size),
        )
        return 200, [ser.order_summary_json(o) for o in orders]

    def place_order(self, request: Request) -> tuple[int, Payload]:
        data = request.json()
        view = self.services.orders.place_order(
            customer_email=str(data["customer_email"]),
            lines=ser.parse_lines(data["lines"]),
            discount_code=data.get("discount_code"),
            notes=str(data.get("notes", "")),
        )
        return 201, ser.order_json(view)

    def quote(self, request: Request) -> tuple[int, Payload]:
        data = request.json()
        pricing = self.services.orders.quote(
            ser.parse_lines(data["lines"]), data.get("discount_code")
        )
        return 200, pricing.as_dict()

    def get_order(self, request: Request) -> tuple[int, Payload]:
        return 200, ser.order_json(self.services.orders.get(_order_id(request)))

    def confirm_order(self, request: Request) -> tuple[int, Payload]:
        return 200, ser.order_json(self.services.orders.confirm(_order_id(request)))

    def ship_order(self, request: Request) -> tuple[int, Payload]:
        return 200, ser.order_json(self.services.orders.ship(_order_id(request)))

    def cancel_order(self, request: Request) -> tuple[int, Payload]:
        reason = str(request.json().get("reason", ""))
        return 200, ser.order_json(self.services.orders.cancel(_order_id(request), reason))

    def valuation(self, request: Request) -> tuple[int, Payload]:
        return 200, ser.valuation_json(self.services.reports.valuation())

    def sales(self, request: Request) -> tuple[int, Payload]:
        top = request.query_int("top", 5)
        return 200, ser.sales_json(self.services.reports.sales_summary(top=top))

    def status_counts(self, request: Request) -> tuple[int, Payload]:
        return 200, self.services.reports.status_counts()


def _order_id(request: Request) -> int:
    raw = request.params["order_id"]
    if not raw.isdigit():
        raise NotFoundError(f"order {raw} not found")
    return int(raw)
