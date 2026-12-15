"""Digit tests on purchase amounts: Benford first digit, first two digits, last two digits.

Only non-recurring purchase bills are tested (recurring bills repeat one amount and
would distort the distributions). Each test needs a minimum sample, and is skipped
rather than run on too little data.
"""

from __future__ import annotations

from collections.abc import Iterator

import numpy as np
import pandas as pd
from scipy import stats
from typing_extensions import override

from audit_engine.detectors.base import BaseDetector, DetectionContext, rupees
from audit_engine.detectors.registry import register
from audit_engine.domain.enums import DetectorScope, FlagFamily, FlagTarget, Severity
from audit_engine.domain.flags import Flag

# Nigrini's conformity bands for the first-two-digits test (first-digit bands are in config).
FIRST_TWO_BANDS = (0.0012, 0.0018, 0.0022)
SUSPECT_ENDINGS = frozenset({0, 50, 95, 99})
_P_SUSPECT = len(SUSPECT_ENDINGS) / 100
_LAST_TWO_PARTY_MIN = 12
_LAST_TWO_SHARE_MIN = 0.25
_LAST_TWO_ALPHA = 1e-3
_MIN_RUPEES = 10  # first-digit tests ignore tiny amounts


def benford_expected(digits: np.ndarray) -> np.ndarray:
    """Benford probability of each leading-digit block (1-9 or 10-99)."""
    return np.log10(1 + 1 / digits)


