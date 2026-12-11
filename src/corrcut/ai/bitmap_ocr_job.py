"""OCR bitmap subtitles in a process that has not loaded faster-whisper.

PaddlePaddle and ctranslate2 ship conflicting OpenMP/MKL DLLs on Windows.
Generate Suggestions transcribes in one process and decodes PGS/DVD bitmaps
in another.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

from corrcut.ai.job_log import visible_job_log_line
from corrcut.ai.subtitles import SubtitleCue
from corrcut.engine.hidden_process import no_window_kwargs
from corrcut.engine.jobs.cancel import JobCancelled


def ocr_bitmap_stream(
    source_path: Path,
    subtitle_streams: list[dict[str, Any]],
    *,
    preferred_stream_index: int | None,
    audio_language: str | None,
    language_hint: str | None,
    python: str | None = None,
    cancel_event: object | None = None,
    progress: Callable[[int, str], None] | None = None,
    log: Callable[[str], None] | None = None,
) -> tuple[list[SubtitleCue], int]:
    """OCR one bitmap subtitle stream. Returns (cues, stream_index)."""
    if getattr(sys, "frozen", False):
        return _ocr_in_process(
            source_path,
            subtitle_streams,
            preferred_stream_index=preferred_stream_index,
            audio_language=audio_language,
            language_hint=language_hint,
            cancel_event=cancel_event,
            progress=progress,
        )

    interpreter = python or sys.executable
    env = os.environ.copy()
    ccache_rule = "ignore:No ccache found"
    existing_warnings = env.get("PYTHONWARNINGS")
    env["PYTHONWARNINGS"] = (
        f"{existing_warnings},{ccache_rule}" if existing_warnings else ccache_rule
    )
    payload: dict[str, Any] = {
        "mode": "bitmap_ocr",
        "source_path": str(source_path),
        "subtitle_streams": subtitle_streams,
        "bitmap_stream_index": preferred_stream_index,
        "audio_language": audio_language,
        "language_hint": language_hint,
    }
    data = _spawn_ocr_worker(
        interpreter,
        payload,
        env=env,
        cancel_event=cancel_event,
        progress=progress,
        log=log,
    )
    cues = [
        SubtitleCue(
            start=Fraction(str(row["start"])),
            end=Fraction(str(row["end"])),
            text=str(row.get("text", "")).strip(),
        )
        for row in data.get("cues") or []
        if isinstance(row, dict) and str(row.get("text", "")).strip()
    ]
    if not cues:
        raise RuntimeError("Bitmap subtitle OCR returned no cues")
    return cues, int(data["stream_index"])


def _ocr_in_process(
    source_path: Path,
    subtitle_streams: list[dict[str, Any]],
    *,
    preferred_stream_index: int | None,
    audio_language: str | None,
    language_hint: str | None,
    cancel_event: object | None,
    progress: Callable[[int, str], None] | None,
) -> tuple[list[SubtitleCue], int]:
    from corrcut.engine.subtitles.bitmap_ocr import convert_bitmap_stream_to_cues

    return convert_bitmap_stream_to_cues(
        source_path,
        subtitle_streams,
        preferred_stream_index=preferred_stream_index,
        audio_language=audio_language,
        language_hint=language_hint,
        progress=progress,
        cancel_event=cancel_event,
    )


def _spawn_ocr_worker(
    python: str,
    payload: dict[str, Any],
    *,
    env: dict[str, str],
    cancel_event: object | None,
    progress: Callable[[int, str], None] | None,
    log: Callable[[str], None] | None,
) -> dict[str, Any]:
    proc = subprocess.Popen(  # type: ignore[call-overload]
        [python, "-m", "corrcut.ai.worker"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=env,
        **no_window_kwargs(),
    )
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(payload))
    proc.stdin.close()

    lines: list[str] = []
    assert proc.stdout is not None
    for line in proc.stdout:
        if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
            _kill_process_tree(proc.pid)
            proc.wait(timeout=5)
            raise JobCancelled()
        stripped = line.rstrip()
        if not stripped or stripped.startswith("RESULT "):
            if stripped:
                lines.append(stripped)
            continue
        lines.append(stripped)
        if stripped.startswith("PROGRESS "):
            try:
                _, pct_s, msg = stripped.split(" ", 2)
                if progress is not None:
                    progress(int(pct_s), msg)
            except ValueError:
                visible = visible_job_log_line(stripped)
                if log is not None and visible is not None:
                    log(visible)
            continue
        visible = visible_job_log_line(stripped)
        if log is not None and visible is not None:
            log(visible)

    code = proc.wait()
    if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
        raise JobCancelled()
    if code != 0:
        detail = lines[-1] if lines else f"Bitmap OCR worker exit {code}"
        if detail.startswith("RESULT "):
            detail = f"Bitmap OCR worker exit {code}"
        raise RuntimeError(detail)

    result_line = next((ln for ln in reversed(lines) if ln.startswith("RESULT ")), None)
    if result_line is None:
        raise RuntimeError("Bitmap OCR worker returned no RESULT line")
    data = json.loads(result_line[len("RESULT ") :])
    if not isinstance(data, dict):
        raise RuntimeError("Bitmap OCR worker returned invalid JSON")
    return data


def _kill_process_tree(pid: int) -> None:
    if pid <= 0:
        return
    if sys.platform == "win32":
        subprocess.run(  # type: ignore[call-overload]
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            **no_window_kwargs(),
        )
        return
    try:
        os.kill(pid, 15)
    except OSError:
        return
