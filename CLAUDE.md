# Working on stockroom

This file is the short version of how we work on this codebase. Read it before
making changes; it applies to everyone, including automated assistants.

## Layout

- `src/stockroom/domain/` – entities, money, pricing and validation. Pure logic, no I/O.
- `src/stockroom/storage/` – SQLite schema, migrations and repositories.
- `src/stockroom/services/` – use cases; the only layer that combines domain and storage.
  `services/container.py` wires everything together.
- `src/stockroom/api/` – the HTTP router/server and the CLI.
- `src/stockroom/clock.py` – the clock helper. `src/stockroom/log.py` – the project logger.
- `tests/` – pytest suite. Fixtures in `tests/conftest.py` give you an in-memory
  database, a `FixedClock` and a stocked catalogue.

## Running checks

Use `make check` before every commit; it runs `make lint` (ruff), `make typecheck`
(mypy) and `make test` (pytest), and is what CI runs on pull requests. Tool versions
are pinned in `requirements-dev.txt`. The whole suite runs in about a second, so there
is no excuse for skipping it.

## Rules

Reviewers check these on every pull request.

1. **All time comes from the clock helper.** Never call `datetime.now()`,
   `datetime.utcnow()` or `time.time()` directly; take a `Clock` from
   `stockroom.clock` and call `clock.now()`. The only place allowed to read the
   system time is `SystemClock` itself, because that is what lets tests freeze
   and move time deterministically.

2. **No `print()` in `src/`.** Use `get_logger(__name__)` from `stockroom.log`
   for diagnostics, and write command output through the stream the CLI is
   given. Stray prints corrupt the CLI's JSON output and bypass log levels.

3. **`domain/` imports nothing from `storage/`, `services/` or `api/`.** The
   domain must stay pure so it can be tested and reasoned about without a
   database or a transport.

4. **`api/` does not import `storage/`.** The HTTP and CLI code go through
   `services/` (use `services.container`), so that transactions and business
   rules live in one place instead of leaking into handlers.

5. **Never delete, skip or weaken an existing test to make a change pass.** No
   `pytest.mark.skip`, no `xfail`, no loosening an assertion. If a test is
   genuinely wrong, fix it in its own change and explain why in the description;
   otherwise the test is telling you something about your change.

6. **No suppressions.** No `# type: ignore`, no `# noqa`, and no new ignore
   entries in the ruff, mypy or pytest configuration. Fix the underlying issue
   instead; a suppression hides the problem from the next person.

## Other conventions

- Money is integer cents via `Money`; never use floats for amounts.
- Schema changes are new entries appended to `MIGRATIONS` in `storage/db.py`;
  never edit a migration that has shipped.
- Domain and service failures raise subclasses of `DomainError`; the API layer
  maps them to status codes and exit codes.
- Keep changes small and focused, and add or update tests alongside the code.
- Known issues and planned work are in `TODO.md`. If you fix one, remove its entry.

## Checks that enforce the rules (Slop Doctor)

`make check` also runs `lint-imports` (in `make lint`) and the Slop Doctor ratchet
(`make ratchet`, `python3 .slop-dr/bin/check.py check`); CI runs both. What each rule is checked by:

- Rule 1: ast-grep rule `.slop-dr/rules/no-system-time.yml` (exempts `SystemClock` only).
- Rule 2: ast-grep rule `.slop-dr/rules/no-print-in-src.yml` (scoped to `src/`).
- Rules 3 and 4: import-linter contracts `domain-pure` and `api-no-storage` in `pyproject.toml`.
- Rule 5: Ruff banned-api (TID251) entries for pytest skip and xfail. Deleting a test or
  loosening an assertion is not machine-checked; reviewers still check it.
- Rule 6: the ratchet fails on any `# noqa` / `# type: ignore`, and
  `.slop-dr/checkers/no_config_ignores.py` fails on ignore entries in ruff, mypy or pytest config.

A failing check names the rule and the fix; never silence it, and never edit `.slop-dr/`
baselines, rules or checkers to get a pass.
