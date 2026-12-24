"""The layer rule: domain <- application <- infrastructure and api. Inner layers never import outer ones."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).parents[2] / "src"
FRAMEWORKS = {"fastapi", "starlette", "psycopg", "redis", "anthropic", "fastembed", "sqlalchemy", "smtplib"}
FORBIDDEN = {
    "domain": {"application", "infrastructure", "api"},
    "application": {"infrastructure", "api"},
    "infrastructure": {"api"},
}
FILES = [p for p in SRC.rglob("*.py") if p.parent.name in FORBIDDEN]


def imports(path: Path) -> list[list[str]]:
    package = list(path.relative_to(SRC).parts[:-1])
    found = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found += [alias.name.split(".") for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            found.append(base + (node.module or "").split("."))
    return found


@pytest.mark.parametrize("path", FILES, ids=lambda p: str(p.relative_to(SRC)))
def test_layers(path: Path) -> None:
    layer = path.parent.name
    for name in imports(path):
        assert not FORBIDDEN[layer] & set(name), f"{layer} imports {'.'.join(name)}"
        if layer != "infrastructure":
            assert name[0] not in FRAMEWORKS, f"{layer} imports the framework {name[0]}"


def test_foundation_knows_no_product() -> None:
    for path in (SRC / "foundation").rglob("*.py"):
        assert all(name[0] != "products" for name in imports(path)), path
