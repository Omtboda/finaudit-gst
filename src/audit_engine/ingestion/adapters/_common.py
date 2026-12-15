"""Helpers shared by adapters."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from datetime import date

from audit_engine.domain.enums import Direction, VoucherType
from audit_engine.domain.models import Client, Party
from audit_engine.domain.states import FOREIGN_POS

_TYPE_PREFIXES: tuple[tuple[str, VoucherType], ...] = (
    ("credit note", VoucherType.CREDIT_NOTE),
    ("debit note", VoucherType.DEBIT_NOTE),
    ("sales", VoucherType.SALES_INVOICE),
    ("purchase", VoucherType.PURCHASE_INVOICE),
    ("payment", VoucherType.PAYMENT),
    ("receipt", VoucherType.RECEIPT),
    ("contra", VoucherType.CONTRA),
    ("journal", VoucherType.JOURNAL),
)


def map_voucher_type(
    raw: str, overrides: Mapping[str, VoucherType] | None = None
) -> VoucherType | None:
    """Map an ERP voucher-type name, including custom ones like ``Sales - Mysuru``."""
    text = raw.strip()
    if overrides and text in overrides:
        return overrides[text]
    lowered = text.lower()
    for prefix, vtype in _TYPE_PREFIXES:
        if lowered.startswith(prefix):
            return vtype
    return None


def name_key(name: str) -> str:
    """Case- and spacing-insensitive key for ledger/party names."""
    return re.sub(r"\s+", " ", name).strip().lower()


class PartyBook:
    """Party masters indexed by name, for enriching vouchers that carry only a name."""

    def __init__(self, parties: Iterable[Party]) -> None:
        """Index parties by normalised name."""
        self.by_name = {name_key(p.name): p for p in parties}

    def get(self, name: str | None) -> Party | None:
        """Party with this ledger name, if known."""
        return self.by_name.get(name_key(name)) if name else None


def default_pos(
    direction: Direction, client: Client, party: Party | None, explicit: str | None
) -> str | None:
    """Place of supply: explicit value, else client state (inward) or party state (outward)."""
    if explicit:
        return explicit
    if direction is Direction.INWARD:
        return client.state_code
    if direction is Direction.OUTWARD and party is not None:
        return party.state_code
    return None


def is_foreign(pos: str | None) -> bool:
    """True for the export place-of-supply code."""
    return pos == FOREIGN_POS


def stable_id(prefix: str, *parts: object) -> str:
    """Deterministic voucher id from source identifiers."""
    digest = hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:12]
    return f"{prefix}-{digest}"


def doc_date_or(posting: date, value: date | None) -> date:
    """Invoice date, falling back to posting date."""
    return value or posting
