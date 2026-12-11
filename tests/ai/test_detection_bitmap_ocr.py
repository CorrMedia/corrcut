"""Generate Suggestions decodes bitmap subtitles when no text track is saved."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest

from corrcut.ai.run_detection_core import detect_from_media
from corrcut.ai.subtitles import SubtitleCue as OcrCue
from corrcut.ai.subtitles import subtitle_cues_for_detection
from corrcut.ai.worker import ocr_from_payload
from corrcut.domain.ai_suggestion import DetectionSettings, DetectionSource
from corrcut.domain.dialogue_target import DialogueTargetStrategy
from corrcut.domain.project import Project, SourceFileRecord, TrackRecord
from corrcut.domain.subtitle_cue import SubtitleCue, SubtitleSource
from corrcut.domain.time_point import TimePoint
from corrcut.engine.subtitles.cue_sets import set_cues_for_source


def _project(streams: list[dict[str, object]]) -> Project:
    track = TrackRecord(
        stream_index=1,
        codec="aac",
        channel_layout="stereo",
        channels=2,
        sample_rate=48_000,
        language="eng",
        dialogue_target_strategy=DialogueTargetStrategy.FULL_MIX,
    )
    return Project(
        source=SourceFileRecord(
            path=Path("movie.mkv"),
            fingerprint={},
            probe={"subtitle_streams": streams},
        ),
        tracks=[track],
        selected_audio_stream_index=1,
    )


def _cue(text: str, *, source: SubtitleSource) -> SubtitleCue:
    return SubtitleCue.create(
        start=TimePoint.from_seconds_float(1.0, 48_000),
        end=TimePoint.from_seconds_float(2.0, 48_000),
        text=text,
        source=source,
    )


def test_bitmap_only_media_has_no_saved_cues_for_detection() -> None:
    project = _project([{"index": 4, "codec": "hdmv_pgs_subtitle", "language": "eng"}])
    assert subtitle_cues_for_detection(project) is None


def test_saved_ocr_cues_are_reused_for_bitmap_media() -> None:
    project = _project([{"index": 4, "codec": "hdmv_pgs_subtitle", "language": "eng"}])
    set_cues_for_source(project, SubtitleSource.OCR, [_cue("oh shit", source=SubtitleSource.OCR)])
    project.active_subtitle_source = SubtitleSource.OCR
    cues = subtitle_cues_for_detection(project)
    assert cues is not None
    assert cues[0]["text"] == "oh shit"


def test_text_track_is_not_replaced_by_whisper_cues() -> None:
    project = _project(
        [
            {"index": 3, "codec": "subrip", "language": "eng"},
            {"index": 4, "codec": "hdmv_pgs_subtitle", "language": "eng"},
        ]
    )
    set_cues_for_source(
        project,
        SubtitleSource.WHISPER,
        [_cue("oh shit", source=SubtitleSource.WHISPER)],
    )
    project.active_subtitle_source = SubtitleSource.WHISPER
    assert subtitle_cues_for_detection(project) is None


def test_whisper_cues_used_when_no_subtitle_tracks() -> None:
    project = _project([])
    set_cues_for_source(
        project,
        SubtitleSource.WHISPER,
        [_cue("oh shit", source=SubtitleSource.WHISPER)],
    )
    project.active_subtitle_source = SubtitleSource.WHISPER
    cues = subtitle_cues_for_detection(project)
    assert cues is not None
    assert cues[0]["source"] == "whisper"


def _detect(monkeypatch: pytest.MonkeyPatch, streams: list[dict[str, object]], **kwargs: object):
    import corrcut.ai.run_detection_core as core

    monkeypatch.setattr(core, "extract_transcription_wav", lambda *args, **kw: None)
    monkeypatch.setattr(core, "transcribe_words", lambda *args, **kw: [])
    return detect_from_media(
        Path("movie.mkv"),
        stream_index=1,
        dialogue_target_strategy=DialogueTargetStrategy.FULL_MIX,
        channel_layout="stereo",
        sample_rate=48_000,
        language_raw="eng",
        subtitle_streams=streams,
        duration_seconds=30,
        settings=DetectionSettings(use_subtitles=True),
        **kwargs,  # type: ignore[arg-type]
    )


def test_generate_ocrs_bitmap_when_no_text_track(monkeypatch: pytest.MonkeyPatch) -> None:
    import corrcut.ai.run_detection_core as core

    monkeypatch.setattr(
        core,
        "ocr_bitmap_stream",
        lambda *args, **kwargs: (
            [OcrCue(start=Fraction(1), end=Fraction(2), text="oh shit")],
            4,
        ),
    )
    result = _detect(
        monkeypatch,
        [{"index": 4, "codec": "hdmv_pgs_subtitle", "language": "eng"}],
    )
    assert result.ocr_stream_index == 4
    assert result.ocr_cues[0]["text"] == "oh shit"
    subtitle_hits = [
        item
        for item in result.suggestions
        if item.detection_source == DetectionSource.SUBTITLE.value
    ]
    assert subtitle_hits
    assert subtitle_hits[0].matched_word == "shit"


def test_generate_skips_ocr_when_text_track_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    import corrcut.ai.run_detection_core as core

    def fail_ocr(*args: object, **kwargs: object) -> None:
        raise AssertionError("bitmap OCR should not run")

    monkeypatch.setattr(core, "ocr_bitmap_stream", fail_ocr)
    monkeypatch.setattr(core, "load_subtitle_words", lambda *args, **kwargs: ([], 3))
    result = _detect(
        monkeypatch,
        [
            {"index": 3, "codec": "subrip", "language": "eng"},
            {"index": 4, "codec": "hdmv_pgs_subtitle", "language": "eng"},
        ],
    )
    assert result.ocr_cues == ()
    assert result.suggestions == []


def test_generate_skips_ocr_when_cues_already_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    import corrcut.ai.run_detection_core as core

    def fail_ocr(*args: object, **kwargs: object) -> None:
        raise AssertionError("bitmap OCR should not run")

    monkeypatch.setattr(core, "ocr_bitmap_stream", fail_ocr)
    start = TimePoint.from_seconds_float(1.0, 48_000).to_json()
    end = TimePoint.from_seconds_float(2.0, 48_000).to_json()
    result = _detect(
        monkeypatch,
        [{"index": 4, "codec": "hdmv_pgs_subtitle", "language": "eng"}],
        project_subtitle_cues=[{"text": "oh shit", "start": start, "end": end}],
    )
    assert result.ocr_cues == ()
    assert any(item.matched_word == "shit" for item in result.suggestions)


def test_generate_keeps_audio_when_bitmap_ocr_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    import corrcut.ai.run_detection_core as core

    def fail_ocr(*args: object, **kwargs: object) -> None:
        raise RuntimeError("PaddleOCR is not installed")

    monkeypatch.setattr(core, "ocr_bitmap_stream", fail_ocr)
    result = _detect(
        monkeypatch,
        [{"index": 4, "codec": "hdmv_pgs_subtitle", "language": "eng"}],
    )
    assert result.suggestions == []
    assert result.ocr_error == "PaddleOCR is not installed"
    assert result.ocr_cues == ()


def test_ocr_worker_payload_serializes_cues(monkeypatch: pytest.MonkeyPatch) -> None:
    import corrcut.engine.subtitles.bitmap_ocr as bitmap_ocr

    monkeypatch.setattr(
        bitmap_ocr,
        "convert_bitmap_stream_to_cues",
        lambda *args, **kwargs: (
            [OcrCue(start=Fraction(3, 2), end=Fraction(5, 2), text="damn")],
            6,
        ),
    )
    payload = ocr_from_payload(
        {
            "source_path": "movie.mkv",
            "subtitle_streams": [{"index": 6, "codec": "dvd_subtitle", "language": "eng"}],
            "bitmap_stream_index": 6,
            "audio_language": "eng",
        }
    )
    assert payload["stream_index"] == 6
    assert payload["cues"] == [{"start": "3/2", "end": "5/2", "text": "damn"}]
