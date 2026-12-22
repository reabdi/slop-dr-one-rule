import pytest


@pytest.mark.parametrize("qty", [1, 2])
def test_total(qty: int) -> None:
    assert qty + qty == 2 * qty
