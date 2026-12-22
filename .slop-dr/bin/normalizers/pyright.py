# Copied in by Slop Doctor (slopdr vendor): its linters and formatters skip this file.
# ruff: noqa
# flake8: noqa
# pylint: skip-file
# fmt: off
"""Normalize `pyright --outputjson` output. Standard library only: copied alone into repositories."""
import json


def normalize(stdout: str) -> list[dict]:
    return [
        {"rule": d.get("rule", "pyright"), "path": d["file"], "line": d["range"]["start"]["line"] + 1,
         "message": d["message"]}
        for d in json.loads(stdout).get("generalDiagnostics", [])
        if d.get("severity") == "error"
    ]
