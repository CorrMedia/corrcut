"""Token normalization for lexicon matching and suggestion display."""

from __future__ import annotations

import re
import unicodedata

_LEET = str.maketrans(
    {
        "0": "o",
        "1": "i",
        "3": "e",
        "4": "a",
        "5": "s",
        "@": "a",
        "$": "s",
    }
)


def _collapse_repeated_letters(text: str) -> str:
    return re.sub(r"(.)\1{2,}", r"\1\1", text)


# Sentence punctuation is stripped for display. Internal hyphens and apostrophes stay.
_DISPLAY_PUNCT_KEEP = frozenset("-'’‘ʼ‐‑")
_EDGE_HYPHENS = "-‐‑"


def strip_display_punctuation(text: str) -> str:
    """Remove periods, commas, and other sentence punctuation.

    Hyphens and apostrophes inside a word stay (``well-known``, ``fuckin'``).
    Hyphens at the start or end of the text are stripped (``-shit``, ``damn-``).
    """
    kept = [
        ch
        for ch in text
        if ch in _DISPLAY_PUNCT_KEEP or not unicodedata.category(ch).startswith("P")
    ]
    cleaned = re.sub(r"\s+", " ", "".join(kept)).strip()
    return cleaned.strip(_EDGE_HYPHENS).strip()


def normalize_token(text: str) -> str:
    """Lowercase, strip punctuation, leet-speak, collapse repeats."""
    token = text.lower().translate(_LEET)
    token = re.sub(r"[^a-z']+", "", token)
    token = _collapse_repeated_letters(token)
    return token
