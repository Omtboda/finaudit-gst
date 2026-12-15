"""Match payments to purchase invoices.

Payments carrying a bill reference are applied to that bill first; the rest are applied
first-in-first-out to the party's oldest open bills (on-account payments, Day Book data).
Adds per-invoice ``settled_paise``, ``settled_date`` (when fully paid, else NaT) and
``payable_paise`` (amount less TDS).
"""

from __future__ import annotations

from collections import defaultdict

import pandas as pd

_PAYMENT_TYPES = ("PAYMENT", "ADVANCE_PAID")
_TOLERANCE_PAISE = 100


def _ref(value: object) -> str:
    return str(value).strip().upper() if isinstance(value, str) else ""


def match_settlements(vouchers: pd.DataFrame) -> pd.DataFrame:
    """Return ``vouchers`` with settlement columns for purchase invoices."""
    out = vouchers.copy()
    live = ~out["is_netted"]
    bills = out[(out["voucher_type"] == "PURCHASE_INVOICE") & live].copy()
    tds = bills["tds_amount_paise"].fillna(0).astype("int64")
    bills["payable"] = bills["amount_paise"].astype("int64") - tds
    bills["doc_date"] = pd.to_datetime(bills["invoice_date"].fillna(bills["posting_date"]))
    bills = bills.sort_values(["doc_date", "voucher_id"])
    open_amt: dict[object, int] = dict(zip(bills.index, bills["payable"], strict=True))
    paid: dict[object, int] = defaultdict(int)
    settled_on: dict[object, pd.Timestamp] = {}
    by_ref: dict[tuple[str, str], list[object]] = defaultdict(list)
    by_party: dict[str, list[object]] = defaultdict(list)
    for idx, party, ref in zip(
        bills.index, bills["party_cluster_id"], bills["invoice_no"], strict=True
    ):
        by_ref[(str(party), _ref(ref))].append(idx)
        by_party[str(party)].append(idx)

    payments = out[out["voucher_type"].isin(_PAYMENT_TYPES) & live].sort_values("posting_date")
    for _, pay in payments.iterrows():
        remaining = int(pay["amount_paise"])
        party = str(pay["party_cluster_id"])
        when = pd.Timestamp(pay["posting_date"])
        targets = [i for i in by_ref.get((party, _ref(pay["invoice_no"])), []) if open_amt[i] > 0]
        targets += [i for i in by_party.get(party, []) if open_amt[i] > 0 and i not in targets]
        for idx in targets:
            if remaining <= 0:
                break
            take = min(remaining, open_amt[idx])
            open_amt[idx] -= take
            paid[idx] += take
            remaining -= take
            if open_amt[idx] <= _TOLERANCE_PAISE and idx not in settled_on:
                settled_on[idx] = when

    out["payable_paise"] = pd.Series(bills["payable"], dtype="Int64").reindex(out.index)
    out["settled_paise"] = pd.Series(
        {i: paid.get(i, 0) for i in bills.index}, dtype="Int64"
    ).reindex(out.index)
    out["settled_date"] = pd.to_datetime(pd.Series(settled_on, dtype="datetime64[ns]")).reindex(
        out.index
    )
    return out
