"""Splits PostgreSQL scripts into statements, respecting strings, comments and dollar quotes.

The text comes from customers. Every pattern is linear: repeats are possessive, so a failed match
never goes back over the text."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property

TOKEN = re.compile(r"""
    (?P<space>\s++|--[^\n\r]*+|(?<![^\n])\\[^\n]*+)                      # also psql commands such as \set
  | (?P<comment>/\*)
  | (?P<dollar>\$(?:[^\W\d]\w*+)?\$)
  | (?P<string>[eE]'[^'\\]*+(?:(?:\\.|'')[^'\\]*+)*+'|'[^']*+(?:''[^']*+)*+')
  | (?P<ident>"[^"]*+(?:""[^"]*+)*+")
  | (?P<open>[eE]?'|")
  | (?P<word>[^\W\d][\w$]*+)
  | (?P<number>\d[\d.]*+)
  | (?P<op>::|.)
""", re.X | re.S)
COMMENT_EDGE = re.compile(r"/\*|\*/")
MAX_NAME = 200  # PostgreSQL itself cuts names at 63 bytes.
MAX_NAME_PARTS = 4  # database.schema.table.column


class SQLError(ValueError):
    """The script cannot be split into statements. The message is safe to show."""


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    pos: int

    @property
    def value(self) -> str:
        """Keywords in upper case. Quoted names keep their quotes, so they never look like keywords."""
        return self.text.upper() if self.kind == "word" else self.text


PLACEHOLDER = {"string": "'...'", "ident": '"..."'}


@dataclass(frozen=True)
class Statement:
    index: int
    line: int
    text: str
    tokens: list[Token]

    @cached_property
    def words(self) -> str:
        return words(self.tokens)

    @cached_property
    def outer(self) -> set[str]:
        """Keywords outside parentheses: the WHERE of a subquery does not filter the statement."""
        found, depth = set(), 0
        for token in self.tokens:
            depth += nesting(token)
            if depth == 0:
                found.add(token.value)
        return found

    def with_concurrently(self, *after: str) -> list[str]:
        """This statement with CONCURRENTLY after the first of these keywords, if it has one."""
        token = next((t for t in self.tokens if t.value in after), None)
        if token is None:
            return []
        at = token.pos - self.tokens[0].pos + len(token.text)
        return [f"{self.text[:at]} CONCURRENTLY{self.text[at:]};"]


def words(tokens: Sequence[Token]) -> str:
    """One line of keywords and names, where strings and quoted names cannot imitate a keyword."""
    return " ".join(PLACEHOLDER.get(t.kind, t.value) for t in tokens)


def values(tokens: Sequence[Token]) -> list[str]:
    return [t.value for t in tokens]


def nesting(token: Token) -> int:
    return {"(": 1, ")": -1}.get(token.text, 0) if token.kind == "op" else 0


def tokenize(script: str) -> list[Token]:
    tokens: list[Token] = []
    pos = 0

    def unclosed(what: str) -> SQLError:
        return SQLError(f"The {what} starting on line {script.count(chr(10), 0, pos) + 1} is never closed.")

    while match := TOKEN.match(script, pos):
        kind, end = match.lastgroup or "op", match.end()
        if kind == "open":
            raise unclosed("quote")
        if kind == "comment":
            depth = 1
            while depth:
                edge = COMMENT_EDGE.search(script, end)
                if edge is None:
                    raise unclosed("comment")
                depth += 1 if edge[0] == "/*" else -1
                end = edge.end()
        elif kind == "dollar":
            close = script.find(match[0], end)
            if close < 0:
                raise unclosed(f"{match[0][:40]} text")
            end = close + len(match[0])
            tokens.append(Token("string", script[pos:end], pos))
        elif kind != "space":
            if kind in ("word", "ident") and end - pos > MAX_NAME:
                raise SQLError(f"A name on line {script.count(chr(10), 0, pos) + 1} is longer than PostgreSQL allows.")
            tokens.append(Token(kind, match[0], pos))
        pos = end
    return tokens


class _Splitter:
    def __init__(self, script: str):
        self._script = script
        self.statements: list[Statement] = []
        self._current: list[Token] = []
        self._line, self._counted = 1, 0
        self._depth = self._body = 0  # open parentheses, and open blocks of a BEGIN ATOMIC function body

    def take(self, token: Token) -> None:
        self._depth += nesting(token)
        if token.kind == "op" and token.text == ";" and self._depth <= 0 and not self._body:
            self.finish(token.pos)
            return
        if token.value == "ATOMIC" and self._current and self._current[-1].value == "BEGIN":
            self._body = 1
        elif self._body:
            self._body += {"CASE": 1, "END": -1}.get(token.value, 0)
        self._current.append(token)

    def finish(self, end: int) -> None:
        if self._current:
            start = self._current[0].pos
            self._line += self._script.count("\n", self._counted, start)
            self._counted = start
            text = self._script[start:end].strip()
            self.statements.append(Statement(len(self.statements) + 1, self._line, text, self._current))
        self._current, self._depth, self._body = [], 0, 0


def split(script: str) -> list[Statement]:
    splitter = _Splitter(script)
    for token in tokenize(script):
        splitter.take(token)
    splitter.finish(len(script))
    return splitter.statements


def clauses(tokens: Sequence[Token]) -> list[list[Token]]:
    """Split on commas outside parentheses: the separate actions of one ALTER TABLE."""
    parts: list[list[Token]] = [[]]
    depth = 0
    for token in tokens:
        depth += nesting(token)
        if token.kind == "op" and token.text == "," and depth == 0:
            parts.append([])
        else:
            parts[-1].append(token)
    return [p for p in parts if p]


def name_at(tokens: Sequence[Token], i: int) -> tuple[str, int]:
    """Read a name that may have a schema. Unquoted names fold to lower case, as in PostgreSQL."""
    parts: list[str] = []
    while i < len(tokens) and tokens[i].kind in ("word", "ident") and len(parts) < MAX_NAME_PARTS:
        token = tokens[i]
        parts.append(token.text.lower() if token.kind == "word" else token.text[1:-1].replace('""', '"'))
        i += 1
        if i == len(tokens) or tokens[i].text != ".":
            break
        i += 1
    if len(parts) > 1 and parts[0] == "public":
        parts = parts[1:]
    return ".".join(parts), i


def table_names(statements: Sequence[Statement]) -> set[str]:
    """Every name in lower case, with its schema. Columns and keywords are among them."""
    return {
        name_at(st.tokens, i)[0].lower() for st in statements for i, token in enumerate(st.tokens)
        if token.kind in ("word", "ident") and (i == 0 or st.tokens[i - 1].text != ".")
    }


def quote(name: str) -> str:
    return ".".join(
        p if re.fullmatch(r"[a-z_][a-z0-9_$]*", p) else '"' + p.replace('"', '""') + '"' for p in name.split(".")
    )
