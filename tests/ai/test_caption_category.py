"""Category guesses from original caption text."""

from corrcut.ai.caption_category import guess_categories_from_cues
from corrcut.ai.censor_text import best_profanity_hit
from corrcut.ai.swear_lexicon import SwearLexicon
from corrcut.domain.subtitle_cue import SubtitleCue, SubtitleSource
from corrcut.domain.time_point import TimePoint


def _cue(
    text: str,
    *,
    start: float,
    end: float,
    source: SubtitleSource = SubtitleSource.EMBEDDED,
    edited_text: str | None = None,
) -> SubtitleCue:
    return SubtitleCue.create(
        start=TimePoint.from_seconds_float(start, 48_000),
        end=TimePoint.from_seconds_float(end, 48_000),
        text=text,
        edited_text=text if edited_text is None else edited_text,
        source=source,
    )


def test_best_profanity_hit_prefers_the_phrase() -> None:
    hit = best_profanity_hit("You son of a bitch")
    assert hit is not None
    assert hit.matched_term == "bitch"
    assert hit.matched_word == "son of a bitch"
    assert hit.category == "profanity"


def test_best_profanity_hit_ignores_clean_text() -> None:
    assert best_profanity_hit("Hello there friend") is None


def test_cybersex_is_flagged_like_sex() -> None:
    lexicon = SwearLexicon.build(track_language="en")
    sex = guess_categories_from_cues(
        [_cue("they had sex", start=1.0, end=2.0)],
        start_s=1.0,
        end_s=2.0,
        audio=True,
        lexicon=lexicon,
    )
    cyber = guess_categories_from_cues(
        [_cue("they had cybersex", start=1.0, end=2.0)],
        start_s=1.0,
        end_s=2.0,
        audio=True,
        lexicon=lexicon,
    )
    assert sex == ["sexual_reference"]
    assert cyber == sex
    hit = best_profanity_hit("cybersex", lexicon=lexicon)
    assert hit is not None
    assert hit.matched_term == "sex"
    assert hit.category == "sexual"


def test_guess_ignores_edited_text() -> None:
    lexicon = SwearLexicon.build(track_language="en")
    cues = [_cue("hello there", start=1.0, end=2.0, edited_text="what the fuck")]
    assert (
        guess_categories_from_cues(
            cues,
            start_s=1.0,
            end_s=2.0,
            audio=True,
            lexicon=lexicon,
        )
        == []
    )


def test_guess_uses_the_cue_with_the_greatest_overlap() -> None:
    lexicon = SwearLexicon.build(track_language="en")
    cues = [
        _cue("what the fuck", start=1.0, end=1.4),
        _cue("oh shit", start=1.2, end=3.0),
    ]
    assert (
        guess_categories_from_cues(
            cues,
            start_s=1.0,
            end_s=2.0,
            audio=True,
            lexicon=lexicon,
        )
        == ["word_shit"]
    )


def test_overlapping_clean_cue_does_not_hide_a_profane_one() -> None:
    lexicon = SwearLexicon.build(track_language="en")
    cues = [
        _cue("hello there", start=1.0, end=3.0),
        _cue("what the fuck", start=2.5, end=3.0),
    ]
    assert (
        guess_categories_from_cues(
            cues,
            start_s=1.0,
            end_s=3.0,
            audio=True,
            lexicon=lexicon,
        )
        == ["word_fuck"]
    )


def test_visual_guess_keeps_spoken_profanity_and_caption_twin() -> None:
    lexicon = SwearLexicon.build(track_language="en")
    whisper = [
        _cue("what the fuck", start=1.0, end=2.0, source=SubtitleSource.WHISPER),
    ]
    assert (
        guess_categories_from_cues(
            whisper,
            start_s=1.0,
            end_s=2.0,
            audio=False,
            lexicon=lexicon,
        )
        == ["word_fuck"]
    )
    embedded = [
        _cue("what the fuck", start=1.0, end=2.0),
        _cue("asshole", start=1.0, end=2.0, source=SubtitleSource.OCR),
    ]
    assert (
        guess_categories_from_cues(
            embedded,
            start_s=1.0,
            end_s=2.0,
            audio=False,
            lexicon=lexicon,
        )
        == ["word_fuck", "word_caption_fuck"]
    )
    assert (
        guess_categories_from_cues(
            [_cue("you asshole", start=1.0, end=2.0, source=SubtitleSource.OCR)],
            start_s=1.0,
            end_s=2.0,
            audio=False,
            lexicon=lexicon,
        )
        == ["word_asshole"]
    )


def test_audio_guess_can_use_whisper() -> None:
    lexicon = SwearLexicon.build(track_language="en")
    assert (
        guess_categories_from_cues(
            [_cue("what the fuck", start=1.0, end=2.0, source=SubtitleSource.WHISPER)],
            start_s=1.0,
            end_s=2.0,
            audio=True,
            lexicon=lexicon,
        )
        == ["word_fuck"]
    )


def test_nearby_cues_are_used_when_the_region_has_no_profanity() -> None:
    lexicon = SwearLexicon.build(track_language="en")
    cues = [
        _cue("hello there", start=5.0, end=6.5),
        _cue("oh shit", start=3.0, end=4.5),
        _cue("what the fuck", start=7.2, end=8.0),
        _cue("damn", start=1.0, end=2.0),
    ]
    assert (
        guess_categories_from_cues(
            cues,
            start_s=5.0,
            end_s=6.0,
            audio=True,
            lexicon=lexicon,
        )
        == ["word_shit", "word_fuck"]
    )


def test_nearby_search_stops_outside_the_window() -> None:
    lexicon = SwearLexicon.build(track_language="en")
    cues = [_cue("what the fuck", start=1.0, end=2.9)]
    assert (
        guess_categories_from_cues(
            cues,
            start_s=5.0,
            end_s=6.0,
            audio=True,
            lexicon=lexicon,
        )
        == []
    )
    cues = [_cue("what the fuck", start=1.0, end=3.0)]
    assert (
        guess_categories_from_cues(
            cues,
            start_s=5.0,
            end_s=6.0,
            audio=True,
            lexicon=lexicon,
        )
        == ["word_fuck"]
    )
