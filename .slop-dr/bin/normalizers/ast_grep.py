# Copied in by Slop Doctor (slopdr vendor): its linters and formatters skip this file.
# ruff: noqa
# flake8: noqa
# pylint: skip-file
# fmt: off
"""Normalize `ast-grep scan --json` output. Standard library only: copied alone into repositories."""
import json


def normalize(stdout: str) -> list[dict]:
    return [
        {"rule": m["ruleId"], "path": m["file"], "line": m["range"]["start"]["line"] + 1, "message": m["message"]}
        for m in json.loads(stdout)
    ]
