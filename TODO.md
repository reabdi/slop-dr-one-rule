# TODO

Known bugs and planned work, roughly grouped by layer. Remove an entry when it
is fixed.

## Domain

- [ ] **SKU validation accepts trailing characters.** `validate_sku("ABC-12345XYZ")`
  passes because `SKU_PATTERN` is only anchored at the start. A SKU must be exactly
  three letters, a dash and four digits.
- [ ] **Percentages round half to even.** `Money.percent` uses `round()`, so 1% of
  2.50 is 0.02 but 1% of 3.50 is 0.04. Finance wants half-up rounding for discounts
  and tax.
- [ ] **Bulk tiers miss their exact thresholds.** Ordering exactly 100 units gets the
  5% tier instead of 10% (same at 50 and 20). Tiers should apply at "N or more".

## Storage

- [ ] **Product search treats `%` and `_` as wildcards.** `ProductRepository.find`
  passes `name_contains` straight into `LIKE`, so searching for `%` returns every
  product. Escape the pattern.
- [ ] **Missing indexes.** `stock_movements(sku)` and `order_lines(sku)` have no
  index, and the movement history and sales queries scan the whole table. Add a
  migration.

## Services

- [ ] **`place_order` leaks reservations.** Lines are reserved one by one outside a
  transaction; if a later line fails with insufficient stock, the earlier lines stay
  reserved. Reserve everything atomically.
- [ ] **Sales summary counts cancelled orders.** `ReportService.sales_summary`
  includes cancelled orders in the order count, units and revenue.
- [ ] **Expire stale pending orders.** Pending orders older than 48 hours should be
  cancelled automatically and their reservations released. Add a service method
  (driven by the clock) and a CLI command to run it.

## API / CLI

- [ ] **Malformed JSON returns 500.** A request body that is not valid JSON hits the
  generic handler and returns 500 with a stack trace in the log. It should be a 400.
- [ ] **`PATCH /products/{sku}` is not atomic.** Each field is applied separately, so
  a request with a valid `name` and an invalid `unit_price` renames the product and
  then returns 400.
- [ ] **CLI `order list` has no status filter.** The HTTP API supports `?status=`;
  add `--status` to the CLI.

## Reports

- [ ] **CSV export for the valuation report.** Accounting wants
  `stockroom report valuation --format csv` (and `GET /reports/valuation?format=csv`).
