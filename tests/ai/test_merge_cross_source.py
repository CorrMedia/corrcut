"""Cross-source suggestion merge (Whisper + subtitles)."""

from fractions import Fraction

from corrcut.ai.merge_cross_source import merge_cross_source
from corrcut.domain.ai_suggestion import AiSuggestion, DetectionSource
from corrcut.domain.operation import TimeRange
from corrcut.domain.time_point import TimePoint


def _suggestion(
    term: str,
    start: float,
    end: float,
    *,
    source: str = DetectionSource.WHISPER.value,
    confidence: float = 0.9,
) -> AiSuggestion:
    return AiSuggestion.create(
        stream_index=1,
        time_range=TimeRange(
            TimePoint(Fraction(start)),
            TimePoint(Fraction(end)),
        ),
        matched_word=term,
        matched_term=term,
        transcript_phrase=f"phrase {term}",
        confidence=confidence,
        whisper_probability=confidence,
        alignment_quality="good",
        detection_source=source,
    )


def test_merge_combines_offset_duplicate() -> None:
    whisper = [_suggestion("fuck", 12.4, 12.9, source=DetectionSource.WHISPER.value)]
    subs = [
        _suggestion(
            "fuck",
            12.0,
            13.2,
            source=DetectionSource.SUBTITLE.value,
            confidence=0.85,
        )
    ]
    merged = merge_cross_source(whisper, subs, slop_ms=750)
    assert len(merged) == 1
    assert merged[0].detection_source == DetectionSource.BOTH.value
    assert merged[0].time_range.start.seconds == Fraction(12.4)
    assert merged[0].confidence >= 0.9


def test_merge_keeps_subs_only_gap() -> None:
    whisper = [_suggestion("shit", 1.0, 2.0)]
    subs = [_suggestion("damn", 50.0, 51.0, source=DetectionSource.SUBTITLE.value)]
    merged = merge_cross_source(whisper, subs, slop_ms=750)
    assert len(merged) == 2
    terms = {s.matched_term for s in merged}
    assert terms == {"shit", "damn"}


def test_merge_different_terms_same_time() -> None:
    whisper = [_suggestion("shit", 10.0, 11.0)]
    subs = [_suggestion("fuck", 10.2, 11.2, source=DetectionSource.SUBTITLE.value)]
    merged = merge_cross_source(whisper, subs, slop_ms=750)
    assert len(merged) == 2


def _cue(suggestion: AiSuggestion, start: float, end: float) -> AiSuggestion:
    suggestion.evidence_range = TimeRange(
        TimePoint(Fraction(start)),
        TimePoint(Fraction(end)),
    )
    return suggestion


def test_merge_same_word_when_subtitle_token_time_is_wrong() -> None:
    whisper = [_suggestion("fuck", 12.0, 12.4)]
    subs = [
        _cue(
            _suggestion("fuck", 15.5, 16.2, source=DetectionSource.SUBTITLE.value),
            11.0,
            17.0,
        )
    ]
    merged = merge_cross_source(whisper, subs, slop_ms=750)
    assert len(merged) == 1
    assert merged[0].detection_source == DetectionSource.BOTH.value
    assert merged[0].time_range.start.seconds == Fraction(12)


def test_merge_leaves_a_hit_outside_the_cue() -> None:
    whisper = [_suggestion("fuck", 30.0, 30.4)]
    subs = [
        _cue(
            _suggestion("fuck", 15.5, 16.2, source=DetectionSource.SUBTITLE.value),
            11.0,
            17.0,
        )
    ]
    merged = merge_cross_source(whisper, subs, slop_ms=750)
    assert len(merged) == 2
    assert {item.detection_source for item in merged} == {
        DetectionSource.WHISPER.value,
        DetectionSource.SUBTITLE.value,
    }


