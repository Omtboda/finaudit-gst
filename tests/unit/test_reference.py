from datetime import date

from audit_engine.reference import load_holidays


def test_national_and_state_holidays() -> None:
    days = load_holidays(["national"], [2025, 2026], state_code="27")
    assert days[date(2025, 1, 26)] == "Republic Day"
    assert days[date(2026, 8, 15)] == "Independence Day"
    assert date(2025, 5, 1) in days


def test_unknown_sets_and_states_ignored() -> None:
    assert load_holidays(["nope"], [2025], state_code="38") == {}
