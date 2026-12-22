import pytest

from stockroom.domain.errors import ValidationError
from stockroom.domain.money import Money, total


def test_parse_whole_and_fraction() -> None:
    assert Money.parse("12.50").cents == 1250
    assert Money.parse("7").cents == 700
    assert Money.parse("0.05").cents == 5
    assert Money.parse("3.5").cents == 350


def test_parse_negative() -> None:
    assert Money.parse("-1.25").cents == -125


@pytest.mark.parametrize("text", ["", "abc", "1.234", "1,50", "1.2.3", "--1"])
def test_parse_rejects_garbage(text: str) -> None:
    with pytest.raises(ValidationError):
        Money.parse(text)


def test_add_and_subtract() -> None:
    a = Money(1000)
    b = Money(250)
    assert (a + b).cents == 1250
    assert (a - b).cents == 750


def test_currency_mismatch_raises() -> None:
    with pytest.raises(ValidationError):
        Money(100, "EUR") + Money(100, "USD")


def test_times() -> None:
    assert Money(40).times(25).cents == 1000


def test_percent() -> None:
    assert Money(10000).percent(20).cents == 2000
    assert Money(999).percent(10).cents == 100


def test_format() -> None:
    assert Money(123456).format() == "1234.56 EUR"
    assert Money(-5).format() == "-0.05 EUR"
    assert Money(700).to_decimal_str() == "7.00"


def test_rejects_float_amounts() -> None:
    with pytest.raises(ValidationError):
        Money(1.5)


def test_rejects_bad_currency() -> None:
    with pytest.raises(ValidationError):
        Money(1, "EURO")


def test_total() -> None:
    assert total([Money(1), Money(2), Money(3)]).cents == 6
    assert total([]).cents == 0
