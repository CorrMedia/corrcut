"""Best-guess categories from original subtitle text that the lexicon would flag."""

from __future__ import annotations

from corrcut.ai.censor_text import TextProfanityHit, best_profanity_hit
from corrcut.ai.swear_lexicon import SwearLexicon
from corrcut.domain.corr_categories import categories_for_flagged_text
from corrcut.domain.subtitle_cue import SubtitleCue, SubtitleSource

# On-screen text. Whisper is a transcript of what was said.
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

# How far past the edit to look when nothing inside the region is profanity.
_NEARBY_SECONDS = 2.0


def guess_categories_from_cues(
    cues: list[SubtitleCue],
    *,
    start_s: float,
    end_s: float,
    audio: bool,
    lexicon: SwearLexicon | None = None,
    track_language: str | None = None,
) -> list[str]:
    """Categories for profanity in subtitles on or just beside ``[start_s, end_s)``.

    Uses ``cue.text`` (the original line). A cue that overlaps the region and
    contains profanity wins. Otherwise the closest profane cue up to
    ``_NEARBY_SECONDS`` before the region and the closest one after it are
    both used. Equal overlap or distance keeps the earlier, higher-quality
    source.

    Audio edits suggest the spoken leaf. Visual edits do too — a blur can
    still be profanity — and an on-screen cue also suggests the caption twin
    when the catalog has that word.
    """
    if end_s <= start_s or not cues:
        return []

    direct: list[tuple[int, float, SubtitleCue, TextProfanityHit]] = []
    before: list[tuple[int, float, SubtitleCue, TextProfanityHit]] = []
    after: list[tuple[int, float, SubtitleCue, TextProfanityHit]] = []
    for rank, cue in enumerate(_ranked_cues(cues)):
        overlap = _overlap_seconds(cue, start_s, end_s)
        gap, side = _separation(cue, start_s, end_s)
        if overlap <= 0 and (side == 0 or gap > _NEARBY_SECONDS):
            continue
        hit = best_profanity_hit(cue.text, lexicon=lexicon, track_language=track_language)
        if hit is None:
            continue
        if overlap > 0:
            direct.append((rank, overlap, cue, hit))
        elif side < 0:
            before.append((rank, gap, cue, hit))
        else:
            after.append((rank, gap, cue, hit))

    chosen: list[tuple[float, int, SubtitleCue, TextProfanityHit]] = []
    if direct:
        best_overlap = max(item[1] for item in direct)
        rank, overlap, cue, hit = min(
            (item for item in direct if item[1] == best_overlap),
            key=lambda item: item[0],
        )
        chosen.append((0.0, rank, cue, hit))
    else:
        for group in (before, after):
            if not group:
                continue
            best_gap = min(item[1] for item in group)
            rank, gap, cue, hit = min(
                (item for item in group if item[1] == best_gap),
                key=lambda item: item[0],
            )
            chosen.append((gap, rank, cue, hit))
        chosen.sort(key=lambda item: (item[0], item[1]))

    categories: list[str] = []
    for _gap, _rank, cue, hit in chosen:
        for cat_id in categories_for_flagged_text(
            matched_term=hit.matched_term,
            matched_word=hit.matched_word,
            category=hit.category,
            audio=audio,
            on_screen=cue.source in _ON_SCREEN_SOURCES,
        ):
            if cat_id not in categories:
                categories.append(cat_id)
    return categories


def _ranked_cues(cues: list[SubtitleCue]) -> list[SubtitleCue]:
    return sorted(
        cues,
        key=lambda cue: (_SOURCE_RANK.get(cue.source, 99), float(cue.start.seconds)),
    )


def _overlap_seconds(cue: SubtitleCue, start_s: float, end_s: float) -> float:
    lo = max(start_s, float(cue.start.seconds))
    hi = min(end_s, float(cue.end.seconds))
    return max(0.0, hi - lo)


def _separation(cue: SubtitleCue, start_s: float, end_s: float) -> tuple[float, int]:
    """Gap in seconds and side: -1 before the region, +1 after, 0 when it overlaps."""
    cue_start = float(cue.start.seconds)
    cue_end = float(cue.end.seconds)
    if cue_end <= start_s:
        return start_s - cue_end, -1
    if cue_start >= end_s:
        return cue_start - end_s, 1
    return 0.0, 0
