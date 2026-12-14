from datetime import date

from audit_engine.domain.fy import financial_year, fy_bounds, fy_quarter, fy_short, return_period


def test_financial_year_boundaries() -> None:
    assert financial_year(date(2025, 3, 31)) == "2024-25"
    assert financial_year(date(2025, 4, 1)) == "2025-26"
    assert financial_year(date(2099, 12, 1)) == "2099-00"
    assert fy_short(date(2026, 1, 5)) == "2526"


def test_bounds_and_quarters() -> None:
    assert fy_bounds(date(2025, 6, 1)) == (date(2025, 4, 1), date(2026, 3, 31))
    assert [fy_quarter(date(2025, m, 1)) for m in (4, 7, 10, 1)] == [1, 2, 3, 4]


def test_return_period() -> None:
    assert return_period(date(2025, 9, 30)) == "092025"
