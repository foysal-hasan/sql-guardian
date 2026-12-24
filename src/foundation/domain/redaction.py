"""Removes obvious credentials before anything is stored or sent to the model. It cannot find every secret:
a password in plain prose looks like any other word."""

from __future__ import annotations

import re
from functools import partial

_VALUE = (
    r"""(?:\\"[^\n]{0,500}?\\"|"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'"""
    r"""|\S+?(?=[,;]?(?:\s|$)|\\?["'][,}\]]|,\\?"|&[\w.-]+=|[}\]](?:[\s,}\]]|$)))"""
)
NAMES = (
    r"(?:pass(?:word|wd|phrase|code)|[_-]pass|pwd|secret(?:[_-]?(?:access[_-]?)?key(?:[_-]?base)?)?|(?:auth|access|refresh|id|bot)?"
    r"[_-]?token|(?:api|access|private|encryption|signing|account)[_-]?key|client[_-]?secret|credentials?)"
)
_KEPT = r"(?!\[removed)"

type Rules = tuple[tuple[str, re.Pattern[str]], ...]

SHAPES: Rules = (  # Secrets that are known by their form alone.
    ("private key", re.compile(
        r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----"
        r"(?:(?:(?!-----BEGIN)[\s\S]){0,20000}?-----END [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----"
        r"|(?:(?:\\[nr]|\s)*[\w+/=]{16,})*)"  # A key that was cut off.
    )),
    ("access key", re.compile(
        r"\b(?:(?:AKIA|ASIA)[0-9A-Z]{16}|gh[pousr]_\w{20,}|github_pat_\w{20,}|glpat-[\w-]{16,}|npm_\w{30,}"
        r"|xox[a-z]-[\w-]{10,}|xapp-[\w-]{10,}|[srp]k_(?:live|test)_\w{10,}|whsec_\w{10,}|sk-[\w-]{16,}"
        r"|AIza[\w-]{30,}|ya29\.[\w-]{10,}|SG\.[\w-]{10,}\.[\w-]{10,}|dop_v1_\w{20,}|hf_\w{20,})"
    )),
    ("webhook address", re.compile(r"(?<=hooks\.slack\.com/)[\w/-]{10,}|(?<=/api/webhooks/)[\w/-]{20,}")),
    ("token", re.compile(r"(?<![\w-])eyJ[\w-]{8,}\.[\w-]{8,}(?:\.[\w-]*)?")),
    ("password", re.compile(r"(?<=://)(?P<keep>[^\s:/@]{0,100}:)(?!\d{1,5}(?:[/?#\s]|$))[^\s]{1,500}(?=@[\w.-])")),
)
RULES: Rules = (
    *SHAPES,
    ("cookie", re.compile(r"(?P<keep>\b(?:set-)?cookie[\"']?\s{0,3}[:=]\s{0,3}+)" + _KEPT + r"[^\n]+", re.I)),
    ("credentials", re.compile(
        r"(?P<keep>\bauthorization\\?[\"']?\s{0,3}[:=]\s{0,3}+(?:\\?[\"'])?+(?:(?:bearer|basic|token|digest)\s++)?+)"
        + _KEPT + r"[^\s\"'\\]+", re.I
    )),
    ("token", re.compile(r"(?P<keep>\b(?:bearer|basic)\s+)" + _KEPT + r"[\w.~+/=-]{16,}", re.I)),
    ("secret", re.compile(
        rf"(?P<keep>{NAMES}\\?[\"']?(?:\s{{0,3}}(?>:=|=>|[:=])\s{{0,3}}+|\s+(?=[\"'])))" + _KEPT + _VALUE, re.I
    )),
    ("secret", re.compile(rf"(?P<keep>--?{NAMES}\s+)" + _KEPT + r"(?!-)\S+", re.I)),
    ("password", re.compile(
        r"(?P<keep>\bpass(?:word|phrase|code)\s+(?:is|was|to|now)\s+(?:now\s+)?)"
        + _KEPT + r"(?=\S*[\d!#$%^&*])\S+", re.I
    )),
)

# In source code, `password = form.password` is a name and not a secret, so only quoted values are removed.
# `credentials: "include"` is an option of fetch, and not a credential.
_QUOTED = r"(?!\[removed|(?:same-origin|include|omit)(?P=quote))(?:(?!(?P=quote))[^\\\n]|\\.)+(?=(?P=quote))"
CODE_RULES: Rules = (
    *SHAPES,
    ("secret", re.compile(
        rf"(?P<keep>{NAMES}[\"'`\]]{{0,2}}(?:\s{{0,3}}:\s{{0,3}}[\w.\[\]| ]{{1,40}}?)?\s{{0,3}}(?:=>|:=|[:=]=?)"
        rf"\s{{0,3}}[rbu]{{0,2}}(?P<quote>[\"'`])){_QUOTED}", re.I
    )),
    ("secret", re.compile(
        rf"(?P<keep>\bdefine\(\s{{0,3}}[\"']\w{{0,40}}{NAMES}[\"']\s{{0,3}},\s{{0,3}}(?P<quote>[\"'])){_QUOTED}",
        re.I,
    )),
)


def redact(text: str, rules: Rules = RULES) -> tuple[str, int]:
    """The text without the secrets that were found, and how many there were. Lines keep their numbers."""
    total = 0
    for name, pattern in rules:
        text, found = pattern.subn(partial(_mark, name), text)
        total += found
    return text, total


def _mark(name: str, match: re.Match[str]) -> str:
    keep = match.groupdict().get("keep") or ""
    return f"{keep}[removed: {name}]" + "\n" * match[0].count("\n", len(keep))
