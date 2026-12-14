import pytest

from audit_engine.domain.gstin import (
    GstinKind,
    build_gstin,
    compute_checksum,
    is_valid_pan,
    validate_gstin,
)


@pytest.mark.parametrize("gstin", ["27AAPFU0939F1ZV", "29AAGCB7383J1Z4"])
def test_known_valid_gstins(gstin: str) -> None:
    check = validate_gstin(gstin)
    assert check.is_valid
    assert check.kind is GstinKind.REGULAR
    assert check.state_code == gstin[:2]
    assert check.pan == gstin[2:12]


def test_normalises_case_and_spaces() -> None:
    check = validate_gstin(" 27aapfu0939f1zv ")
    assert check.is_valid
    assert check.normalized == "27AAPFU0939F1ZV"


def test_checksum_mismatch() -> None:
    check = validate_gstin("27AAPFU0939F1ZW")
    assert not check.is_valid
    assert "checksum mismatch" in check.errors


@pytest.mark.parametrize(
    ("gstin", "error"),
    [
        ("27AAPFU0939F1Z", "length"),
        ("00AAPFU0939F1ZV", "unknown state code"),
        ("", "missing"),
        ("27AAPFU0939F1Z@", "invalid characters"),
    ],
)
def test_invalid_shapes(gstin: str, error: str) -> None:
    check = validate_gstin(gstin)
    assert not check.is_valid
    assert any(error in e for e in check.errors)


def test_none_is_invalid_not_an_exception() -> None:
    assert not validate_gstin(None).is_valid


def test_build_gstin_round_trip() -> None:
    gstin = build_gstin("29", "ABCDE1234F", "2")
    assert validate_gstin(gstin).is_valid
    assert gstin[12] == "2"


def test_special_registration_accepted() -> None:
    first14 = "0799DEL00001ZA"  # no embedded PAN, e.g. a UIN-style number
    check = validate_gstin(first14 + compute_checksum(first14))
    assert check.kind is GstinKind.SPECIAL
    assert check.pan is None


def test_compute_checksum_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        compute_checksum("SHORT")


@pytest.mark.parametrize(
    ("pan", "ok"),
    [("ABCPE1234F", True), ("ABCDE1234F", False), ("abcpe1234f", True), (None, False)],
)
def test_pan(pan: str | None, ok: bool) -> None:
    assert is_valid_pan(pan) is ok
