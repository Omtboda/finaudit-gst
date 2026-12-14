"""Central detector registry. Detectors register with ``@register`` on import."""

from __future__ import annotations

import importlib
import pkgutil
from typing import TypeVar

from audit_engine.detectors.base import BaseDetector

_REGISTRY: dict[str, type[BaseDetector]] = {}
T = TypeVar("T", bound=type[BaseDetector])
_FAMILY_PACKAGES = ("rules", "recurring", "statistical", "gst", "compliance", "graph", "ml")


def register(cls: T) -> T:
    """Class decorator adding a detector to the registry."""
    if cls.name in _REGISTRY and _REGISTRY[cls.name] is not cls:
        raise ValueError(f"detector name {cls.name!r} registered twice")
    _REGISTRY[cls.name] = cls
    return cls


def discover() -> None:
    """Import every detector module so their ``@register`` decorators run."""
    for family in _FAMILY_PACKAGES:
        package = importlib.import_module(f"audit_engine.detectors.{family}")
        for info in pkgutil.iter_modules(package.__path__):
            importlib.import_module(f"{package.__name__}.{info.name}")


def all_detectors() -> dict[str, type[BaseDetector]]:
    """Registered detectors by name (after discovery)."""
    discover()
    return dict(sorted(_REGISTRY.items()))
