# Copied in by Slop Doctor (slopdr vendor): its linters and formatters skip this file.
# ruff: noqa
# flake8: noqa
# pylint: skip-file
# fmt: off
"""Normalize `ruff check --output-format json` output. Standard library only: copied alone into repositories."""
import json


def normalize(stdout: str) -> list[dict]:
    return [
        {"rule": d["code"] or "ruff-syntax", "path": d["filename"], "line": d["location"]["row"], "message": d["message"]}
        for d in json.loads(stdout)
    ]
