"""Money as integer minor units (cents). Never use floats for amounts."""

from __future__ import annotations

from dataclasses import dataclass

from stockroom.domain.errors import ValidationError


@dataclass(frozen=True, order=True)
class Money:
    cents: int
    currency: str = "EUR"

    def __post_init__(self) -> None:
        if not isinstance(self.cents, int) or isinstance(self.cents, bool):
            raise ValidationError(f"money amount must be integer cents, got {self.cents!r}")
        if len(self.currency) != 3 or not self.currency.isalpha():
            raise ValidationError(f"invalid currency code {self.currency!r}")

    @classmethod
    def zero(cls, currency: str = "EUR") -> Money:
        return cls(0, currency)

    @classmethod
    def parse(cls, text: str, currency: str = "EUR") -> Money:
        """Parse a decimal string such as ``"12.50"`` into Money."""
        raw = text.strip()
        negative = raw.startswith("-")
        if negative:
            raw = raw[1:]
        whole, _, frac = raw.partition(".")
        if not whole.isdigit() or (frac and not frac.isdigit()) or len(frac) > 2:
            raise ValidationError(f"cannot parse money amount {text!r}")
        cents = int(whole) * 100 + int(frac.ljust(2, "0") or "0")
        return cls(-cents if negative else cents, currency)

    def _check(self, other: Money) -> None:
        if other.currency != self.currency:
            raise ValidationError(f"currency mismatch: {self.currency} vs {other.currency}")

    def __add__(self, other: Money) -> Money:
        self._check(other)
        return Money(self.cents + other.cents, self.currency)

    def __sub__(self, other: Money) -> Money:
        self._check(other)
        return Money(self.cents - other.cents, self.currency)

    def times(self, quantity: int) -> Money:
        return Money(self.cents * quantity, self.currency)

    def percent(self, pct: int) -> Money:
        """Return ``pct`` percent of this amount."""
        return Money(round(self.cents * pct / 100), self.currency)

    def is_negative(self) -> bool:
        return self.cents < 0

    def format(self) -> str:
        sign = "-" if self.cents < 0 else ""
        whole, frac = divmod(abs(self.cents), 100)
        return f"{sign}{whole}.{frac:02d} {self.currency}"

    def to_decimal_str(self) -> str:
        sign = "-" if self.cents < 0 else ""
        whole, frac = divmod(abs(self.cents), 100)
        return f"{sign}{whole}.{frac:02d}"


def total(amounts: list[Money], currency: str = "EUR") -> Money:
    result = Money.zero(currency)
    for amount in amounts:
        result = result + amount
    return result
