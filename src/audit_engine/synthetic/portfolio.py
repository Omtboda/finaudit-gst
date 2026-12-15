"""Demo client portfolio for a CA firm: several companies with separate books."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Final

from audit_engine.config.models import AppConfig
from audit_engine.domain.gstin import build_gstin
from audit_engine.domain.models import Client
from audit_engine.synthetic.generator import SyntheticLedger, generate_ledger

DEMO_CLIENTS: Final[tuple[Client, ...]] = (
    Client(
        client_id="CLT001",
        name="Demo Manufacturing Pvt Ltd",
        gstins=(build_gstin("27", "AAACF1234M"),),
        state_code="27",
        aggregate_turnover_inr=Decimal("750000000"),
        tan="MUMD12345E",
    ),
    Client(
        client_id="CLT002",
        name="Southline Traders LLP",
        gstins=(build_gstin("29", "AAQFS5678K"),),
        state_code="29",
        aggregate_turnover_inr=Decimal("30000000"),  # below the e-invoicing threshold
        tan="BLRS23456F",
    ),
    Client(
        client_id="CLT003",
        name="Westgate Engineering Services Ltd",
        gstins=(build_gstin("24", "AABCW9012P"), build_gstin("24", "AABCW9012P", "2")),
        state_code="24",
        aggregate_turnover_inr=Decimal("120000000"),
        tan="AHMW34567G",
    ),
)


def generate_portfolio(
    config: AppConfig, n_clients: int = 3, *, seed: int = 42, scale: float = 1.0, **kwargs: Any
) -> list[SyntheticLedger]:
    """One independent ledger per demo client, each with its own seed."""
    if not 1 <= n_clients <= len(DEMO_CLIENTS):
        raise ValueError(f"n_clients must be between 1 and {len(DEMO_CLIENTS)}")
    return [
        generate_ledger(config, client, seed=seed + i * 1000, scale=scale, **kwargs)
        for i, client in enumerate(DEMO_CLIENTS[:n_clients])
    ]
