"""Indian financial-year and GST return-period helpers (FY runs 1 April to 31 March)."""

from __future__ import annotations

from datetime import date


def fy_start_year(d: date) -> int:
    """Calendar year in which the financial year containing ``d`` starts."""
    return d.year if d.month >= 4 else d.year - 1


def financial_year(d: date) -> str:
    """Label like ``"2025-26"``."""
    start = fy_start_year(d)
    return f"{start}-{(start + 1) % 100:02d}"


def fy_short(d: date) -> str:
    """Compact label like ``"2526"``, common in invoice series prefixes."""
    start = fy_start_year(d)
    return f"{start % 100:02d}{(start + 1) % 100:02d}"


def fy_bounds(d: date) -> tuple[date, date]:
    """First and last day of the financial year containing ``d``."""
    start = fy_start_year(d)
    return date(start, 4, 1), date(start + 1, 3, 31)


def fy_quarter(d: date) -> int:
    """Quarter of the financial year, 1 (Apr-Jun) to 4 (Jan-Mar)."""
    return ((d.month - 4) % 12) // 3 + 1


def return_period(d: date) -> str:
    """GST portal return period ``MMYYYY`` (the ``fp`` field in GSTR-1 JSON)."""
    return f"{d.month:02d}{d.year}"
