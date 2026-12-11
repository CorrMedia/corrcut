"""Subprocess entry point for optional separate AI venv (CORRCUT_AI_PYTHON)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from corrcut.engine.hidden_process import install_hidden_subprocess

install_hidden_subprocess()

from corrcut.ai.detection_result import DetectionResult  # noqa: E402
from corrcut.ai.run_detection_core import detect_from_media  # noqa: E402
from corrcut.domain.ai_suggestion import DetectionSettings  # noqa: E402
from corrcut.domain.dialogue_target import DialogueTargetStrategy  # noqa: E402


def _progress(pct: int, msg: str) -> None:
    print(f"PROGRESS {pct} {msg}", flush=True)


def _emit_result(result: DetectionResult) -> None:
    payload = {
        "suggestions": [s.to_json() for s in result.suggestions],
        "whisper_words": result.whisper_words_to_json(),
        "ocr_cues": list(result.ocr_cues),
        "ocr_stream_index": result.ocr_stream_index,
        "ocr_error": result.ocr_error,
        "picture_scan": (
            result.picture_scan.to_json() if result.picture_scan is not None else None
        ),
    }
    print("RESULT " + json.dumps(payload), flush=True)


def ocr_from_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Decode one bitmap subtitle stream. Used by Generate Suggestions."""
    from corrcut.engine.subtitles.bitmap_ocr import convert_bitmap_stream_to_cues

    streams = [row for row in data.get("subtitle_streams") or [] if isinstance(row, dict)]
    preferred = data.get("bitmap_stream_index")
    cues, stream_index = convert_bitmap_stream_to_cues(
        Path(str(data["source_path"])),
        streams,
        preferred_stream_index=int(preferred) if preferred is not None else None,
        audio_language=str(data["audio_language"]) if data.get("audio_language") else None,
        language_hint=str(data["language_hint"]) if data.get("language_hint") else None,
        progress=_progress,
    )
    return {
        "cues": [{"start": str(cue.start), "end": str(cue.end), "text": cue.text} for cue in cues],
        "stream_index": stream_index,
    }


def run_from_payload(data: dict[str, Any]) -> DetectionResult:
    if data.get("mode") == "picture":
        from corrcut.ai.picture_detect import detect_picture

        settings = DetectionSettings.from_json(dict(data.get("settings", {})))
        duration = data.get("duration_seconds")
        fingerprint = data.get("fingerprint")
        return detect_picture(
            Path(str(data["source_path"])),
            settings,
            stream_index=int(data.get("stream_index") or 0),
            cache_dir=Path(str(data["cache_dir"])) if data.get("cache_dir") else None,
            duration_seconds=float(duration) if duration is not None else None,
            fingerprint=dict(fingerprint) if isinstance(fingerprint, dict) else None,
            progress=_progress,
            on_ffmpeg_pid=lambda pid: print(f"FFMPEG {pid}", flush=True),
        )

    settings = DetectionSettings.from_json(dict(data.get("settings", {})))
    track = dict(data.get("track", {}))
    source = Path(str(data["source_path"]))
    stream_index = int(track.get("stream_index", data.get("stream_index", 0)))
    strategy = DialogueTargetStrategy(str(track.get("dialogue_target_strategy", "full_mix")))
    layout = track.get("channel_layout")
    sample_rate = int(track["sample_rate"]) if track.get("sample_rate") else 16000
    language_raw = str(track["language"]) if track.get("language") else None
    duration = data.get("duration_seconds")
    duration_f = float(duration) if duration is not None else None
    subtitle_streams = list(data.get("subtitle_streams") or [])
    project_cues = data.get("project_subtitle_cues")
    project_subtitle_cues = (
        list(project_cues) if isinstance(project_cues, list) and project_cues else None
    )
    bitmap_index = data.get("bitmap_stream_index")

    return detect_from_media(
        source,
        stream_index=stream_index,
        dialogue_target_strategy=strategy,
        channel_layout=str(layout) if layout else None,
        sample_rate=sample_rate,
        language_raw=language_raw,
        subtitle_streams=subtitle_streams,
        duration_seconds=duration_f,
        settings=settings,
        progress=_progress,
        log=lambda line: print(line, flush=True),
        project_subtitle_cues=project_subtitle_cues,
        bitmap_stream_index=int(bitmap_index) if bitmap_index is not None else None,
        ocr_python=str(data["ocr_python"]) if data.get("ocr_python") else None,
    )


def main() -> int:
    raw = sys.stdin.read()
    if not raw.strip():
        print("RESULT " + json.dumps({"suggestions": []}), flush=True)
        return 0
    data = json.loads(raw)
    if data.get("mode") == "bitmap_ocr":
        try:
            print("RESULT " + json.dumps(ocr_from_payload(data)), flush=True)
        except Exception as exc:
            print(str(exc), flush=True)
            return 1
        return 0
    suggestions = run_from_payload(data)
    _emit_result(suggestions)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
