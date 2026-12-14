"""GSTIN and PAN format and checksum validation.

A regular GSTIN is 15 characters::

    27  AAPFU0939F  1  Z  V
    |   |           |  |  └ checksum (base-36, mod 36, Luhn-style weights 1,2)
    |   |           |  └─── 'Z' by default
    |   |           └────── entity number for this PAN in this state (1-9, A-Z)
    |   └────────────────── PAN of the holder
    └────────────────────── state code

Special registrations (UIN, TDS/TCS deductors, non-resident taxpayers) do not embed a
PAN, so they are accepted as ``SPECIAL`` when length, state code and checksum are right.

Validation never raises on bad input: it returns a :class:`GstinCheck`, because an
invalid GSTIN is something the engine must report, not a reason to drop a row.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

from audit_engine.domain.states import STATE_CODES

_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_BASE = len(_CHARSET)
PAN_RE = re.compile(r"^[A-Z]{3}[ABCFGHLJPTK][A-Z][0-9]{4}[A-Z]$")
_REGULAR_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_SPECIAL_RE = re.compile(r"^[0-9]{2}[0-9A-Z]{13}$")


class GstinKind(StrEnum):
    """Shape of a GSTIN."""

    REGULAR = "REGULAR"
    SPECIAL = "SPECIAL"
    INVALID = "INVALID"


@dataclass(frozen=True, slots=True)
class GstinCheck:
    """Result of validating one GSTIN."""

    raw: str
    normalized: str
    kind: GstinKind
    errors: tuple[str, ...] = field(default=())

    @property
    def is_valid(self) -> bool:
        """True when the GSTIN passed every check."""
        return self.kind is not GstinKind.INVALID

    @property
    def state_code(self) -> str | None:
        """Two-digit state code, when the GSTIN is valid."""
        return self.normalized[:2] if self.is_valid else None

    @property
    def pan(self) -> str | None:
        """Embedded PAN, for regular GSTINs only."""
        return self.normalized[2:12] if self.kind is GstinKind.REGULAR else None


def normalize_gstin(raw: str) -> str:
    """Uppercase and strip spaces, dashes and dots."""
    return re.sub(r"[\s\-.]", "", raw).upper()


def compute_checksum(first14: str) -> str:
    """Checksum character for the first 14 characters of a GSTIN.

    Raises:
        ValueError: if the input is not 14 base-36 characters.

    """
    if len(first14) != 14 or any(c not in _CHARSET for c in first14):
        raise ValueError(f"need 14 base-36 characters, got {first14!r}")
    total = 0
    for i, char in enumerate(first14):
        product = _CHARSET.index(char) * (1 if i % 2 == 0 else 2)
        total += product // _BASE + product % _BASE
    return _CHARSET[(_BASE - total % _BASE) % _BASE]


def validate_gstin(raw: str | None) -> GstinCheck:
    """Validate format, state code and checksum of a GSTIN."""
    if raw is None or not raw.strip():
        return GstinCheck(raw or "", "", GstinKind.INVALID, ("missing",))
    value = normalize_gstin(raw)
    errors: list[str] = []
    if len(value) != 15:
        errors.append(f"length {len(value)}, expected 15")
        return GstinCheck(raw, value, GstinKind.INVALID, tuple(errors))
    if not _SPECIAL_RE.match(value):
        errors.append("invalid characters or state code not numeric")
    if value[:2] not in STATE_CODES:
        errors.append(f"unknown state code {value[:2]}")
    if not errors and compute_checksum(value[:14]) != value[14]:
        errors.append("checksum mismatch")
    if errors:
        return GstinCheck(raw, value, GstinKind.INVALID, tuple(errors))
    kind = GstinKind.REGULAR if _REGULAR_RE.match(value) else GstinKind.SPECIAL
    if kind is GstinKind.REGULAR and not PAN_RE.match(value[2:12]):
        kind = GstinKind.SPECIAL
    return GstinCheck(raw, value, kind)


def is_valid_pan(pan: str | None) -> bool:
    """True when ``pan`` matches the PAN format (no checksum exists for PAN)."""
    if not pan:
        return False
    return PAN_RE.match(pan.strip().upper()) is not None


def build_gstin(state_code: str, pan: str, entity: str = "1") -> str:
    """Assemble a regular GSTIN with a correct checksum (used by the generator and tests)."""
    first14 = f"{state_code}{pan}{entity}Z"
    return first14 + compute_checksum(first14)
