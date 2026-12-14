"""Load packaged default config, deep-merge user overrides, and validate."""

from __future__ import annotations

import os
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from audit_engine.config.models import AppConfig

ENV_CONFIG_DIR = "AUDIT_ENGINE_CONFIG_DIR"
_FILES = {"audit": "audit_rules.yaml", "gst": "gst_rules.yaml", "erp": "erp_mappings.yaml"}


class ConfigError(ValueError):
    """Raised when a config file cannot be read or fails validation."""


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Merge ``override`` into a copy of ``base``. Mappings merge; everything else replaces."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _read_yaml(text: str, origin: str) -> dict[str, Any]:
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{origin}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{origin}: top level must be a mapping")
    return data


def load_config(override_dir: Path | str | None = None) -> AppConfig:
    """Load and validate all config.

    Args:
        override_dir: folder with override YAMLs. Defaults to ``$AUDIT_ENGINE_CONFIG_DIR``;
            missing folders or files are fine, defaults are used.

    Raises:
        ConfigError: on unreadable YAML or values that fail validation.

    """
    folder = override_dir or os.environ.get(ENV_CONFIG_DIR)
    defaults = resources.files("audit_engine.config") / "defaults"
    sections: dict[str, Any] = {}
    for key, filename in _FILES.items():
        data = _read_yaml((defaults / filename).read_text(encoding="utf-8"), filename)
        if folder:
            path = Path(folder) / filename
            if path.is_file():
                data = deep_merge(data, _read_yaml(path.read_text(encoding="utf-8"), str(path)))
        sections[key] = data
    try:
        return AppConfig.model_validate(sections)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
