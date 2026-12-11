"""Merge Whisper and subtitle detections into one suggestion per utterance."""

from __future__ import annotations

from fractions import Fraction

from corrcut.ai.detect import merge_overlapping_suggestions
from corrcut.ai.match_events import (
    centers_within_slop,
    same_word_family,
    suggestion_center_seconds,
    time_ranges_overlap,
)
from corrcut.domain.ai_suggestion import AiSuggestion, DetectionSource


def _longer_phrase(a: str, b: str) -> str:
    return a if len(a) >= len(b) else b


def _combine_suggestions(primary: AiSuggestion, secondary: AiSuggestion) -> None:
    """Merge *secondary* into *primary* (mutates primary). Prefer primary timing (Whisper)."""
    primary.confidence = min(1.0, max(primary.confidence, secondary.confidence) * 1.05)
    primary.whisper_probability = max(primary.whisper_probability, secondary.whisper_probability)
    primary.transcript_phrase = _longer_phrase(
        primary.transcript_phrase, secondary.transcript_phrase
    )
    if primary.alignment_quality == "good" or secondary.alignment_quality == "good":
        primary.alignment_quality = "good"
    primary.detection_source = DetectionSource.BOTH.value
    if not primary.category and secondary.category:
        primary.category = secondary.category


def _exact_term(a: AiSuggestion, b: AiSuggestion) -> bool:
    return a.matched_term.casefold() == b.matched_term.casefold()


def _same_utterance_word(a: AiSuggestion, b: AiSuggestion) -> bool:
    """Same lexicon key, or the same word stored under two keys (``damn`` / ``goddamn``)."""
    return same_word_family(a.matched_term, b.matched_term) or same_word_family(
        a.matched_word, b.matched_word
    )


def _token_center(suggestion: AiSuggestion) -> Fraction:
    """Spoken-word center. Subtitle evidence is the whole cue, so ignore it here."""
    if (
        suggestion.detection_source == DetectionSource.SUBTITLE.value
        or suggestion.evidence_range is None
    ):
        return suggestion_center_seconds(suggestion)
    span = suggestion.evidence_range
    return (span.start.seconds + span.end.seconds) / 2


def _times_align(a: AiSuggestion, b: AiSuggestion, slop_ms: int) -> bool:
    return time_ranges_overlap(a.time_range, b.time_range) or centers_within_slop(
        a, b, slop_ms=slop_ms
    )


def _whisper_in_subtitle_cue(whisper: AiSuggestion, sub: AiSuggestion, slop: Fraction) -> bool:
    cue = sub.evidence_range
    if cue is None or sub.detection_source != DetectionSource.SUBTITLE.value:
        return False
    center = _token_center(whisper)
    return cue.start.seconds - slop <= center <= cue.end.seconds + slop


def _same_cue(a: AiSuggestion, b: AiSuggestion) -> bool:
    left = a.evidence_range
    right = b.evidence_range
    if left is None or right is None:
        return False
    same_start = left.start.seconds == right.start.seconds
    same_end = left.end.seconds == right.end.seconds
    return same_start and same_end


def _related_unique_in_cue(
    whisper: AiSuggestion,
    sub: AiSuggestion,
    whisper_suggestions: list[AiSuggestion],
    subtitle_suggestions: list[AiSuggestion],
    slop: Fraction,
) -> bool:
    """Pair different forms only when the cue has one hit from that family on each side."""
    if not _whisper_in_subtitle_cue(whisper, sub, slop):
        return False
    family_whisper = [
        item
        for item in whisper_suggestions
        if _same_utterance_word(item, sub) and _whisper_in_subtitle_cue(item, sub, slop)
    ]
    family_subs = [
        item
        for item in subtitle_suggestions
        if _same_cue(item, sub) and _same_utterance_word(item, whisper)
    ]
    return len(family_whisper) == 1 and len(family_subs) == 1


def _pair_rank(
    whisper: AiSuggestion,
    sub: AiSuggestion,
    whisper_suggestions: list[AiSuggestion],
    subtitle_suggestions: list[AiSuggestion],
    *,
    slop_ms: int,
) -> tuple[int, Fraction] | None:
    """Lower rank pairs first. None means these two hits are different utterances."""
    if whisper.stream_index != sub.stream_index:
        return None
    exact = _exact_term(whisper, sub)
    if not exact and not _same_utterance_word(whisper, sub):
        return None
    distance = abs(suggestion_center_seconds(whisper) - suggestion_center_seconds(sub))
    aligned = _times_align(whisper, sub, slop_ms)
    in_cue = _whisper_in_subtitle_cue(whisper, sub, Fraction(slop_ms, 1000))
    if exact and aligned:
        return (0, distance)
    if exact and in_cue:
        return (1, distance)
    if not exact and aligned:
        return (2, distance)
    if not exact and _related_unique_in_cue(
        whisper,
        sub,
        whisper_suggestions,
        subtitle_suggestions,
        Fraction(slop_ms, 1000),
    ):
        return (3, distance)
    return None


def merge_cross_source(
    whisper_suggestions: list[AiSuggestion],
    subtitle_suggestions: list[AiSuggestion],
    *,
    slop_ms: int,
) -> list[AiSuggestion]:
    """
    Keep Whisper hits; fold subtitle hits into duplicates or append subs-only gaps.

    The same word is one hit when the audio word falls inside the subtitle cue,
    even if the cue's interpolated token time is nowhere near the speech. Different
    forms (``fuck`` and ``fucking``) fold together when they line up in time, or
    when that cue contains only one of each. Repeated words in one line stay
    separate and pair with the nearest partner.
    """
    merged: list[AiSuggestion] = list(whisper_suggestions)
    ranked: list[tuple[tuple[int, Fraction], int, int]] = []
    for sub_index, sub_hit in enumerate(subtitle_suggestions):
        for whisper_index, whisper_hit in enumerate(merged):
            rank = _pair_rank(
                whisper_hit,
                sub_hit,
                merged,
                subtitle_suggestions,
                slop_ms=slop_ms,
            )
            if rank is not None:
                ranked.append((rank, sub_index, whisper_index))
    ranked.sort(key=lambda item: item[0])

    used_subs: set[int] = set()
    used_whisper: set[int] = set()
    for _rank, sub_index, whisper_index in ranked:
        if sub_index in used_subs or whisper_index in used_whisper:
            continue
        _combine_suggestions(merged[whisper_index], subtitle_suggestions[sub_index])
        used_subs.add(sub_index)
        used_whisper.add(whisper_index)

    for sub_index, sub_hit in enumerate(subtitle_suggestions):
        if sub_index not in used_subs:
            merged.append(sub_hit)
    return merge_overlapping_suggestions(merged)