def leading_digits(rupees: pd.Series, n_digits: int) -> pd.Series:
    """First ``n_digits`` digits of each amount (amounts below 10**(n-1) dropped)."""
    values = rupees[rupees >= max(_MIN_RUPEES, 10 ** (n_digits - 1))].astype("int64")
    lengths = np.floor(np.log10(values.to_numpy(dtype=float))).astype(int) + 1
    return pd.Series(values.to_numpy() // 10 ** (lengths - n_digits), index=values.index)


def mad(observed: pd.Series, digits: np.ndarray) -> float:
    """Mean absolute deviation between observed shares and Benford."""
    share = observed.value_counts(normalize=True).reindex(digits, fill_value=0).to_numpy()
    return float(np.mean(np.abs(share - benford_expected(digits))))


def conformity(value: float, bands: tuple[float, float, float]) -> str:
    """Nigrini label for a MAD value."""
    close, acceptable, marginal = bands
    if value <= close:
        return "close conformity"
    if value <= acceptable:
        return "acceptable conformity"
    if value <= marginal:
        return "marginal conformity"
    return "nonconformity"


def _purchases(rows: pd.DataFrame) -> pd.DataFrame:
    out = rows[rows["taxable_total_paise"] > 0]
    return out.assign(rupees=out["taxable_total_paise"] // 100)


@register
class BenfordTests(BaseDetector):
    """First-digit and first-two-digit Benford tests on the client's purchase bills."""

    name = "benford"
    family = FlagFamily.STATISTICAL
    rule_codes = ("BENFORD_FIRST_DIGIT", "BENFORD_FIRST_TWO")
    scope = DetectorScope.NON_RECURRING
    voucher_types = ("PURCHASE_INVOICE",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        cfg = ctx.config.audit.statistical
        bands = (cfg.mad_bands.close, cfg.mad_bands.acceptable, cfg.mad_bands.marginal)
        bills = _purchases(rows)
        tests = (
            ("BENFORD_FIRST_DIGIT", 1, np.arange(1, 10), cfg.min_n_first_digit, bands),
            ("BENFORD_FIRST_TWO", 2, np.arange(10, 100), cfg.min_n_first_two, FIRST_TWO_BANDS),
        )
        for code, n_digits, digits, min_n, test_bands in tests:
            yield from self._test(code, bills, n_digits, digits, min_n=min_n, bands=test_bands)

    def _test(
        self,
        code: str,
        bills: pd.DataFrame,
        n_digits: int,
        digits: np.ndarray,
        *,
        min_n: int,
        bands: tuple[float, float, float],
    ) -> Iterator[Flag]:
        lead = leading_digits(bills["rupees"], n_digits)
        if len(lead) >= min_n:
            value = mad(lead, digits)
            label = conformity(value, bands)
            if label == "nonconformity":
                yield self.flag(
                    code,
                    "ALL_PURCHASES",
                    f"Purchase amounts as a whole do not follow Benford's law ({n_digits}-digit "
                    "test, "
                    f"MAD {value:.4f}, n={len(lead)}).",
                    severity=Severity.LOW,
                    target=FlagTarget.GROUP,
                    mad=round(value, 5),
                    n=len(lead),
                    conformity=label,
                )
        # Per vendor only where the vendor alone has enough bills.
        parties = bills.loc[lead.index, "party_cluster_id"]
        for party, idx in lead.groupby(parties).groups.items():
            if len(idx) < min_n:
                continue
            value = mad(lead.loc[idx], digits)
            label = conformity(value, bands)
            if label != "nonconformity":
                continue
            name = bills.loc[idx[0], "party_name"]
            yield self.flag(
                code,
                str(party),
                f"Bills from {name} do not follow Benford's law ({n_digits}-digit test, MAD "
                f"{value:.4f}, n={len(idx)}).",
                severity=Severity.MEDIUM,
                target=FlagTarget.PARTY,
                mad=round(value, 5),
                n=len(idx),
                conformity=label,
            )


@register
class LastTwoDigits(BaseDetector):
    """Vendors whose bills end in 00, 50, 95 or 99 rupees far more often than chance."""

    name = "last_two_digits"
    family = FlagFamily.STATISTICAL
    rule_codes = ("LAST_TWO_DIGITS",)
    scope = DetectorScope.NON_RECURRING
    voucher_types = ("PURCHASE_INVOICE",)
    required_columns = ("party_cluster_id",)

    @override
    def detect(self, ctx: DetectionContext, rows: pd.DataFrame) -> Iterator[Flag]:
        cfg = ctx.config.audit.statistical
        bills = _purchases(rows)
        bills = bills[bills["rupees"] >= 100]
        # Round-thousand bills are the round-number detector's concern; keep them out here.
        bills = bills.assign(ending=(bills["rupees"] % 100).astype(int))
        bills = bills.assign(
            suspect=bills["ending"].isin(SUSPECT_ENDINGS) & (bills["rupees"] % 1000 != 0)
        )
        if len(bills) >= cfg.min_n_last_two:
            counts = bills["ending"].value_counts().reindex(range(100), fill_value=0)
            chi2, p = stats.chisquare(counts.to_numpy())
            if p < _LAST_TWO_ALPHA:
                yield self.flag(
                    "LAST_TWO_DIGITS",
                    "ALL_PURCHASES",
                    f"Last two rupee digits of purchase bills are not uniform (chi-square "
                    f"{chi2:.0f}, p={p:.1e}, n={len(bills)}).",
                    severity=Severity.LOW,
                    target=FlagTarget.GROUP,
                    chi2=round(float(chi2), 1),
                    p_value=float(p),
                    n=len(bills),
                )
        for party, group in bills.groupby("party_cluster_id", sort=False):
            # Distinct amounts only: a fixed price billed every month is not made-up digits.
            distinct = group.drop_duplicates("taxable_total_paise")
            n = len(distinct)
            if n < _LAST_TWO_PARTY_MIN:
                continue
            k = int(distinct["suspect"].sum())
            share = k / n
            if share < _LAST_TWO_SHARE_MIN:
                continue
            p = float(stats.binomtest(k, n, _P_SUSPECT, alternative="greater").pvalue)
            if p >= _LAST_TWO_ALPHA:
                continue
            name = group["party_name"].iloc[0]
            yield self.flag(
                "LAST_TWO_DIGITS",
                str(party),
                f"{share:.0%} of {n} bills from {name} end in 00, 50, 95 or 99 rupees "
                f"(about 4% expected; p={p:.1e}).",
                severity=Severity.MEDIUM,
                target=FlagTarget.PARTY,
                share=round(share, 3),
                n=n,
                p_value=p,
            )
            # Every bill of such a vendor is in question, not only the ones that end oddly.
            for _, row in group.iterrows():
                yield self.flag(
                    "LAST_TWO_DIGITS",
                    row["voucher_id"],
                    f"Bill of {rupees(row['taxable_total_paise'])} from {name}, a vendor whose "
                    "amounts "
                    f"end in 00/50/95/99 rupees {share:.0%} of the time.",
                    severity=Severity.MEDIUM if row["suspect"] else Severity.LOW,
                    ending=int(row["ending"]),
                    vendor_share=round(share, 3),
                )
