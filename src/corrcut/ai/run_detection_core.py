"""Shared in-process detection: Whisper + optional text or bitmap subtitles."""

from __future__ import annotations

import logging
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from corrcut.ai.bitmap_ocr_job import ocr_bitmap_stream
from corrcut.ai.detect import detect_suggestions
from corrcut.ai.detection_result import DetectionResult
from corrcut.ai.extract import extract_transcription_wav
from corrcut.ai.language import whisper_language_code
from corrcut.ai.merge_cross_source import merge_cross_source
from corrcut.ai.subtitles import (
    SubtitleCue,
    load_subtitle_words,
    select_bitmap_subtitle_stream_index,
    select_subtitle_stream_index,
    words_from_cues,
)
from corrcut.ai.transcribe import transcribe_words
from corrcut.domain.ai_suggestion import AiSuggestion, DetectionSettings
from corrcut.domain.dialogue_target import DialogueTargetStrategy
from corrcut.engine.jobs.cancel import JobCancelled, check_cancelled

logger = logging.getLogger(__name__)


def detect_from_media(
    source_path: Path,
    *,
    stream_index: int,
    dialogue_target_strategy: DialogueTargetStrategy,
    channel_layout: str | None,
    sample_rate: int,
    language_raw: str | None,
    subtitle_streams: list[dict[str, Any]],
    duration_seconds: float | None,
    settings: DetectionSettings,
    cancel_event: object | None = None,
    progress: Callable[[int, str], None] | None = None,
    log: Callable[[str], None] | None = None,
    project_subtitle_cues: list[dict[str, Any]] | None = None,
    bitmap_stream_index: int | None = None,
    ocr_python: str | None = None,
) -> DetectionResult:
    def emit(line: str) -> None:
        if log is not None:
            log(line)
        logger.info(line)

    scale = {"start": 0, "span": 100}

    def report(percent: int, message: str) -> None:
        if progress is None:
            return
        clamped = max(0, min(100, percent))
        progress(scale["start"] + int(scale["span"] * clamped / 100), message)

    language = whisper_language_code(settings.language or language_raw)
    ocr_produced: list[SubtitleCue] = []
    ocr_stream_index: int | None = None
    ocr_error: str | None = None
    if _should_ocr_bitmap(
        settings.use_subtitles,
        subtitle_streams,
        project_cues=project_subtitle_cues,
        preferred_text_index=settings.subtitle_stream_index,
        preferred_bitmap_index=bitmap_stream_index,
        audio_language=language_raw,
    ):
        report(0, "Converting bitmap subtitles…")

        def ocr_progress(percent: int, message: str) -> None:
            if progress is not None:
                progress(int(35 * max(0, min(100, percent)) / 100), message)

        try:
            ocr_produced, ocr_stream_index = ocr_bitmap_stream(
                source_path,
                subtitle_streams,
                preferred_stream_index=bitmap_stream_index,
                audio_language=language_raw,
                language_hint=settings.language,
                python=ocr_python,
                cancel_event=cancel_event,
                progress=ocr_progress,
                log=emit,
            )
        except JobCancelled:
            raise
        except (OSError, RuntimeError) as exc:
            ocr_error = str(exc)
            emit(f"Bitmap subtitle OCR failed: {exc}")
        else:
            emit(
                f"OCR converted {len(ocr_produced)} cue(s) from bitmap stream #{ocr_stream_index}"
            )
        scale["start"] = 35
        scale["span"] = 65

    duration = float(duration_seconds) if duration_seconds is not None else None

    report(0, "Extracting dialogue audio…")
    with tempfile.TemporaryDirectory(prefix="ms_ai_") as tmp:
        wav_path = Path(tmp) / "dialogue.wav"
        extract_transcription_wav(
            source_path,
            stream_index,
            wav_path,
            strategy=dialogue_target_strategy,
            channel_layout=channel_layout,
            cancel_event=cancel_event,
        )
        check_cancelled(cancel_event)  # type: ignore[arg-type]

        words = transcribe_words(
            wav_path,
            model_size=settings.whisper_model,
            language=language,
            sample_rate=sample_rate,
            progress=report,
            cancel_event=cancel_event,
        )
        check_cancelled(cancel_event)  # type: ignore[arg-type]

    report(88, "Matching profanity lexicon (audio)…")
    whisper_suggestions = detect_suggestions(
        words,
        stream_index=stream_index,
        settings=settings,
        track_language=language,
        duration_seconds=duration,
        timing_source="audio",
    )

    subtitle_suggestions: list[AiSuggestion] = []
    sub_words: list[Any] = []
    sub_index: int | None = None
    if ocr_produced:
        report(90, "Loading subtitles…")
        sub_words = words_from_cues(ocr_produced, sample_rate=sample_rate)
        sub_index = ocr_stream_index
    elif settings.use_subtitles and (subtitle_streams or project_subtitle_cues):
        report(90, "Loading subtitles…")
        sub_words, sub_index = load_subtitle_words(
            source_path,
            subtitle_streams,
            preferred_stream_index=settings.subtitle_stream_index,
            audio_language=language_raw,
            sample_rate=sample_rate,
            log=logger,
            project_cues=project_subtitle_cues,
        )
    if sub_words:
        label = f"subtitles #{sub_index}" if sub_index is not None else "project subtitles"
        emit(f"Matching profanity lexicon ({label})…")
        subtitle_suggestions = detect_suggestions(
            sub_words,
            stream_index=stream_index,
            settings=settings,
            track_language=language,
            duration_seconds=duration,
            timing_source="subtitle",
        )

    if subtitle_suggestions:
        suggestions = merge_cross_source(
            whisper_suggestions,
            subtitle_suggestions,
            slop_ms=settings.cross_source_merge_slop_ms,
        )
    else:
        suggestions = whisper_suggestions

    emit(f"Found {len(suggestions)} suggestion(s)")
    report(100, "Detection complete")
    return DetectionResult(
        suggestions=suggestions,
        whisper_words=tuple(words),
        ocr_cues=tuple(
            {"start": str(cue.start), "end": str(cue.end), "text": cue.text} for cue in ocr_produced
        ),
        ocr_stream_index=ocr_stream_index if ocr_produced else None,
        ocr_error=ocr_error,
    )


def _should_ocr_bitmap(
    use_subtitles: bool,
    subtitle_streams: list[dict[str, Any]],
    *,
    project_cues: list[dict[str, Any]] | None,
    preferred_text_index: int | None,
    preferred_bitmap_index: int | None,
    audio_language: str | None,
) -> bool:
    """Decode bitmap cues only when no text track and no saved cues exist."""
    if not use_subtitles or project_cues:
        return False
    if (
        select_subtitle_stream_index(
            subtitle_streams,
            preferred_index=preferred_text_index,
            audio_language=audio_language,
        )
        is not None
    ):
        return False
    return (
        select_bitmap_subtitle_stream_index(
            subtitle_streams,
            preferred_index=preferred_bitmap_index,
            audio_language=audio_language,
        )
        is not None
    )
