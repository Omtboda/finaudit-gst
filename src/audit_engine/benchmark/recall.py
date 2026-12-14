"""Quick label check for synthetic data: did the expected rule fire on each anomaly.

This is a development aid for Phase 2, not the Phase 4 benchmark. Recall counts an
anomaly as caught when any of its expected rule codes flagged the labelled voucher
(or, for party-level labels, the party's cluster). False positives are counted on
the generator's *legitimate* edge cases, which are the cases most likely to fool a
detector.
"""

from __future__ import annotations

import pandas as pd


def _hits(flags: pd.DataFrame) -> set[tuple[str, str]]:
    return set(zip(flags["rule_code"], flags["target_id"].astype(str), strict=True))


def recall_by_kind(
    labels: pd.DataFrame, flags: pd.DataFrame, vouchers: pd.DataFrame
) -> pd.DataFrame:
    """Per anomaly kind: labelled items, items caught by an expected rule, recall."""
    hits = _hits(flags)
    cluster = vouchers.drop_duplicates("party_id").set_index("party_id")["party_cluster_id"]
    rows = []
    anomalies = labels[(labels["label"] == "ANOMALY") & labels["expected_rules"].fillna("").ne("")]
    for kind, group in anomalies.groupby("kind"):
        caught = 0
        for item in group.itertuples(index=False):
            codes = str(item.expected_rules).split(",")
            if item.target == "PARTY":
                target = str(cluster.get(item.target_id, item.target_id))
            else:
                target = str(item.voucher_id)
            caught += any((c, target) in hits for c in codes)
        rows.append(
            {
                "kind": kind,
                "labelled": len(group),
                "caught": caught,
                "recall": round(caught / len(group), 3),
            }
        )
    return pd.DataFrame(rows).sort_values("kind").reset_index(drop=True)


def legit_false_positives(labels: pd.DataFrame, flags: pd.DataFrame) -> pd.DataFrame:
    """Per legitimate edge-case kind: how many were flagged, and by which rules."""
    legit = labels[labels["label"] == "LEGIT_EDGE"]
    vflags = flags[flags["target"] == "VOUCHER"]
    merged = legit.merge(
        vflags[["target_id", "rule_code"]], left_on="voucher_id", right_on="target_id"
    )
    out = legit.groupby("kind").size().rename("cases").to_frame()
    out["flagged"] = merged.groupby("kind")["voucher_id"].nunique()
    out["rules"] = merged.groupby("kind")["rule_code"].agg(lambda s: ", ".join(sorted(set(s))))
    return out.fillna({"flagged": 0, "rules": ""}).astype({"flagged": int}).reset_index()
