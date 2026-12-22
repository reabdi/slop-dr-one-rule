# Copied in by Slop Doctor (slopdr vendor): its linters and formatters skip this file.
# ruff: noqa
# flake8: noqa
# pylint: skip-file
# fmt: off
"""Normalize `mypy` text output. Standard library only: copied alone into repositories."""
import re

_ERROR = re.compile(r"(.+?):(\d+)(?::\d+)?: error: (.*?)(?:\s+\[([\w-]+)\])?")


def normalize(stdout: str) -> list[dict]:
    found = []
    for line in stdout.splitlines():
        m = _ERROR.fullmatch(line.rstrip())
        if m:
            found.append({"rule": m[4] or "mypy", "path": m[1], "line": int(m[2]), "message": m[3]})
    return found
