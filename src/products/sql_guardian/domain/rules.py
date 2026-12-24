"""Severity points and texts of the rules. The points are judgements, kept in a data file."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Rule:
    points: int
    kind: str
    lock: str | None
    title: str
    why: str
    scales: bool = False  # The risk grows with the size of the table.

    @property
    def needs_strong_lock(self) -> bool:
        lock = self.lock or ""
        return lock == "SHARE" or ("EXCLUSIVE" in lock and lock != "ROW EXCLUSIVE")


class RuleBook:
    def __init__(self, data: Mapping[str, Any]):
        self._rules = {name: Rule(**rule) for name, rule in data["rules"].items()}
        self._levels: Mapping[str, int] = data["levels"]
        self._size_bands: list[tuple[int | None, float]] = [(top, factor) for top, factor in data["size_bands"]]

    def __getitem__(self, name: str) -> Rule:
        return self._rules[name]

    def level(self, points: int) -> str:
        return next((name for name, least in self._levels.items() if points >= least), "none")

    def points(self, rule: Rule, rows: int | None) -> int:
        factor = 1.0
        if rule.scales and rows is not None:
            factor = next(f for top, f in self._size_bands if top is None or rows <= top)
        return min(100, round(rule.points * factor))
