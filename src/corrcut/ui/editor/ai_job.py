"""AI profanity detection job coordination."""

from __future__ import annotations

import logging

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox
from shiboken6 import isValid

from corrcut.ai.detection_result import DetectionResult
from corrcut.ai.picture_detect import picture_install_hint, picture_runtime_available
from corrcut.ai.picture_replay import clear_reusable_picture_scan
from corrcut.ai.pipeline import (
    merge_picture_suggestions,
    merge_suggestions_for_track,
    run_detection,
    run_picture_detection,
)
from corrcut.ai.transcribe import is_whisper_available, whisper_install_hint
from corrcut.config import env_value
from corrcut.domain.ai_suggestion import DetectionSettings
from corrcut.domain.project import Project
from corrcut.engine.subtitles.ingest import ingest_ocr_subtitles, ingest_whisper_subtitles
from corrcut.engine.subtitles.service import store_whisper_cache
from corrcut.engine.toolchain import check_toolchain
from corrcut.io.project_store import save_project

logger = logging.getLogger(__name__)


class EditorAiMixin:
    _ai_job_project: Project | None
    _ai_job_kind: str
    _quit_in_progress: bool

    def _generate_suggestions_from_menu(self) -> None:
        self._generate_suggestions(self._suggestions_panel.detection_settings())

    def _scan_picture_from_menu(self) -> None:
        self._scan_picture(self._suggestions_panel.detection_settings())

    def _clear_picture_scan_cache(self, target: str) -> str:
        """Clear the project scan, the disk scan, or both, then keep the project file."""
        project = self._project
        if project is None or project.source is None:
            return "Open media before clearing the picture scan cache."
        message, project_changed = clear_reusable_picture_scan(
            project,
            self._paths.cache_dir,
            target,
        )
        if project_changed:
            self._notify_project_modified()
            self._save_after_detection(project)
            if project.project_path is None:
                message = f"{message} Save the project to keep this."
        return message

    def _scan_picture(self, settings: object) -> None:
        """Queue the scan until the mouse message has left the button.

        A zero-timer is still drained before Windows returns from the click.
        Showing the banner or disabling the pill then destroys that button's
        native window on a scaled monitor, and the process exits with no
        traceback. A real timer is a later message, so the window is idle.
        """
        self._queued_picture_settings = settings
        QTimer.singleShot(50, self._start_queued_picture_scan)

    def _start_queued_picture_scan(self) -> None:
        settings = getattr(self, "_queued_picture_settings", None)
        self._queued_picture_settings = None
        if not isValid(self):
            return
        if settings is None:
            return
        self._start_picture_scan(settings)

    def _start_picture_scan(self, settings: object) -> None:
        started = False
        try:
            started = self._start_picture_scan_now(settings)
        finally:
            if not started:
                self._release_prep_after_user_job()

    def _start_picture_scan_now(self, settings: object) -> bool:
        if self._project is None or self._project.source is None:
            QMessageBox.information(self, "AI", "Open media before scanning the picture.")
            return False
        if not self._project.source.path.is_file():
            QMessageBox.information(
                self,
                "AI",
                "Media file is missing. Use File → Relink media…",
            )
            return False
        if self._ai_job_runner.is_busy:
            QMessageBox.information(self, "AI", "Wait for the current AI job to finish.")
            return False
        if not isinstance(settings, DetectionSettings):
            settings = self._suggestions_panel.detection_settings()
        if env_value("AI_PYTHON") is None and not picture_runtime_available():
            QMessageBox.warning(self, "AI not available", picture_install_hint())
            return False
        toolchain = check_toolchain()
        ffmpeg_ok = any(t.name == "ffmpeg" and t.ok for t in toolchain.tools)
        if not ffmpeg_ok:
            QMessageBox.warning(self, "AI", "ffmpeg is required to sample video frames.")
            return False

        project = self._project
        cancel = self._ai_job_runner.cancel_event
        heading = "Scanning picture"
        self._ai_job_kind = "picture"
        self._ai_job_project = project
        self._present_ai_job(heading)

        def _run() -> DetectionResult:
            return run_picture_detection(
                project,
                settings,
                cache_dir=self._paths.cache_dir,
                cancel_event=cancel,
                log=self._emit_ai_job_log,
                progress=self._emit_ai_job_progress,
            )

        if not self._ai_job_runner.run_callable("Picture scan", _run):
            self._ai_job_project = None
            self._ai_job_kind = "language"
            self._suggestions_panel.hide_job_banner()
            self._suggestions_panel.set_busy(False)
            self._status.showMessage("Could not start picture scan", 4000)
            QMessageBox.information(self, "AI", "Could not start picture scan.")
            return False
        return True

    def _generate_suggestions(self, settings: object) -> None:
        if self._project is None or self._project.source is None:
            QMessageBox.information(self, "AI", "Open media before running detection.")
            return
        if not self._project.source.path.is_file():
            QMessageBox.information(
                self,
                "AI",
                "Media file is missing. Use File → Relink media…",
            )
            return
        if self._project.selected_track() is None:
            QMessageBox.information(self, "AI", "Select an audio track to analyze.")
            return
        if self._ai_job_runner.is_busy:
            QMessageBox.information(self, "AI", "Wait for the current AI job to finish.")
            return
        if not isinstance(settings, DetectionSettings):
            settings = self._suggestions_panel.detection_settings()

        if env_value("AI_PYTHON") is None and not is_whisper_available():
            QMessageBox.warning(
                self,
                "AI not available",
                f"faster-whisper is not installed.\n\n{whisper_install_hint()}\n\n"
                "Or set CORRCUT_AI_PYTHON to a separate venv Python.",
            )
            return

        toolchain = check_toolchain()
        ffmpeg_ok = any(t.name == "ffmpeg" and t.ok for t in toolchain.tools)
        if not ffmpeg_ok:
            QMessageBox.warning(
                self, "AI", "ffmpeg is required to extract audio for transcription."
            )
            return

        project = self._project
        track = project.selected_track()
        assert track is not None
        cancel = self._ai_job_runner.cancel_event
        heading = f"Analyzing stream #{track.stream_index} ({track.codec})"
        self._ai_job_kind = "language"
        self._ai_job_project = project
        self._hold_prep_for_user_job()
        self._present_ai_job(heading)

        def _run() -> DetectionResult:
            return run_detection(
                project,
                settings,
                cache_dir=self._paths.cache_dir,
                cancel_event=cancel,
                log=self._emit_ai_job_log,
                progress=self._emit_ai_job_progress,
            )

        if not self._ai_job_runner.run_callable("AI detection", _run):
            self._ai_job_project = None
            self._release_prep_after_user_job()
            self._suggestions_panel.hide_job_banner()
            self._suggestions_panel.set_busy(False)
            self._status.showMessage("Could not start detection job", 4000)
            QMessageBox.information(self, "AI", "Could not start detection job.")

    def _on_suggestions_job_cancel(self) -> None:
        self._suggestions_panel.mark_job_cancelling()
        self._ai_job_runner.cancel_active()
        self._status.showMessage("Cancelling AI detection…", 0)

    def _on_ai_job_log(self, message: str) -> None:
        self._suggestions_panel.note_job_detail(message)

    def _on_ai_job_progress(self, percent: int, message: str) -> None:
        self._suggestions_panel.set_job_progress(percent, message)
        detail = message.strip() or "AI detection"
        self._status.showMessage(f"{percent}% {detail}", 0)

    def _release_ai_job(self) -> Project | None:
        project = getattr(self, "_ai_job_project", None)
        self._ai_job_project = None
        self._suggestions_panel.hide_job_banner()
        if project is None or self._project is not project:
            return None
        return project

    def _on_ai_job_result(self, result: object) -> None:
        if self._quit_in_progress:
            self._release_ai_job()
            return
        project = self._release_ai_job()
        if project is None or not isinstance(result, DetectionResult):
            return
        kind = getattr(self, "_ai_job_kind", "language")
        suggestions = list(result.suggestions)
        if kind == "picture":
            if result.picture_scan is not None:
                project.picture_scan = result.picture_scan
            before_suggestions = list(project.ai_suggestions)
            merge_picture_suggestions(project, suggestions)
            after_suggestions = list(project.ai_suggestions)
            self._refresh_suggestions_panel()
            self._suggestions_dock.raise_()
            self._notify_project_modified()
            if before_suggestions != after_suggestions:
                self._push_undo(
                    "Picture scan",
                    undo=lambda: self._restore_ai_suggestions(before_suggestions),
                    redo=lambda: self._restore_ai_suggestions(after_suggestions),
                )
            if result.picture_scan_reused:
                message = f"Picture scan reused saved results ({len(suggestions)} suggestion(s))"
            else:
                message = f"Picture scan found {len(suggestions)} suggestion(s)"
            self._status.showMessage(message, 6000)
            self._save_after_detection(project)
            return
        track = project.selected_track()
        if track is None:
            return
        if result.whisper_words:
            store_whisper_cache(
                project,
                stream_index=track.stream_index,
                model=self._suggestions_panel.detection_settings().whisper_model,
                words=result.whisper_words,
            )
            if ingest_whisper_subtitles(project):
                self._refresh_subtitle_ui()
        if result.ocr_cues:
            from fractions import Fraction

            from corrcut.ai.subtitles import SubtitleCue as OcrCue

            ocr_rows = [
                OcrCue(
                    start=Fraction(str(row["start"])),
                    end=Fraction(str(row["end"])),
                    text=str(row.get("text", "")).strip(),
                )
                for row in result.ocr_cues
                if str(row.get("text", "")).strip()
            ]
            if ocr_rows and ingest_ocr_subtitles(project, ocr_rows):
                if result.ocr_stream_index is not None:
                    project.subtitle_settings.bitmap_stream_index = result.ocr_stream_index
                self._refresh_subtitle_ui()
        suggestions = list(result.suggestions)
        slop = self._suggestions_panel.detection_settings().cross_source_merge_slop_ms
        before_suggestions = list(project.ai_suggestions)
        merge_suggestions_for_track(project, suggestions, track.stream_index, merge_slop_ms=slop)
        after_suggestions = list(project.ai_suggestions)
        self._refresh_suggestions_panel()
        self._suggestions_dock.raise_()
        self._notify_project_modified()
        if before_suggestions != after_suggestions:
            self._push_undo(
                "AI detection",
                undo=lambda: self._restore_ai_suggestions(before_suggestions),
                redo=lambda: self._restore_ai_suggestions(after_suggestions),
            )
        self._status.showMessage(f"AI found {len(suggestions)} suggestion(s)", 6000)
        self._save_after_detection(project)
        if result.ocr_error:
            QMessageBox.warning(
                self,
                "Bitmap subtitles",
                "Generate suggestions could not convert bitmap subtitles, "
                "so this pass used audio only.\n\n"
                f"{result.ocr_error}",
            )

    def _save_after_detection(self, project: Project) -> None:
        if project.project_path is None:
            return
        try:
            save_project(project, project.project_path)
            self._mark_project_saved()
        except OSError as exc:
            logger.warning("Could not save project after AI detection: %s", exc)

    def _on_ai_job_failed(self, message: str) -> None:
        if self._release_ai_job() is None:
            return
        QMessageBox.warning(self, "AI detection failed", message)

    def _on_ai_job_cancelled(self) -> None:
        if self._release_ai_job() is None:
            return
        self._status.showMessage("AI detection cancelled", 4000)

    def _present_ai_job(self, heading: str) -> None:
        """Show the banner after the click that started the job has finished.

        Disabling the scan button, or resizing the dock, inside that click
        destroys the button window on a scaled monitor. Qt then raises
        "Signal source has been deleted" and the process exits.
        """
        QTimer.singleShot(0, lambda heading=heading: self._present_ai_job_now(heading))

    def _present_ai_job_now(self, heading: str) -> None:
        if not isValid(self):
            return
        self._suggestions_panel.show_job_banner(heading)
        self._status.showMessage(heading, 0)

    def _emit_ai_job_log(self, message: str) -> None:
        runner = getattr(self, "_ai_job_runner", None)
        if runner is None or not isValid(runner):
            return
        runner.job_log.emit(message)

    def _emit_ai_job_progress(self, percent: int, message: str) -> None:
        runner = getattr(self, "_ai_job_runner", None)
        if runner is None or not isValid(runner):
            return
        runner.job_progress.emit(percent, message)

    def _on_ai_job_busy(self, busy: bool) -> None:
        generation = getattr(self, "_ai_busy_generation", 0) + 1
        self._ai_busy_generation = generation
        QTimer.singleShot(
            0,
            lambda generation=generation, busy=busy: self._apply_ai_job_busy(generation, busy),
        )

    def _apply_ai_job_busy(self, generation: int, busy: bool) -> None:
        if generation != getattr(self, "_ai_busy_generation", 0) or not isValid(self):
            return
        self._suggestions_panel.set_busy(busy)
        if not busy:
            self._suggestions_panel.hide_job_banner()
            self._release_prep_after_user_job()
