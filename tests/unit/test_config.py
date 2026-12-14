from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from audit_engine.config import AppConfig, ConfigError, load_config
from audit_engine.config.loader import deep_merge


def test_defaults_load(config: AppConfig) -> None:
    assert config.audit.compliance.msme.payment_days == 45
    assert config.audit.required_role(Decimal(49_999)) == "EXECUTIVE"
    assert set(config.erp.profiles) >= {"tally_daybook", "zoho_books_invoices", "gstr2b_json"}


@pytest.mark.parametrize(
    ("d", "rate", "valid"),
    [
        (date(2025, 9, 21), "12", True),
        (date(2025, 9, 22), "12", False),
        (date(2025, 9, 22), "40", True),
        (date(2024, 1, 1), "40", False),
        (date(2025, 10, 1), "18.0", True),
        (date(2025, 10, 1), "0.25", True),
        (date(2025, 10, 1), "15", False),
    ],
)
def test_rates_are_date_effective(config: AppConfig, d: date, rate: str, valid: bool) -> None:
    assert config.gst.is_valid_rate(Decimal(rate), d) is valid


def test_b2cl_threshold_change(config: AppConfig) -> None:
    assert config.gst.b2cl_limit_on(date(2024, 7, 31)) == 250000
    assert config.gst.b2cl_limit_on(date(2024, 8, 1)) == 100000


def test_no_schedule_before_gst(config: AppConfig) -> None:
    with pytest.raises(LookupError):
        config.gst.schedule_on(date(2017, 6, 30))


@pytest.mark.parametrize(
    ("amount", "role"),
    [(49_999, "EXECUTIVE"), (50_000, "MANAGER"), (999_999, "DIRECTOR"), (10**8, "BOARD")],
)
def test_required_role(config: AppConfig, amount: int, role: str) -> None:
    assert config.audit.required_role(Decimal(amount)) == role


def test_override_is_deep_merged(tmp_path: Path) -> None:
    (tmp_path / "audit_rules.yaml").write_text(
        "scoring:\n  alert_threshold: 65\n", encoding="utf-8"
    )
    cfg = load_config(tmp_path)
    assert cfg.audit.scoring.alert_threshold == 65
    assert cfg.audit.scoring.weights["DUP_EXACT"] == 0.60  # untouched siblings survive


def test_env_var_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "audit_rules.yaml").write_text(
        "duplicates:\n  fuzzy_window_days: 3\n", encoding="utf-8"
    )
    monkeypatch.setenv("AUDIT_ENGINE_CONFIG_DIR", str(tmp_path))
    assert load_config().audit.duplicates.fuzzy_window_days == 3


@pytest.mark.parametrize(
    ("filename", "body", "match"),
    [
        ("audit_rules.yaml", "scoring:\n  weights:\n    DUP_EXACT: 1.5\n", "weights"),
        ("audit_rules.yaml", "duplicates:\n  typo_key: 1\n", "typo_key"),
        ("audit_rules.yaml", "company:\n  state_code: '29'\n", "company"),
        (
            "gst_rules.yaml",
            "rate_schedules:\n  - {name: a, effective_from: 2020-01-01, standard_rates: [5]}\n"
            "  - {name: b, effective_from: 2021-01-01, standard_rates: [5]}\n",
            "overlap",
        ),
        ("erp_mappings.yaml", "profiles: [1, 2", "erp_mappings"),
    ],
)
def test_bad_overrides_fail_fast(tmp_path: Path, filename: str, body: str, match: str) -> None:
    (tmp_path / filename).write_text(body, encoding="utf-8")
    with pytest.raises(ConfigError, match=match):
        load_config(tmp_path)


def test_deep_merge_replaces_lists() -> None:
    assert deep_merge({"a": {"b": [1, 2], "c": 1}}, {"a": {"b": [3]}}) == {"a": {"b": [3], "c": 1}}
