from decimal import Decimal

import pytest

from audit_engine.domain.money import (
    AmountParseError,
    amounts_close,
    format_inr,
    from_paise,
    parse_amount,
    tax_on,
    tax_on_paise,
    to_paise,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("₹1,23,456.50", "123456.50"),
        ("Rs. 5,000/-", "5000"),
        ("INR 99.99", "99.99"),
        ("(1,234.00)", "-1234.00"),
        ("-500", "-500"),
        (" 42 ", "42"),
        (1500, "1500"),
        (0.1, "0.1"),
        (Decimal("7.25"), "7.25"),
    ],
)
def test_parse_amount(raw: object, expected: str) -> None:
    assert parse_amount(raw) == Decimal(expected)  # type: ignore[arg-type]


@pytest.mark.parametrize("raw", ["", "abc", None, True, "₹"])
def test_parse_amount_rejects(raw: object) -> None:
    with pytest.raises(AmountParseError):
        parse_amount(raw)  # type: ignore[arg-type]


def test_paise_round_trip() -> None:
    assert to_paise("1,234.565") == 123457  # half-up
    assert from_paise(123457) == Decimal("1234.57")


def test_tax_rounding_half_up() -> None:
    assert tax_on(Decimal("100.25"), Decimal("18")) == Decimal("18.05")  # 18.045 -> 18.05
    assert tax_on_paise(10025, Decimal("18")) == 1805
    assert tax_on_paise(10025, 9.0) == 902  # 902.25 -> 902


def test_format_inr_indian_grouping() -> None:
    assert format_inr(Decimal("12345678.9")) == "₹1,23,45,678.90"
    assert format_inr(Decimal("999")) == "₹999.00"
    assert format_inr(Decimal("-100000"), symbol=False) == "-1,00,000.00"


def test_amounts_close() -> None:
    assert amounts_close(Decimal("100.00"), Decimal("100.99"))
    assert not amounts_close(Decimal("100.00"), Decimal("101.01"))
