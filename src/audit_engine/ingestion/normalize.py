"""Party identity resolution.

Names are never overwritten. Each party gets a ``party_cluster_id`` built from, in order
of trust: GSTIN, PAN, exact normalised name, then fuzzy name. Fuzzy and name matches are
refused when the two parties carry different PANs, sit in different states, are a vendor
and a customer, or have names that differ only by a number, because near-identical
vendor masters are themselves a fraud signal.
A shared bank account is deliberately *not* a merge key: it is what detectors look for.
"""

from __future__ import annotations

import re
from collections import defaultdict

import pandas as pd
from rapidfuzz import fuzz

from audit_engine.domain.gstin import validate_gstin
from audit_engine.ingestion.adapters._common import stable_id

_SUFFIXES = {
    "pvt",
    "private",
    "ltd",
    "limited",
    "llp",
    "co",
    "company",
    "the",
    "ms",
    "m/s",
    "and",
    "corp",
    "corporation",
    "inc",
}
FUZZY_MIN = 93
_TRADE_KINDS = {"VENDOR", "CUSTOMER"}


def normalize_name(name: str | None) -> str:
    """Lowercase, drop punctuation and legal suffixes.

    ``M/s Mehta Traders Pvt. Ltd.`` becomes ``mehta traders``.
    """
    if not name:
        return ""
    text = name.lower().replace("&", " and ")
    text = re.sub(r"^\s*m\s*/\s*s\.?\s+", "", text)  # "M/s" prefix
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    tokens = [t for t in text.split() if t not in _SUFFIXES]
    return " ".join(tokens)


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def _pan(row: pd.Series) -> str | None:
    pan = row.get("pan")
    if isinstance(pan, str) and pan:
        return pan
    gstin = row.get("gstin")
    if isinstance(gstin, str) and validate_gstin(gstin).pan:
        return gstin[2:12]
    return None


def resolve_parties(
    client_id: str, vouchers: pd.DataFrame, parties: pd.DataFrame
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Fill ``party_id`` on vouchers and add ``party_cluster_id`` to both tables.

    Parties seen only on vouchers (no master) are added to the party table.
    """
    parties = parties.copy()
    if "party_id" not in parties.columns:
        parties = pd.DataFrame(
            columns=[
                "client_id",
                "party_id",
                "name",
                "kind",
                "gstin",
                "pan",
                "state_code",
                "bank_account",
            ]
        )
    known_ids = set(parties["party_id"])
    by_gstin = {
        g: p
        for g, p in zip(parties.get("gstin", []), parties["party_id"], strict=False)
        if isinstance(g, str) and g
    }
    by_name = {
        normalize_name(n): p for n, p in zip(parties["name"], parties["party_id"], strict=False)
    }

    vouchers = vouchers.copy()
    extra: dict[str, dict[str, object]] = {}
    filled: list[object] = []
    for pid, name, gstin in zip(
        vouchers["party_id"], vouchers["party_name"], vouchers["party_gstin"], strict=True
    ):
        if isinstance(pid, str) and pid in known_ids:
            filled.append(pid)
            continue
        if not isinstance(name, str) and not isinstance(gstin, str):
            filled.append(pd.NA)
            continue
        hit = (by_gstin.get(gstin) if isinstance(gstin, str) else None) or by_name.get(
            normalize_name(name)
        )
        if hit is None:
            hit = (
                pid
                if isinstance(pid, str)
                else stable_id("P", client_id, (name or "").lower(), gstin or "")
            )
            extra.setdefault(
                hit,
                {
                    "client_id": client_id,
                    "party_id": hit,
                    "name": name,
                    "gstin": gstin,
                    "kind": "UNKNOWN",
                },
            )
            if isinstance(gstin, str):
                by_gstin[gstin] = hit
            by_name[normalize_name(name)] = hit
        filled.append(hit)
    vouchers["party_id"] = pd.Series(filled, index=vouchers.index, dtype="string")
    if extra:
        parties = pd.concat([parties, pd.DataFrame(list(extra.values()))], ignore_index=True)

    uf = _UnionFind()
    keyed: dict[tuple[str, str], list[str]] = defaultdict(list)
    pans: dict[str, str | None] = {}
    norm: dict[str, str] = {}
    states: dict[str, str | None] = {}
    kinds: dict[str, str | None] = {}
    for _, row in parties.iterrows():
        pid = str(row["party_id"])
        uf.find(pid)
        pans[pid] = _pan(row)
        state = row.get("state_code")
        states[pid] = str(state) if isinstance(state, str) and state else None
        kind = row.get("kind")
        kinds[pid] = str(kind) if isinstance(kind, str) and kind in _TRADE_KINDS else None
        norm[pid] = normalize_name(row.get("name"))
        gstin = row.get("gstin")
        if isinstance(gstin, str) and gstin:
            keyed[("gstin", gstin)].append(pid)
        if pans[pid]:
            keyed[("pan", pans[pid] or "")].append(pid)
    for members in keyed.values():
        for other in members[1:]:
            uf.union(members[0], other)

    def compatible(a: str, b: str) -> bool:
        pa, pb = pans.get(a), pans.get(b)
        if pa and pb and pa != pb:
            return False
        sa, sb = states.get(a), states.get(b)
        if sa and sb and sa != sb:
            return False
        ka, kb = kinds.get(a), kinds.get(b)
        if ka and kb and ka != kb:
            return False
        return re.sub(r"\D", "", norm[a]) == re.sub(r"\D", "", norm[b])

    blocks: dict[str, list[str]] = defaultdict(list)
    for pid, key in norm.items():
        if key:
            blocks[key[:3]].append(pid)
    for members in blocks.values():
        for i, a in enumerate(members):
            for b in members[i + 1 :]:
                if uf.find(a) == uf.find(b) or not compatible(a, b):
                    continue
                if norm[a] == norm[b] or fuzz.token_sort_ratio(norm[a], norm[b]) >= FUZZY_MIN:
                    uf.union(a, b)

    parties["party_cluster_id"] = [uf.find(str(p)) for p in parties["party_id"]]
    cluster = dict(zip(parties["party_id"], parties["party_cluster_id"], strict=True))
    vouchers["party_cluster_id"] = pd.array(
        [cluster.get(p) if isinstance(p, str) else pd.NA for p in vouchers["party_id"]],
        dtype="string",
    )
    return vouchers, parties
