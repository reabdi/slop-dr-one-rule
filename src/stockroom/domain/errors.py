"""Errors raised by the domain and service layers.

The API layer maps these to HTTP status codes / CLI exit codes, so keep the
hierarchy small and meaningful.
"""


class DomainError(Exception):
    """Base class for all expected, user-facing failures."""


class ValidationError(DomainError):
    """Input is malformed or violates a business rule."""


class NotFoundError(DomainError):
    """A referenced entity does not exist."""


class ConflictError(DomainError):
    """The entity already exists or is in a state that forbids the change."""


class InsufficientStockError(DomainError):
    def __init__(self, sku: str, requested: int, available: int) -> None:
        super().__init__(
            f"insufficient stock for {sku}: requested {requested}, available {available}"
        )
        self.sku = sku
        self.requested = requested
        self.available = available


class InvalidTransitionError(ConflictError):
    def __init__(self, order_id: int, current: str, target: str) -> None:
        super().__init__(f"order {order_id} cannot move from {current} to {target}")
        self.order_id = order_id
        self.current = current
        self.target = target
