"""Money helpers.

Amounts are ``Decimal`` rupees in Pydantic models and ``int`` paise in dataframes.
Never use ``float`` for money: GST totals must match the portal to the paisa.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

PAISE_PER_RUPEE = 100
_ONE_PAISA = Decimal("0.01")
_STRIP_RE = re.compile(r"(₹|INR|Rs\.?|/-|\s|,)", re.IGNORECASE)


class AmountParseError(ValueError):
    """Raised when a value cannot be read as an amount."""


def parse_amount(value: str | int | float | Decimal | None) -> Decimal:
    """Parse an amount the way Indian ledgers write it.

    Handles ``₹``/``Rs.``/``INR`` prefixes, Indian digit grouping (``1,23,456.50``),
    trailing ``/-`` and accounting negatives in parentheses (``(1,234.00)``).
    Floats are converted through ``str`` to avoid binary artefacts.

    Raises:
        AmountParseError: if the value is empty or not numeric.

    """
    if value is None:
        raise AmountParseError("amount is missing")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise AmountParseError("boolean is not an amount")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    text = value.strip()
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    text = _STRIP_RE.sub("", text)
    if text.startswith("-"):
        negative = not negative
        text = text[1:]
    if not text:
        raise AmountParseError(f"empty amount: {value!r}")
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise AmountParseError(f"not a number: {value!r}") from exc
    return -amount if negative else amount


def round_paise(amount: Decimal) -> Decimal:
    """Round half-up to the nearest paisa, as GST invoices do."""
    return amount.quantize(_ONE_PAISA, rounding=ROUND_HALF_UP)


def to_paise(amount: Decimal | int | str) -> int:
    """Convert rupees to integer paise (half-up)."""
    return int(round_paise(parse_amount(amount)) * PAISE_PER_RUPEE)


def from_paise(paise: int) -> Decimal:
    """Convert integer paise to rupees."""
    return (Decimal(paise) / PAISE_PER_RUPEE).quantize(_ONE_PAISA)


def tax_on(taxable: Decimal, rate_percent: Decimal) -> Decimal:
    """Tax on a taxable value at a percentage rate, rounded to paise."""
    return round_paise(taxable * rate_percent / Decimal(100))


def tax_on_paise(taxable_paise: int, rate_percent: Decimal | float) -> int:
    """Integer-paise version of :func:`tax_on`."""
    rate = rate_percent if isinstance(rate_percent, Decimal) else Decimal(str(rate_percent))
    value = (Decimal(taxable_paise) * rate / Decimal(100)).quantize(
        Decimal(1), rounding=ROUND_HALF_UP
    )
    return int(value)


def amounts_close(a: Decimal, b: Decimal, tolerance: Decimal = Decimal("1.00")) -> bool:
    """True when two amounts differ by no more than ``tolerance`` rupees."""
    return abs(a - b) <= tolerance


def format_inr(amount: Decimal, symbol: bool = True) -> str:
    """Format with Indian grouping, e.g. ``₹1,23,45,678.90``."""
    value = round_paise(amount)
    sign = "-" if value < 0 else ""
    whole, _, frac = f"{abs(value):.2f}".partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join([*groups, tail])
    prefix = "₹" if symbol else ""
    return f"{sign}{prefix}{whole}.{frac}"
