from __future__ import annotations

import pytest

from audit_engine.config import AppConfig, load_config


@pytest.fixture(scope="session")
def config() -> AppConfig:
    return load_config(override_dir=None)
