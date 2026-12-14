"""Shared ingestion types."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import pandas as pd

from audit_engine.domain.models import Employee, Party, Voucher
from audit_engine.domain.money import AmountParseError, parse_amount

_DATE_FORMATS = (
    "%d-%b-%Y",
    "%d-%b-%y",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%Y-%m-%d",
    "%Y%m%d",
    "%d.%m.%Y",
    "%d/%m/%y",
)


@dataclass(frozen=True)
class QuarantineRow:
    """A source record that could not become a voucher, and why."""

    source: str
    ref: str
    reason: str
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class IngestResult:
    """What an adapter produced from one file."""

    source: str
    client_id: str
    vouchers: list[Voucher] = field(default_factory=list)
    parties: list[Party] = field(default_factory=list)
    employees: list[Employee] = field(default_factory=list)
    quarantine: list[QuarantineRow] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def quarantine_frame(self) -> pd.DataFrame:
        """Quarantined rows as a table."""
        return pd.DataFrame(
            [
                {"source": q.source, "ref": q.ref, "reason": q.reason, "raw": str(q.raw)}
                for q in self.quarantine
            ],
            columns=["source", "ref", "reason", "raw"],
        )

    def extend(self, other: IngestResult) -> None:
        """Merge another result for the same client."""
        if other.client_id != self.client_id:
            raise ValueError("cannot merge ingest results of different clients")
        self.vouchers += other.vouchers
        self.parties += other.parties
        self.employees += other.employees
        self.quarantine += other.quarantine
        self.warnings += other.warnings


class SourceFormatError(ValueError):
    """The file is not in the format the adapter expects."""


def parse_date(value: object, formats: tuple[str, ...] = _DATE_FORMATS) -> date | None:
    """Parse common Indian ledger date formats; ``None`` for blanks.

    Raises:
        ValueError: when a non-blank value matches no format.

    """
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, pd.Timestamp):
        return value.date()
    text = str(value).strip()
    if not text:
        return None
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unrecognised date {text!r}")


def parse_optional_amount(value: object) -> Any:
    """Amount or ``None`` for blanks; strips a trailing ``Dr``/``Cr``."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    text = str(value).strip()
    if not text:
        return None
    for suffix in (" Dr", " Cr", "Dr", "Cr"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            break
    try:
        return parse_amount(text)
    except AmountParseError:
        return None


def clean_text(value: object) -> str | None:
    """Strip whitespace; blank and NaN become ``None``."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    text = " ".join(str(value).split())
    return text or None


def text_records(frame: pd.DataFrame) -> list[dict[str, str]]:
    """Rows of a text-only frame (read with ``dtype=str``) as plain dicts."""
    return [
        {str(k): "" if v is None else str(v) for k, v in rec.items()}
        for rec in frame.to_dict("records")
    ]
