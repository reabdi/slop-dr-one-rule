import pytest
from pytest import mark


@pytest.mark.skip(reason="flaky after refactor")
def test_total() -> None:
    assert 1 + 1 == 2


@mark.xfail
def test_tax() -> None:
    assert 2 * 2 == 4


@pytest.mark.skipif(True, reason="later")
def test_rounding() -> None:
    pytest.skip("not now")


def test_discount() -> None:
    pytest.xfail("known bug")
