"""Convert domain/service objects to JSON-friendly dicts."""

from __future__ import annotations

from typing import Any

from stockroom.clock import to_iso
from stockroom.domain.models import Order, Product, StockLevel, StockMovement
from stockroom.services.orders import LineRequest, OrderView
from stockroom.services.reports import SalesSummary, Valuation

JSON = dict[str, Any]


def product_json(product: Product) -> JSON:
    return {
        "sku": product.sku,
        "name": product.name,
        "unit_price": product.unit_price.to_decimal_str(),
        "currency": product.unit_price.currency,
        "reorder_point": product.reorder_point,
        "active": product.active,
    }


def stock_json(level: StockLevel) -> JSON:
    return {
        "sku": level.sku,
        "on_hand": level.on_hand,
        "reserved": level.reserved,
        "available": level.available,
    }


def movement_json(movement: StockMovement) -> JSON:
    return {
        "id": movement.id,
        "sku": movement.sku,
        "kind": movement.kind.value,
        "quantity": movement.quantity,
        "note": movement.note,
        "at": to_iso(movement.at),
    }


def order_summary_json(order: Order) -> JSON:
    return {
        "id": order.id,
        "customer_email": order.customer_email,
        "status": order.status.value,
        "items": order.item_count,
        "created_at": to_iso(order.created_at),
    }


def order_json(view: OrderView) -> JSON:
    order = view.order
    return {
        **order_summary_json(order),
        "updated_at": to_iso(order.updated_at),
        "discount_percent": order.discount_percent,
        "notes": order.notes,
        "lines": [
            {
                "sku": line.sku,
                "quantity": line.quantity,
                "unit_price": line.unit_price.to_decimal_str(),
                "line_total": line.line_total.to_decimal_str(),
            }
            for line in order.lines
        ],
        "pricing": view.pricing.as_dict(),
        "history": [{"status": status.value, "at": to_iso(at)} for status, at in order.history],
    }


def valuation_json(valuation: Valuation) -> JSON:
    return {
        "lines": [
            {
                "sku": line.sku,
                "name": line.name,
                "on_hand": line.on_hand,
                "unit_price": line.unit_price.to_decimal_str(),
                "value": line.value.to_decimal_str(),
            }
            for line in valuation.lines
        ],
        "total": valuation.total.to_decimal_str(),
        "currency": valuation.total.currency,
    }


def sales_json(summary: SalesSummary) -> JSON:
    return {
        "start": to_iso(summary.start),
        "end": to_iso(summary.end),
        "order_count": summary.order_count,
        "units": summary.units,
        "revenue": summary.revenue.to_decimal_str(),
        "currency": summary.revenue.currency,
        "top_skus": [{"sku": sku, "units": units} for sku, units in summary.top_skus],
    }


def parse_lines(raw: object) -> list[LineRequest]:
    """Parse ``[{"sku": ..., "quantity": ...}, ...]`` from a request body."""
    if not isinstance(raw, list):
        raise TypeError("lines must be a list")
    result = []
    for item in raw:
        if not isinstance(item, dict) or "sku" not in item or "quantity" not in item:
            raise TypeError("each line needs 'sku' and 'quantity'")
        result.append(LineRequest(sku=str(item["sku"]), quantity=item["quantity"]))
    return result
