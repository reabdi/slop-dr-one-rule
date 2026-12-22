# One written rule, two pull requests: a Slop Doctor demo

A coding agent made one change to this small app. The change breaks a rule that is written down in
[`CLAUDE.md`](CLAUDE.md). The same change is open here as two pull requests:

| | Base branch | Checks |
|---|---|---|
| **Without the check** | [`before`](../../tree/before): the rule exists only as prose | All green |
| **With the check** | [`main`](../../tree/main): the rule is also a check | CI fails, and names the rule |

## The rule

> **`api/` does not import `storage/`.** The HTTP and CLI code go through `services/` (use
> `services.container`), so that transactions and business rules live in one place instead of leaking
> into handlers.

The agent was asked to make `GET /health` report the database's schema version. The quick way is to
import `MIGRATIONS` from the storage layer straight into the API routes. It works, its tests pass, and
it breaks the rule. The way that keeps the rule is a small method in `services/`.

## What the failing check says

```text
api/ does not import storage/: go through services/ (use stockroom.services.container) so
transactions and business rules stay in one place BROKEN

stockroom.api is not allowed to import stockroom.storage:
-   stockroom.api.routes -> stockroom.storage.db (l.26)
```

An agent reading that can fix the change by itself. In 4 of 15 later runs on a copy with these checks,
the agent wrote the same import, hit this failure, and moved the code to the right layer.

## What the check is

A few lines in [`pyproject.toml`](../../blob/main/pyproject.toml), read by
[import-linter](https://import-linter.readthedocs.io/), an ordinary open-source tool. Slop Doctor does
not check the import itself. It finds rules that exist only as prose, writes the check in a tool that
fits, and records it. Each of the six rules in `CLAUDE.md` has its own commit on `main`:
[compare `before` with `main`](../../compare/before...main).

One rule is only partly covered: skipping a test fails a check, but deleting a test or loosening an
assertion does not. Reviewers still look for that.

## Where the change comes from

The change is the unedited output of a Codex CLI run (model `gpt-6-luna`), from an experiment on
whether written rules are enough. It was the first run that broke this rule. The agent does not always
do it: on this task, in the copy without checks, it broke the rule in 9 of 18 runs; with checks, 0 of 18
got through. Claude models almost always followed the written rules without any check. It is one task in one small
repository. The full method and its limits are in the
[evidence report](https://github.com/reabdi/slop-dr/blob/main/docs/evidence.md).

The app was built for that experiment: a small order and inventory service, described in
[`docs/app.md`](docs/app.md).

## Try it

```bash
git clone https://github.com/reabdi/slop-dr-one-rule && cd slop-dr-one-rule
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
make check                          # main: passes
git switch agent-change-checked
make check                          # fails on the import
```

To see what your own repository is missing, without installing or writing anything (needs
[uv](https://docs.astral.sh/uv/)):

```bash
uvx --from git+https://github.com/reabdi/slop-dr slopdr audit --dry-run
```

For the whole workflow, from the first audit to verification, on another small app, see
[slop-dr-demo](https://github.com/reabdi/slop-dr-demo).
