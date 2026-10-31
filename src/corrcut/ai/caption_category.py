"""Best-guess category from original caption text that the lexicon would flag."""

from __future__ import annotations

from corrcut.ai.censor_text import best_profanity_hit
from corrcut.ai.swear_lexicon import SwearLexicon
from corrcut.domain.corr_categories import category_for_flagged_text
from corrcut.domain.subtitle_cue import SubtitleCue, SubtitleSource

# On-screen text. Whisper is a transcript of what was said, so it only
# informs audio edits.
_ON_SCREEN_SOURCES = frozenset(
    {
        SubtitleSource.EMBEDDED,
        SubtitleSource.OCR,
        SubtitleSource.USER,
    }
)
_SOURCE_RANK = {
    SubtitleSource.EMBEDDED: 0,
    SubtitleSource.OCR: 1,
    SubtitleSource.USER: 2,
    SubtitleSource.WHISPER: 3,
}


def guess_category_from_cues(
    cues: list[SubtitleCue],
    *,
    start_s: float,
    end_s: float,
    audio: bool,
    lexicon: SwearLexicon | None = None,
    track_language: str | None = None,
) -> str | None:
    """Category for the cue that overlaps ``[start_s, end_s)`` the most.

    Matches ``cue.text`` (the original line), not the edited line. Visual
    edits ignore Whisper cues. Equal overlap keeps the earlier, higher-quality
    source.
    """
    if end_s <= start_s or not cues:
        return None
    best: SubtitleCue | None = None
    best_overlap = 0.0
    for cue in _ranked_cues(cues):
        if not _source_applies(cue.source, audio=audio):
            continue
        overlap = _overlap_seconds(cue, start_s, end_s)
        if overlap > best_overlap:
            best = cue
            best_overlap = overlap
    if best is None:
        return None
    hit = best_profanity_hit(best.text, lexicon=lexicon, track_language=track_language)
    if hit is None:
        return None
    return category_for_flagged_text(
        matched_term=hit.matched_term,
        matched_word=hit.matched_word,
        category=hit.category,
        audio=audio,
    )


def _source_applies(source: SubtitleSource, *, audio: bool) -> bool:
    if audio:
        return True
    return source in _ON_SCREEN_SOURCES


def _ranked_cues(cues: list[SubtitleCue]) -> list[SubtitleCue]:
    return sorted(
        cues,
        key=lambda cue: (_SOURCE_RANK.get(cue.source, 99), float(cue.start.seconds)),
    )


def _overlap_seconds(cue: SubtitleCue, start_s: float, end_s: float) -> float:
    lo = max(start_s, float(cue.start.seconds))
    hi = min(end_s, float(cue.end.seconds))
    return max(0.0, hi - lo)
