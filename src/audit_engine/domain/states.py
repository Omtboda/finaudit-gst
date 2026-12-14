"""GST state and union-territory codes (first two digits of a GSTIN and the POS code)."""

from typing import Final

STATE_CODES: Final[dict[str, str]] = {
    "01": "Jammu and Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "25": "Daman and Diu (pre-2020)",
    "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra",
    "28": "Andhra Pradesh (before division)",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman and Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
    "97": "Other Territory",
    "99": "Centre Jurisdiction",
}

#: Two-letter state abbreviations used by Zoho Books and others, mapped to GST codes.
STATE_ALPHA: Final[dict[str, str]] = {
    "JK": "01",
    "HP": "02",
    "PB": "03",
    "CH": "04",
    "UK": "05",
    "UT": "05",
    "HR": "06",
    "DL": "07",
    "RJ": "08",
    "UP": "09",
    "BR": "10",
    "SK": "11",
    "AR": "12",
    "NL": "13",
    "MN": "14",
    "MZ": "15",
    "TR": "16",
    "ML": "17",
    "AS": "18",
    "WB": "19",
    "JH": "20",
    "OR": "21",
    "OD": "21",
    "CG": "22",
    "CT": "22",
    "MP": "23",
    "GJ": "24",
    "DN": "26",
    "DD": "26",
    "MH": "27",
    "KA": "29",
    "GA": "30",
    "LD": "31",
    "KL": "32",
    "TN": "33",
    "PY": "34",
    "AN": "35",
    "TS": "36",
    "TG": "36",
    "AP": "37",
    "LA": "38",
}

#: Place-of-supply code used for exports. Not valid as a GSTIN prefix.
FOREIGN_POS: Final = "96"

#: Codes valid as a place of supply.
POS_CODES: Final[frozenset[str]] = frozenset(STATE_CODES) | {FOREIGN_POS}


def resolve_state(value: str | None) -> str | None:  # noqa: PLR0911
    """Turn ``"27"``, ``"7"``, ``"MH"``, ``"Maharashtra"`` or ``"27-Maharashtra"`` into a code."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    head = text.split("-", 1)[0].strip()
    if head.isdigit():
        code = head.zfill(2)
        return code if code in POS_CODES else None
    if text.upper() in STATE_ALPHA:
        return STATE_ALPHA[text.upper()]
    lowered = text.lower()
    if lowered in {"foreign country", "other countries", "outside india"}:
        return FOREIGN_POS
    for code, name in STATE_CODES.items():
        if name.lower() == lowered:
            return code
    return None


def state_name(code: str) -> str:
    """Name for a state or POS code, or ``"Unknown"``."""
    if code == FOREIGN_POS:
        return "Foreign Country"
    return STATE_CODES.get(code, "Unknown")