def test_merge_pairs_nearest_audio_hit_inside_one_cue() -> None:
    early = _suggestion("fuck", 11.2, 11.6)
    late = _suggestion("fuck", 16.2, 16.6)
    subs = [
        _cue(
            _suggestion("fuck", 16.0, 16.4, source=DetectionSource.SUBTITLE.value),
            11.0,
            17.0,
        )
    ]
    merged = merge_cross_source([early, late], subs, slop_ms=750)
    both = [item for item in merged if item.detection_source == DetectionSource.BOTH.value]
    audio = [item for item in merged if item.detection_source == DetectionSource.WHISPER.value]
    assert len(merged) == 2
    assert len(both) == 1
    assert len(audio) == 1
    assert both[0].time_range.start.seconds == Fraction(16.2)


def test_merge_related_forms_that_line_up() -> None:
    whisper = [_suggestion("fuck", 10.0, 11.0)]
    subs = [_suggestion("fucking", 10.2, 11.2, source=DetectionSource.SUBTITLE.value)]
    merged = merge_cross_source(whisper, subs, slop_ms=750)
    assert len(merged) == 1
    assert merged[0].detection_source == DetectionSource.BOTH.value
    assert merged[0].matched_term == "fuck"


def test_merge_related_forms_when_cue_has_only_one_of_each() -> None:
    whisper = [_suggestion("fuck", 12.0, 12.4)]
    subs = [
        _cue(
            _suggestion("fucking", 15.5, 16.2, source=DetectionSource.SUBTITLE.value),
            11.0,
            17.0,
        )
    ]
    merged = merge_cross_source(whisper, subs, slop_ms=750)
    assert len(merged) == 1
    assert merged[0].detection_source == DetectionSource.BOTH.value


def test_merge_keeps_two_family_members_in_one_cue() -> None:
    whisper = [_suggestion("fuck", 13.4, 13.8)]
    fucking = _cue(
        _suggestion("fucking", 11.0, 11.4, source=DetectionSource.SUBTITLE.value),
        11.0,
        17.0,
    )
    mother = _cue(
        _suggestion("motherfucker", 15.8, 16.4, source=DetectionSource.SUBTITLE.value),
        11.0,
        17.0,
    )
    merged = merge_cross_source(whisper, [fucking, mother], slop_ms=750)
    assert len(merged) == 3
    assert all(item.detection_source != DetectionSource.BOTH.value for item in merged)


def test_merge_surface_form_that_uses_a_different_key() -> None:
    whisper = [_suggestion("damn", 12.0, 12.4)]
    subtitle = _suggestion("goddamn", 15.5, 16.2, source=DetectionSource.SUBTITLE.value)
    subtitle.matched_term = "god"
    merged = merge_cross_source(whisper, [_cue(subtitle, 11.0, 17.0)], slop_ms=750)
    assert len(merged) == 1
    assert merged[0].detection_source == DetectionSource.BOTH.value


def test_merge_unrelated_keys_in_one_cue_stay_split() -> None:
    whisper = [_suggestion("god", 12.0, 12.4)]
    subs = [
        _cue(
            _suggestion("damn", 15.5, 16.2, source=DetectionSource.SUBTITLE.value),
            11.0,
            17.0,
        )
    ]
    merged = merge_cross_source(whisper, subs, slop_ms=750)
    assert len(merged) == 2


def test_merge_different_words_in_one_cue_stay_split() -> None:
    whisper = [_suggestion("shit", 12.0, 12.4)]
    subs = [
        _cue(
            _suggestion("fuck", 15.5, 16.2, source=DetectionSource.SUBTITLE.value),
            11.0,
            17.0,
        )
    ]
    merged = merge_cross_source(whisper, subs, slop_ms=750)
    assert len(merged) == 2


def test_overlapping_collapse_keeps_both_source() -> None:
    weaker = _suggestion("fuck", 10.0, 10.8, confidence=0.5)
    stronger = _suggestion("fuck", 10.4, 11.0, confidence=0.99)
    subs = [_suggestion("fuck", 10.0, 10.5, source=DetectionSource.SUBTITLE.value, confidence=0.4)]
    merged = merge_cross_source([weaker, stronger], subs, slop_ms=750)
    assert len(merged) == 1
    assert merged[0].detection_source == DetectionSource.BOTH.value
