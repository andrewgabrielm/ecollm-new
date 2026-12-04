"""Owner-supplied words that are always masked, layered on top of the analyzer.

Each account can list names, companies, project code-names and so on. They are
matched case-insensitively as whole words (so "Ann" never masks inside
"Annual") and become ``CUSTOM_TERM`` placeholders exactly like detected
identifiers: masked before any model sees the text and restored only in the
answer shown to that account. Term values are never logged or put in errors.
"""

from __future__ import annotations

import re
import unicodedata

from backend.privacy.analyzer import Analyzer, DetectionSpan

ENTITY_TYPE = "CUSTOM_TERM"
MAX_TERMS = 200
MIN_LENGTH = 2
MAX_LENGTH = 100


class CustomTermError(ValueError):
    """Invalid term list; the message never contains the rejected value."""


def normalise_terms(values: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Trim, collapse inner whitespace, drop duplicates (case-insensitive), keep order."""
    if not isinstance(values, (list, tuple)) or len(values) > MAX_TERMS:
        raise CustomTermError(f"At most {MAX_TERMS} terms are allowed")
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if not isinstance(value, str):
            raise CustomTermError("Terms must be text")
        term = " ".join(value.split())
        if not term:
            continue
        if not MIN_LENGTH <= len(term) <= MAX_LENGTH:
            raise CustomTermError(f"Each term must be {MIN_LENGTH}-{MAX_LENGTH} characters")
        if any(unicodedata.category(char).startswith("C") for char in term):
            raise CustomTermError("Terms cannot contain control characters")
        if not any(char.isalnum() for char in term):
            raise CustomTermError("Terms need at least one letter or digit")
        key = term.casefold()
        if key not in seen:
            seen.add(key)
            result.append(term)
    return tuple(result)


def _pattern(terms: tuple[str, ...]) -> re.Pattern[str] | None:
    if not terms:
        return None
    # Longest first so "Acme Corp" wins over "Acme"; whole-word edges via
    # lookarounds so terms ending in punctuation still match cleanly.
    parts = [
        r"\s+".join(re.escape(word) for word in term.split(" "))
        for term in sorted(terms, key=len, reverse=True)
    ]
    return re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)", re.IGNORECASE)


class CustomTermAnalyzer:
    """Adds owner term matches to another analyzer's detections."""

    __slots__ = ("_base", "_pattern", "version")

    def __init__(self, base: Analyzer, terms: tuple[str, ...]) -> None:
        self._base = base
        self._pattern = _pattern(normalise_terms(terms))
        # The payload records the underlying scanner; owner terms are additive.
        self.version = base.version

    def __repr__(self) -> str:
        return "CustomTermAnalyzer(<redacted>)"

    def analyze(self, text: str) -> tuple[DetectionSpan, ...]:
        spans = tuple(self._base.analyze(text))
        if self._pattern is None:
            return spans
        return spans + tuple(
            DetectionSpan(ENTITY_TYPE, match.start(), match.end(), 1.0)
            for match in self._pattern.finditer(text)
        )
