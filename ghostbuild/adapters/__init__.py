"""Registry of ecosystem adapters.

To add an ecosystem, implement ``BuildAdapter`` and append an instance here.
"""

from __future__ import annotations

from ghostbuild.adapters.base import BuildAdapter
from ghostbuild.adapters.node import NodeAdapter
from ghostbuild.adapters.python import PythonAdapter

# Detection order matters: a directory with both pyproject.toml and package.json is treated as Python.
ADAPTERS: tuple[BuildAdapter, ...] = (PythonAdapter(), NodeAdapter())


def get_adapters() -> tuple[BuildAdapter, ...]:
    """Return all registered adapters, in detection order."""
    return ADAPTERS


__all__ = ["ADAPTERS", "BuildAdapter", "NodeAdapter", "PythonAdapter", "get_adapters"]
