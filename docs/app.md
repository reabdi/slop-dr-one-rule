# stockroom

Order and inventory service for a small warehouse: product catalogue, stock
receiving and adjustments, reservations, order lifecycle (pending → confirmed →
shipped, or cancelled) and a few management reports.

Pure Python 3.11+, standard library only at runtime. Data lives in a single
SQLite file.

## Quick start

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pip install -e .

export STOCKROOM_DB=./stockroom.db
stockroom init-db
stockroom product add BOL-0001 "Hex bolt M8" 0.40 --reorder-point 100
stockroom stock receive BOL-0001 500 --note "PO 1182"
stockroom order place buyer@example.com BOL-0001:20 --code WELCOME5
stockroom order confirm 1
stockroom order ship 1
stockroom report valuation
```

Without installing, `PYTHONPATH=src python -m stockroom ...` works too.

## HTTP API

`stockroom serve` starts a JSON API on `STOCKROOM_HOST:STOCKROOM_PORT`
(default `127.0.0.1:8080`).

| Method | Path | Notes |
|---|---|---|
| GET | `/health` | |
| GET, POST | `/products` | `?q=` search, `?include_inactive=true` |
| GET, PATCH | `/products/{sku}` | PATCH accepts `name`, `unit_price`, `reorder_point`, `active: false` |
| GET | `/stock/{sku}` | on hand, reserved, available |
| GET | `/stock/{sku}/movements` | `?limit=` |
| POST | `/stock/{sku}/receive` | `{"quantity": 10, "note": "..."}` |
| POST | `/stock/{sku}/adjust` | `{"delta": -2, "reason": "..."}` |
| GET | `/stock/low` | products under their reorder point |
| GET, POST | `/orders` | `?status=`, `?customer=`, `?page=` (1-based), `?page_size=` |
| POST | `/orders/quote` | price without reserving |
| GET | `/orders/{id}` | |
| POST | `/orders/{id}/confirm`, `/ship`, `/cancel` | |
| GET | `/reports/valuation`, `/reports/sales`, `/reports/status` | |

## Configuration

| Variable | Default |
|---|---|
| `STOCKROOM_DB` | `stockroom.db` |
| `STOCKROOM_TAX_RATE` | `20` (percent) |
| `STOCKROOM_CURRENCY` | `EUR` |
| `STOCKROOM_HOST` / `STOCKROOM_PORT` | `127.0.0.1` / `8080` |
| `STOCKROOM_LOG_LEVEL` | `INFO` |
| `STOCKROOM_PAGE_SIZE` | `50` |

## Development

```bash
make check      # lint + typecheck + test
make format     # apply ruff formatting and safe fixes
```

See `CLAUDE.md` for the project rules and `TODO.md` for known issues.
