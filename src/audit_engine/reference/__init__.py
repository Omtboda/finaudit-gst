"""Reference data that changes yearly: holiday calendars and similar lists.

Kept as data files, not code, so a CA can update them without a release.
"""

from __future__ import annotations

from datetime import date
from importlib import resources
from typing import Any

import yaml


def _holiday_file(name: str) -> dict[str, Any] | None:
    path = resources.files("audit_engine.reference") / "holidays" / f"{name}.yaml"
    if not path.is_file():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return data if isinstance(data, dict) else None


def load_holidays(
    sets: tuple[str, ...] | list[str],
    years: range | list[int],
    state_code: str | None = None,
) -> dict[date, str]:
    """Holidays for the given sets and calendar years.

    Args:
        sets: holiday file names, e.g. ``("national",)``.
        years: calendar years to expand fixed-date holidays into.
        state_code: also load ``state_<code>.yaml`` when it exists.

    Returns:
        Mapping of date to holiday name. Unknown set names are ignored.

    """
    names = list(sets)
    if state_code:
        names.append(f"state_{state_code}")
    result: dict[date, str] = {}
    for name in names:
        data = _holiday_file(name)
        if data is None:
            continue
        for item in data.get("fixed") or []:
            for year in years:
                result[date(year, int(item["month"]), int(item["day"]))] = str(item["name"])
        for item in data.get("dated") or []:
            d = item["date"] if isinstance(item["date"], date) else date.fromisoformat(item["date"])
            if d.year in years:
                result[d] = str(item["name"])
    return result
