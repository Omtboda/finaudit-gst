"""Exact duplicates, fuzzy duplicates and Same-Same-Different tests.

All checks are backward-looking: the earlier entry is the reference and only the later
one is flagged, so results do not depend on rows that came after.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator

import pandas as pd
from typing_extensions import override

from audit_engine.detectors._util import (
    doc_dates,
    norm_ref,
    payment_of,
    posting_order,
    refs_similar,
)
from audit_engine.detectors.base import BaseDetector, DetectionContext, rupees
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import DetectorScope, FlagFamily, FlagTarget, Severity
from audit_engine.domain.flags import Flag

_BILLS = ("PURCHASE_INVOICE",)
_PAYMENTS = ("PAYMENT", "ADVANCE_PAID")


def dup_count(n: int) -> str:
    """'Two', 'Three' ... for messages."""
    return {2: "Two", 3: "Three", 4: "Four"}.get(n, str(n))


@register
class ExactDuplicates(BaseDetector):
    """Same party, reference, date and amount (bills), or party, reference and amount (payments)."""

    name = "exact_duplicates"
    family = FlagFamily.DUPLICATE
    rule_codes = ("DUP_EXACT",)
    voucher_types = _BILLS + _PAYMENTS
    required_columns = ("party_cluster_id",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        rows = posting_order(rows).assign(ref=lambda f: f["invoice_no"].map(norm_ref))
        rows = rows[rows["ref"] != ""]
        bills = rows[rows["voucher_type"].isin(_BILLS)].assign(doc=doc_dates)
        pays = rows[rows["voucher_type"].isin(_PAYMENTS)]
        for frame, keys, what in (
            (bills, ["party_cluster_id", "ref", "doc", "amount_paise"], "bill"),
            (pays, ["party_cluster_id", "ref", "amount_paise"], "payment"),
        ):
            for _, group in frame.groupby(keys, sort=False):
                if len(group) < 2:
                    continue
                first = group.iloc[0]
                if what == "payment":
                    # Which of two identical payments is the extra one is not knowable from
                    # the books (the duplicate is often paid first), so flag them all.
                    ids = list(group["voucher_id"])
                    for _, pay in group.iterrows():
                        yield self.flag(
                            "DUP_EXACT",
                            pay["voucher_id"],
                            f"{dup_count(len(ids))} payments to {pay['party_name']} against "
                            f"{pay['invoice_no']} for {rupees(pay['amount_paise'])} each.",
                            severity=Severity.HIGH,
                            related=[x for x in ids if x != pay["voucher_id"]],
                            reference=pay["invoice_no"],
                        )
                    continue
                if pd.Timestamp(group.iloc[1]["posting_date"]) == pd.Timestamp(
                    first["posting_date"]
                ):
                    # Booked twice on the same day: entry order cannot tell which is the copy.
                    yield self.flag(
                        "DUP_EXACT",
                        first["voucher_id"],
                        f"Duplicate bill: {first['party_name']} {first['invoice_no']} for "
                        f"{rupees(first['amount_paise'])} was booked {len(group)} times on "
                        f"{pd.Timestamp(first['posting_date']):%d-%m-%Y}.",
                        severity=Severity.HIGH,
                        related=list(group["voucher_id"].iloc[1:]),
                        reference=first["invoice_no"],
                    )
                for _, dup in group.iloc[1:].iterrows():
                    yield self.flag(
                        "DUP_EXACT",
                        dup["voucher_id"],
                        f"Duplicate {what}: {dup['party_name']} {dup['invoice_no']} for "
                        f"{rupees(dup['amount_paise'])} was already booked as "
                        f"{first['voucher_no']} "
                        f"on {pd.Timestamp(first['posting_date']):%d-%m-%Y}.",
                        severity=Severity.HIGH,
                        related=[first["voucher_id"]],
                        reference=dup["invoice_no"],
                        first_voucher=first["voucher_no"],
                    )


@register
class FuzzyDuplicates(BaseDetector):
    """Same party and amount within a few days, reference altered (``INV-104`` vs ``INV-104A``)."""

    name = "fuzzy_duplicates"
    family = FlagFamily.DUPLICATE
    rule_codes = ("DUP_FUZZY",)
    voucher_types = _BILLS + _PAYMENTS
    required_columns = ("party_cluster_id",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        cfg = ctx.config.audit.duplicates
        tol = int(cfg.amount_tolerance_inr * 100)
        rows = posting_order(rows).assign(
            ref=lambda f: f["invoice_no"].map(norm_ref), doc=doc_dates
        )
        rows = rows[rows["ref"] != ""]
        flagged: dict[
            tuple[str, str], str
        ] = {}  # (party, bill ref) -> voucher id of the duplicate bill
        bills = rows[rows["voucher_type"].isin(_BILLS)]
        for (party, _), group in bills.groupby(["party_cluster_id", "voucher_type"], sort=False):
            if len(group) < 2:
                continue
            seen: list[pd.Series] = []
            for _, cur in group.iterrows():
                for prev in seen:
                    if abs(int(cur["amount_paise"]) - int(prev["amount_paise"])) > tol:
                        continue
                    if abs((cur["doc"] - prev["doc"]).days) > cfg.fuzzy_window_days:
                        continue
                    if refs_similar(cur["ref"], prev["ref"]):
                        yield self.flag(
                            "DUP_FUZZY",
                            cur["voucher_id"],
                            f"Possible duplicate: {cur['party_name']} reference "
                            f"{cur['invoice_no']!r} looks "
                            f"like {prev['invoice_no']!r} for the same "
                            f"{rupees(cur['amount_paise'])}, "
                            f"{abs((cur['doc'] - prev['doc']).days)} days apart.",
                            severity=Severity.HIGH,
                            related=[prev["voucher_id"]],
                            reference=cur["invoice_no"],
                            similar_to=prev["invoice_no"],
                        )
                        flagged[(str(party), cur["ref"])] = cur["voucher_id"]
                        break
                seen.append(cur)
        # Payments made against a flagged duplicate bill carry its altered reference.
        pays = rows[rows["voucher_type"].isin(_PAYMENTS)]
        keys = list(zip(pays["party_cluster_id"].astype(str), pays["ref"], strict=True))
        for (_, pay), key in zip(pays.iterrows(), keys, strict=True):
            bill = flagged.get(key)
            if bill is not None:
                yield self.flag(
                    "DUP_FUZZY",
                    pay["voucher_id"],
                    f"Payment of {rupees(pay['amount_paise'])} to {pay['party_name']} settles "
                    f"{pay['invoice_no']!r}, a likely duplicate bill.",
                    severity=Severity.HIGH,
                    related=[bill],
                    reference=pay["invoice_no"],
                )


@register
class SameSameDifferent(BaseDetector):
    """Same vendor, same amount, different invoice number, within a month."""

    name = "same_same_different"
    family = FlagFamily.DUPLICATE
    rule_codes = ("SSD_SAME_VENDOR_DIFF_INVOICE",)
    scope = DetectorScope.NON_RECURRING  # recurring series repeat amounts by design
    voucher_types = _BILLS
    required_columns = ("party_cluster_id",)
    window_days = 30
    max_repeats = 2  # an amount billed 3+ times is a price list, not a re-billing

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        rows = posting_order(rows).assign(
            ref=lambda f: f["invoice_no"].map(norm_ref), doc=doc_dates
        )
        bills = rows[rows["voucher_type"].isin(_BILLS)]
        for _, group in bills.groupby(["party_cluster_id", "amount_paise"], sort=False):
            if not 2 <= len(group) <= self.max_repeats:
                continue
            for i in range(1, len(group)):
                cur, prev = group.iloc[i], group.iloc[i - 1]
                if (
                    cur["ref"] != prev["ref"]
                    and abs((cur["doc"] - prev["doc"]).days) <= self.window_days
                ):
                    yield self.flag(
                        "SSD_SAME_VENDOR_DIFF_INVOICE",
                        cur["voucher_id"],
                        f"{cur['party_name']} billed the same {rupees(cur['amount_paise'])} "
                        "again under a "
                        f"different invoice number ({prev['invoice_no']} then "
                        f"{cur['invoice_no']}).",
                        severity=Severity.LOW,
                        related=[prev["voucher_id"]],
                    )


@register
class SharedBankVendors(BaseDetector):
    """Different vendors paid into one bank account, and the bills they share."""

    name = "shared_bank_vendors"
    family = FlagFamily.DUPLICATE
    rule_codes = ("SSD_DIFF_VENDOR_SAME_BANK",)
    voucher_types = _BILLS + _PAYMENTS
    required_columns = ("party_cluster_id",)
    requires = ("parties",)
    window_days = 30

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        rows = posting_order(rows).assign(doc=doc_dates)
        parties = ctx.data.parties
        if "bank_account" not in parties.columns:
            return
        banks = parties.dropna(subset=["bank_account"])
        banks = banks[banks["bank_account"].astype(str).str.len() > 0]
        per_bank = banks.groupby("bank_account")["party_cluster_id"].nunique()
        shared = per_bank[per_bank > 1].index
        if len(shared) == 0:
            return
        cluster_bank = dict(zip(banks["party_cluster_id"], banks["bank_account"], strict=False))
        for bank in shared:
            members = banks[banks["bank_account"] == bank]
            names = ", ".join(sorted(members["name"].astype(str).unique()))
            for cluster in members["party_cluster_id"].dropna().unique():
                yield self.flag(
                    "SSD_DIFF_VENDOR_SAME_BANK",
                    str(cluster),
                    f"Bank account ending {str(bank)[-4:]} is shared by different parties: "
                    f"{names}.",
                    severity=Severity.HIGH,
                    target=FlagTarget.PARTY,
                    bank_last4=str(bank)[-4:],
                )
        bills = rows[rows["voucher_type"].isin(_BILLS)]
        payments = rows[rows["voucher_type"].isin(_PAYMENTS)]
        tagged = bills.assign(
            bank=bills["party_cluster_id"].map(cluster_bank),
            match_amt=bills["taxable_total_paise"].where(
                bills["taxable_total_paise"] > 0, bills["amount_paise"]
            ),
        )
        tagged = tagged[tagged["bank"].isin(shared)]
        pairs: list[tuple[pd.Series, pd.Series]] = []
        for _, group in tagged.groupby(["bank", "match_amt"], sort=False):
            if group["party_cluster_id"].nunique() < 2:
                continue
            for i in range(1, len(group)):
                cur = group.iloc[i]
                earlier = group.iloc[:i]
                other = earlier[
                    (earlier["party_cluster_id"] != cur["party_cluster_id"])
                    & ((cur["doc"] - earlier["doc"]).dt.days.abs() <= self.window_days)
                ]
                if not other.empty:
                    pairs.append((other.iloc[-1], cur))
        # The shadow vendor is the one whose bills are mostly copies: compare, per vendor,
        # the share of its bills that mirror the other vendor's. Equal shares: report both.
        mirrored: dict[str, set[str]] = defaultdict(set)
        for a, b in pairs:
            mirrored[a["party_cluster_id"]].add(a["voucher_id"])
            mirrored[b["party_cluster_id"]].add(b["voucher_id"])
        n_bills = tagged.groupby("party_cluster_id").size()
        share = {c: len(ids) / max(int(n_bills.get(c, 1)), 1) for c, ids in mirrored.items()}
        for a, b in pairs:
            sa, sb = share[a["party_cluster_id"]], share[b["party_cluster_id"]]
            if abs(sa - sb) < 1e-9:
                yield from self._suspect(b, a, payments)
                yield from self._suspect(a, b, payments)
            elif sb > sa:
                yield from self._suspect(b, a, payments)
            else:
                yield from self._suspect(a, b, payments)

    def _suspect(
        self, suspect: pd.Series, original: pd.Series, payments: pd.DataFrame
    ) -> Iterator[Flag]:
        yield self.flag(
            "SSD_DIFF_VENDOR_SAME_BANK",
            suspect["voucher_id"],
            f"{suspect['party_name']} billed {rupees(suspect['match_amt'])}, the same as "
            f"{original['party_name']} within {self.window_days} days, and both vendors use one "
            "bank account.",
            severity=Severity.HIGH,
            related=[original["voucher_id"]],
        )
        for _, pay in payment_of(payments, suspect).head(1).iterrows():
            yield self.flag(
                "SSD_DIFF_VENDOR_SAME_BANK",
                pay["voucher_id"],
                f"Payment of {rupees(pay['amount_paise'])} to {suspect['party_name']} for a bill "
                f"that repeats one from {original['party_name']}, which uses the same bank "
                "account.",
                severity=Severity.HIGH,
                related=[suspect["voucher_id"], original["voucher_id"]],
            )
