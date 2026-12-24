"""Installed products: every package here with a `module.py` that has a `create` function."""

from collections.abc import Sequence
from importlib import import_module
from pathlib import Path

from foundation.services import ProductFactory

PRODUCTS: Sequence[ProductFactory] = tuple(
    import_module(f"products.{path.parent.name}.module").create
    for path in sorted(Path(__file__).parent.glob("*/module.py"))
)
