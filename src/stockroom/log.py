"""Project logger. Use ``get_logger(__name__)`` everywhere in ``src/``."""

from __future__ import annotations

import logging
import sys

_ROOT = "stockroom"
_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


class _StockroomHandler(logging.StreamHandler):
    """Marker subclass so ``configure`` can stay idempotent."""


def get_logger(name: str) -> logging.Logger:
    if name == _ROOT or name.startswith(_ROOT + "."):
        return logging.getLogger(name)
    return logging.getLogger(f"{_ROOT}.{name}")


def configure(level: str = "INFO") -> None:
    """Attach a stderr handler to the project root logger (idempotent)."""
    root = logging.getLogger(_ROOT)
    root.setLevel(level.upper())
    if not any(isinstance(h, _StockroomHandler) for h in root.handlers):
        handler = _StockroomHandler(sys.stderr)
        handler.setFormatter(logging.Formatter(_FORMAT))
        root.addHandler(handler)
