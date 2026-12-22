"""Input validation helpers shared by the domain model and the services."""

from __future__ import annotations

import re

from stockroom.domain.errors import ValidationError

# Format: three upper-case letters, a dash, four digits. e.g. "BOL-0042".
SKU_PATTERN = re.compile(r"[A-Z]{3}-\d{4}")
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
MAX_NAME_LENGTH = 120
MAX_LINE_QUANTITY = 10_000


def validate_sku(sku: str) -> str:
    """Return the canonical SKU or raise ``ValidationError``."""
    candidate = sku.strip().upper()
    if not SKU_PATTERN.match(candidate):
        raise ValidationError(f"invalid SKU {sku!r}: expected format ABC-1234")
    return candidate


def validate_name(name: str, field: str = "name") -> str:
    cleaned = " ".join(name.split())
    if not cleaned:
        raise ValidationError(f"{field} must not be empty")
    if len(cleaned) > MAX_NAME_LENGTH:
        raise ValidationError(f"{field} must be at most {MAX_NAME_LENGTH} characters")
    return cleaned


def validate_email(email: str) -> str:
    cleaned = email.strip().lower()
    if not EMAIL_PATTERN.match(cleaned):
        raise ValidationError(f"invalid email address {email!r}")
    return cleaned


def validate_quantity(quantity: int, *, allow_zero: bool = False) -> int:
    if isinstance(quantity, bool) or not isinstance(quantity, int):
        raise ValidationError(f"quantity must be an integer, got {quantity!r}")
    if quantity < 0 or (quantity == 0 and not allow_zero):
        raise ValidationError(f"quantity must be positive, got {quantity}")
    if quantity > MAX_LINE_QUANTITY:
        raise ValidationError(f"quantity {quantity} exceeds the limit of {MAX_LINE_QUANTITY}")
    return quantity


def validate_percent(value: int, field: str = "percent") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer")
    if not 0 <= value <= 100:
        raise ValidationError(f"{field} must be between 0 and 100, got {value}")
    return value
