import datetime as dt
import io
import json
import logging
from pathlib import Path

import pytest

from stockroom.api.cli import EXIT_DOMAIN, EXIT_NOT_FOUND, EXIT_OK, main
from stockroom.clock import FixedClock, from_iso, to_iso
from stockroom.config import load_settings
from stockroom.log import configure, get_logger


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return {"STOCKROOM_DB": str(tmp_path / "cli.db"), "STOCKROOM_LOG_LEVEL": "WARNING"}


def run(env: dict[str, str], *argv: str) -> tuple[int, object]:
    out = io.StringIO()
    code = main(list(argv), stdout=out, env=env, clock=FixedClock())
    text = out.getvalue()
    return code, json.loads(text) if text else None


def test_cli_end_to_end(env: dict[str, str]) -> None:
    assert run(env, "init-db")[0] == EXIT_OK
    code, product = run(env, "product", "add", "BOL-0001", "Hex bolt", "0.40")
    assert code == EXIT_OK
    assert product == {
        "sku": "BOL-0001",
        "name": "Hex bolt",
        "unit_price": "0.40",
        "currency": "EUR",
        "reorder_point": 0,
        "active": True,
    }
    run(env, "stock", "receive", "BOL-0001", "100")
    code, order = run(env, "order", "place", "a@b.example", "BOL-0001:10")
    assert code == EXIT_OK
    assert isinstance(order, dict)
    assert order["status"] == "pending"
    run(env, "order", "confirm", str(order["id"]))
    code, shipped = run(env, "order", "ship", str(order["id"]))
    assert isinstance(shipped, dict)
    assert shipped["status"] == "shipped"
    code, level = run(env, "stock", "show", "BOL-0001")
    assert level == {"sku": "BOL-0001", "on_hand": 90, "reserved": 0, "available": 90}


def test_cli_lists_and_reports(env: dict[str, str]) -> None:
    run(env, "product", "add", "BOL-0001", "Hex bolt", "0.40", "--reorder-point", "5")
    code, products = run(env, "product", "list")
    assert isinstance(products, list) and len(products) == 1
    code, low = run(env, "stock", "low")
    assert isinstance(low, list) and low[0]["sku"] == "BOL-0001"
    code, valuation = run(env, "report", "valuation")
    assert isinstance(valuation, dict) and valuation["total"] == "0.00"


def test_cli_exit_codes(env: dict[str, str]) -> None:
    assert run(env, "stock", "show", "ZZZ-0001")[0] == EXIT_NOT_FOUND
    run(env, "product", "add", "BOL-0001", "Hex bolt", "0.40")
    assert run(env, "order", "place", "a@b.example", "BOL-0001:1")[0] == EXIT_DOMAIN


def test_cli_rejects_malformed_line(env: dict[str, str]) -> None:
    with pytest.raises(SystemExit):
        run(env, "order", "place", "a@b.example", "BOL-0001")


def test_settings_from_env() -> None:
    settings = load_settings({"STOCKROOM_TAX_RATE": "7", "STOCKROOM_CURRENCY": "usd"})
    assert settings.tax_rate_percent == 7
    assert settings.currency == "USD"
    assert load_settings({}).http_port == 8080
    with pytest.raises(ValueError):
        load_settings({"STOCKROOM_PORT": "eighty"})


def test_fixed_clock() -> None:
    clock = FixedClock(dt.datetime(2024, 1, 1, tzinfo=dt.UTC))
    clock.advance(days=1, hours=2)
    assert clock.now() == dt.datetime(2024, 1, 2, 2, tzinfo=dt.UTC)
    with pytest.raises(ValueError):
        FixedClock(dt.datetime(2024, 1, 1))


def test_iso_roundtrip() -> None:
    value = dt.datetime(2024, 1, 1, 12, 30, tzinfo=dt.UTC)
    assert from_iso(to_iso(value)) == value
    assert from_iso("2024-01-01T00:00:00").tzinfo is not None


def test_logger_names() -> None:
    assert get_logger("stockroom.services").name == "stockroom.services"
    assert get_logger("thing").name == "stockroom.thing"
    configure("DEBUG")
    configure("DEBUG")
    root = logging.getLogger("stockroom")
    assert len(root.handlers) == 1
    configure("WARNING")
