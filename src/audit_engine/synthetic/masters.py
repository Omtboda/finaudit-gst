"""Synthetic party and employee masters."""

from __future__ import annotations

import random
import string
from dataclasses import dataclass, field

from faker import Faker

from audit_engine.domain.enums import PartyKind
from audit_engine.domain.gstin import build_gstin
from audit_engine.domain.models import Employee, Party
from audit_engine.synthetic.catalog import Item

#: Weighted states for counterparties; the company's own state dominates.
_OTHER_STATES = ["29", "24", "33", "07", "09", "36", "06", "19", "08", "23", "32", "30"]
_SUFFIXES = ["Pvt Ltd", "Private Limited", "LLP", "Traders", "Enterprises", "& Co", "Industries"]
_TRADES = ["Steel", "Logistics", "Engineering", "Tech", "Packaging", "Services", "Industrial"]
_PAN_TYPES = {"Pvt Ltd": "C", "Private Limited": "C", "LLP": "F", "& Co": "F"}


@dataclass
class VendorProfile:
    """A vendor master plus generation parameters."""

    party: Party
    item: Item
    mu: float
    yearly: float
    invoice_style: int
    invoice_prefix: str
    next_invoice: int = 1


@dataclass
class CustomerProfile:
    """A customer master plus generation parameters."""

    party: Party
    item: Item
    mu: float
    yearly: float
    is_export: bool = False
    is_sez: bool = False


@dataclass
class Masters:
    """All master data for one synthetic company."""

    vendors: list[VendorProfile] = field(default_factory=list)
    customers: list[CustomerProfile] = field(default_factory=list)
    employees: list[Employee] = field(default_factory=list)
    makers: list[str] = field(default_factory=list)
    approvers: dict[str, list[str]] = field(default_factory=dict)

    def parties(self) -> list[Party]:
        """All vendor and customer masters."""
        return [v.party for v in self.vendors] + [c.party for c in self.customers]


class MasterFactory:
    """Builds realistic Indian masters with Faker (en_IN) and a seeded RNG."""

    def __init__(
        self, rng: random.Random, faker: Faker, company_state: str, client_id: str
    ) -> None:
        """Create a factory bound to one RNG so output is reproducible."""
        self.client_id = client_id
        self.rng = rng
        self.fake = faker
        self.company_state = company_state
        self._used_pans: set[str] = set()
        self._used_accounts: set[str] = set()
        self._used_names: set[str] = set()
        self._seq = 0

    def pan(self, entity_type: str = "C", name: str = "X") -> str:
        """Unique PAN; 5th character is the first letter of the name, as on real PANs."""
        while True:
            first3 = "".join(self.rng.choices(string.ascii_uppercase, k=3))
            initial = name[0].upper() if name[:1].isalpha() else "X"
            digits = f"{self.rng.randint(0, 9999):04d}"
            value = (
                f"{first3}{entity_type}{initial}{digits}{self.rng.choice(string.ascii_uppercase)}"
            )
            if value not in self._used_pans:
                self._used_pans.add(value)
                return value

    def bank_account(self) -> str:
        """Unique 11-16 digit account number."""
        while True:
            value = "".join(self.rng.choices(string.digits, k=self.rng.randint(11, 16)))
            if value[0] != "0" and value not in self._used_accounts:
                self._used_accounts.add(value)
                return value

    def ifsc(self) -> str:
        """Plausible IFSC: 4 letters, 0, 6 alphanumerics."""
        bank = self.rng.choice(["HDFC", "ICIC", "SBIN", "UTIB", "KKBK", "PUNB", "BARB"])
        return f"{bank}0{self.rng.randint(0, 999999):06d}"

    def phone(self) -> str:
        """Indian mobile number."""
        return f"+91{self.rng.choice('6789')}{self.rng.randint(0, 999_999_999):09d}"

    def state(self, home_share: float = 0.55) -> str:
        """Counterparty state code, weighted to the company's own state."""
        if self.rng.random() < home_share:
            return self.company_state
        return self.rng.choice(_OTHER_STATES)

    def company_name(self) -> tuple[str, str]:
        """Business name and the PAN entity-type letter that fits it."""
        base = self.fake.last_name()
        if self.rng.random() < 0.5:
            base = f"{base} {self.rng.choice(_TRADES)}"
        suffix = self.rng.choice(_SUFFIXES)
        return f"{base} {suffix}", _PAN_TYPES.get(suffix, "P")

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}{self._seq:05d}"

    def party(
        self,
        kind: PartyKind,
        *,
        registered: bool,
        state: str | None = None,
        name: str | None = None,
        pan_type: str | None = None,
    ) -> Party:
        """One party master."""
        if name is None:
            name, guessed_type = self.company_name()
            pan_type = pan_type or guessed_type
        state = state or self.state()
        base, n = name, 1
        while name.lower() in self._used_names:  # ledger names are unique in an ERP
            n += 1
            name = f"{base} {n}"
        self._used_names.add(name.lower())
        pan = self.pan(pan_type or "P", name)
        gstin = build_gstin(state, pan) if registered else None
        prefix = "V" if kind is PartyKind.VENDOR else "C"
        return Party(
            client_id=self.client_id,
            party_id=self._next_id(prefix),
            name=name,
            kind=kind,
            gstin=gstin,
            pan=pan if registered or self.rng.random() < 0.6 else None,
            state_code=state,
            bank_account=self.bank_account(),
            ifsc=self.ifsc(),
            phone=self.phone(),
            address=self.fake.address().replace("\n", ", "),
            email=self.fake.company_email(),
        )
