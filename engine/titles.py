"""engine/titles.py — Short question titles (first few words of the GMAT Club topic title)."""

from __future__ import annotations

TITLE_WORDS = 8


def short_title(text: str, words: int = TITLE_WORDS) -> str:
    cleaned = " ".join((text or "").split())  # also folds non-breaking spaces
    parts = cleaned.split(" ")
    if len(parts) <= words:
        return cleaned
    return " ".join(parts[:words]) + " ..."
