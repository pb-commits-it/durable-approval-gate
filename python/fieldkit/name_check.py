"""Local confidential resemblance check. No private input leaves this module."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Literal

POLICY_VERSION = "field.name-policy.v3"
DEFAULT_DENYLIST = Path.home() / ".config/field-deployment/denylist.txt"
_SUFFIXES = {"inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "plc"}


def _words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKC", text).lower().replace("ß", "ss").replace("ς", "σ")
    decomposed = unicodedata.normalize("NFKD", folded)
    plain = "".join(c for c in decomposed if not unicodedata.category(c).startswith("M"))
    tokens = re.findall(r"[^\W_]+", plain)
    result = []
    for token in tokens:
        if token in _SUFFIXES:
            continue
        for suffix in sorted(_SUFFIXES, key=len, reverse=True):
            if token.endswith(suffix) and len(token) - len(suffix) >= 5:
                token = token[: -len(suffix)]
                break
        result.append(token)
    return result


def _distance(left: str, right: str) -> int:
    row = list(range(len(right) + 1))
    for i, a in enumerate(left, 1):
        new = [i]
        for j, b in enumerate(right, 1):
            new.append(min(new[-1] + 1, row[j] + 1, row[j - 1] + (a != b)))
        row = new
    return row[-1]


def _phonetic(word: str) -> str:
    groups = {
        c: str(i)
        for i, letters in enumerate(("bfpv", "cgjkqsxz", "dt", "l", "mn", "r"), 1)
        for c in letters
    }
    if not word:
        return ""
    codes = [groups.get(c, "0") for c in word]
    tail = [code for i, code in enumerate(codes[1:], 1) if code != codes[i - 1] and code != "0"]
    return (word[0] + "".join(tail) + "000")[:4]


def _entries(denylist: Path) -> list[list[str]]:
    entries = [
        _words(line)
        for line in denylist.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not entries or any(not entry for entry in entries):
        raise ValueError("unusable policy")
    return entries


def _boundary_match(words: list[str], target: str) -> bool:
    # Joining complete adjacent tokens handles spacing/punctuation variants without
    # matching any part of an ordinary word. Work stops at the target's actual length.
    for start in range(len(words)):
        joined = ""
        for end in range(start, len(words)):
            joined += words[end]
            if joined == target:
                return True
            if len(joined) >= len(target):
                break
    return False


def check_text(text: str, denylist: Path = DEFAULT_DENYLIST) -> bool:
    """Content mode: normalized complete tokens/phrases, never fuzzy word matching."""
    try:
        words = _words(text)
        return not any(_boundary_match(words, "".join(entry)) for entry in _entries(denylist))
    except (OSError, UnicodeError, ValueError):
        return False


def check_candidate(
    candidate: str, denylist: Path = DEFAULT_DENYLIST
) -> Literal["pass", "fail", "review"]:
    """Candidate mode: fuzzy resemblance needs private human review and blocks issuance."""
    try:
        entries = _entries(denylist)
        words = _words(candidate)
        compact = "".join(words)
        if not compact:
            return "fail"
        review = False
        for entry in entries:
            target = "".join(entry)
            if _boundary_match(words, target) or (len(target) >= 5 and target in compact):
                return "fail"
            if any(word in words for word in entry if len(word) >= 4):
                return "fail"
            targets = {target, *(word for word in entry if len(word) >= 5)}
            candidates = {compact, *(word for word in words if len(word) >= 4)}
            for comparable in targets:
                tolerance = 2 if len(comparable) >= 9 else 1 if len(comparable) >= 5 else 0
                for proposed in candidates:
                    if (
                        abs(len(proposed) - len(comparable)) <= tolerance
                        and _distance(proposed, comparable) <= tolerance
                    ):
                        review = True
                    if len(comparable) >= 5 and _phonetic(proposed) == _phonetic(comparable):
                        review = True
        return "review" if review else "pass"
    except (OSError, UnicodeError, ValueError):
        return "fail"


def check_bytes(data: bytes, denylist: Path = DEFAULT_DENYLIST) -> bool:
    """Text scans accept UTF-8 only; binary publication requires a reviewed text projection."""
    try:
        return check_text(data.decode("utf-8"), denylist)
    except UnicodeError:
        return False
