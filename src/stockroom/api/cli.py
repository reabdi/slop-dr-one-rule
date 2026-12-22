"""Command-line interface: ``python -m stockroom <command> ...``.

Results are written to stdout as JSON; diagnostics go to the logger (stderr).
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import Any, TextIO

from stockroom import __version__
from stockroom.api import serializers as ser
from stockroom.clock import Clock
from stockroom.config import load_settings
from stockroom.domain.errors import DomainError, NotFoundError
from stockroom.log import configure, get_logger
from stockroom.services.container import Services, build_services
from stockroom.services.orders import LineRequest

logger = get_logger(__name__)

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_DOMAIN = 3
EXIT_NOT_FOUND = 4

Command = Callable[[Services, argparse.Namespace], Any]


def _parse_line(text: str) -> LineRequest:
    sku, sep, qty = text.partition(":")
    if not sep or not qty.isdigit():
        raise argparse.ArgumentTypeError(f"expected SKU:QTY, got {text!r}")
    return LineRequest(sku=sku, quantity=int(qty))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="stockroom", description=__doc__)
    parser.add_argument("--version", action="version", version=f"stockroom {__version__}")
    parser.add_argument("--db", help="database path (default: $STOCKROOM_DB)")
    sub = parser.add_subparsers(dest="group", required=True)

    sub.add_parser("init-db", help="create or migrate the database")
    sub.add_parser("serve", help="run the HTTP API")

    product = sub.add_parser("product").add_subparsers(dest="action", required=True)
    p_add = product.add_parser("add")
    p_add.add_argument("sku")
    p_add.add_argument("name")
    p_add.add_argument("price")
    p_add.add_argument("--reorder-point", type=int, default=0)
    p_list = product.add_parser("list")
    p_list.add_argument("--all", action="store_true", help="include inactive products")
    p_list.add_argument("--search")
    p_price = product.add_parser("price")
    p_price.add_argument("sku")
    p_price.add_argument("price")
    product.add_parser("deactivate").add_argument("sku")

    stock = sub.add_parser("stock").add_subparsers(dest="action", required=True)
    s_recv = stock.add_parser("receive")
    s_recv.add_argument("sku")
    s_recv.add_argument("quantity", type=int)
    s_recv.add_argument("--note", default="")
    s_adj = stock.add_parser("adjust")
    s_adj.add_argument("sku")
    s_adj.add_argument("delta", type=int)
    s_adj.add_argument("reason")
    stock.add_parser("show").add_argument("sku")
    stock.add_parser("low")

    order = sub.add_parser("order").add_subparsers(dest="action", required=True)
    o_place = order.add_parser("place")
    o_place.add_argument("customer_email")
    o_place.add_argument("lines", nargs="+", type=_parse_line, metavar="SKU:QTY")
    o_place.add_argument("--code", dest="discount_code")
    o_place.add_argument("--notes", default="")
    o_list = order.add_parser("list")
    o_list.add_argument("--customer")
    o_list.add_argument("--page", type=int, default=1)
    for action in ("show", "confirm", "ship"):
        order.add_parser(action).add_argument("order_id", type=int)
    o_cancel = order.add_parser("cancel")
    o_cancel.add_argument("order_id", type=int)
    o_cancel.add_argument("--reason", default="")

    report = sub.add_parser("report").add_subparsers(dest="action", required=True)
    report.add_parser("valuation")
    r_sales = report.add_parser("sales")
    r_sales.add_argument("--top", type=int, default=5)
    report.add_parser("status")
    return parser


def _product_cmd(svc: Services, args: argparse.Namespace) -> Any:
    catalog = svc.catalog
    if args.action == "add":
        return ser.product_json(
            catalog.create_product(args.sku, args.name, args.price, args.reorder_point)
        )
    if args.action == "list":
        products = catalog.list_products(include_inactive=args.all, search=args.search)
        return [ser.product_json(p) for p in products]
    if args.action == "price":
        return ser.product_json(catalog.update_price(args.sku, args.price))
    return ser.product_json(catalog.deactivate(args.sku))


def _stock_cmd(svc: Services, args: argparse.Namespace) -> Any:
    inventory = svc.inventory
    if args.action == "receive":
        return ser.stock_json(inventory.receive(args.sku, args.quantity, args.note))
    if args.action == "adjust":
        return ser.stock_json(inventory.adjust(args.sku, args.delta, args.reason))
    if args.action == "show":
        return ser.stock_json(inventory.level(args.sku))
    return [
        {**ser.stock_json(level), "reorder_point": point} for level, point in inventory.low_stock()
    ]


def _order_cmd(svc: Services, args: argparse.Namespace) -> Any:
    orders = svc.orders
    if args.action == "place":
        return ser.order_json(
            orders.place_order(args.customer_email, args.lines, args.discount_code, args.notes)
        )
    if args.action == "list":
        found = orders.list_orders(customer_email=args.customer, page=args.page)
        return [ser.order_summary_json(o) for o in found]
    if args.action == "show":
        return ser.order_json(orders.get(args.order_id))
    if args.action == "confirm":
        return ser.order_json(orders.confirm(args.order_id))
    if args.action == "ship":
        return ser.order_json(orders.ship(args.order_id))
    return ser.order_json(orders.cancel(args.order_id, args.reason))


def _report_cmd(svc: Services, args: argparse.Namespace) -> Any:
    if args.action == "valuation":
        return ser.valuation_json(svc.reports.valuation())
    if args.action == "sales":
        return ser.sales_json(svc.reports.sales_summary(top=args.top))
    return svc.reports.status_counts()


COMMANDS: dict[str, Command] = {
    "product": _product_cmd,
    "stock": _stock_cmd,
    "order": _order_cmd,
    "report": _report_cmd,
}


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    env: Mapping[str, str] | None = None,
    clock: Clock | None = None,
) -> int:
    out = stdout or sys.stdout
    args = build_parser().parse_args(argv)
    settings = load_settings(env)
    if args.db:
        settings = dataclasses.replace(settings, db_path=args.db)
    configure(settings.log_level)

    services = build_services(settings, clock)
    try:
        if args.group == "init-db":
            result: Any = {"db": settings.db_path, "schema_version": services.db.schema_version()}
        elif args.group == "serve":
            from stockroom.api.http import serve

            serve(services)
            return EXIT_OK
        else:
            result = COMMANDS[args.group](services, args)
    except NotFoundError as exc:
        logger.error("%s", exc)
        return EXIT_NOT_FOUND
    except DomainError as exc:
        logger.error("%s", exc)
        return EXIT_DOMAIN
    finally:
        if args.group != "serve":
            services.close()

    out.write(json.dumps(result, indent=2) + "\n")
    return EXIT_OK
