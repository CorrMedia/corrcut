"""Scene-cut detection keeps running unless a Whisper or subtitle job holds it."""

from pathlib import Path

from corrcut.domain.project import Project, SourceFileRecord
from corrcut.ui.editor.scene_cuts import EditorSceneCutsMixin


class _Runner:
    def __init__(self, *, busy: bool = False) -> None:
        self.is_busy = busy
        self.cancelled = False

    def cancel_active(self) -> None:
        self.cancelled = True
        self.is_busy = False


class _Timeline:
    def set_scene_cut_times(self, _times: object) -> None:
        return


class _Host(EditorSceneCutsMixin):
    def __init__(self, media: Path) -> None:
        self._project = Project(
            source=SourceFileRecord(
                path=media,
                fingerprint={"size": 1},
                probe={"video_streams": [{"codec": "h264"}]},
            )
        )
        self._timeline = _Timeline()
        self._waveform_gate_open_for_scene_cuts = True
        self._prep_held_for_user_job = False
        self._scene_cuts_resume_after_user_job = False
        self._scene_cut_generation = 0
        self._scene_cut_job_runner = _Runner()
        self._subtitle_job_runner = _Runner()
        self._ai_job_runner = _Runner()
        self.started = False
        self.scheduled: object = None

    def _notify_project_modified(self) -> None:
        return

    def _start_scene_cut_job(self) -> None:
        self.started = True

    def _schedule_deferred(self, _delay_ms: int, callback: object) -> None:
        self.scheduled = callback


def test_scene_cuts_start_without_a_picture_scan_hold(tmp_path: Path) -> None:
    media = tmp_path / "clip.mkv"
    media.write_bytes(b"x")
    host = _Host(media)

    host._ensure_scene_cuts()

    assert host.started is True
    assert host._scene_cut_job_runner.cancelled is False


def test_whisper_hold_still_cancels_scene_cuts_and_resumes(tmp_path: Path) -> None:
    media = tmp_path / "clip.mkv"
    media.write_bytes(b"x")
    host = _Host(media)
    host._scene_cut_job_runner.is_busy = True

    host._hold_prep_for_user_job()

    assert host._scene_cut_job_runner.cancelled is True
    assert host._prep_held_for_user_job is True

    host._release_prep_after_user_job()

    assert host._prep_held_for_user_job is False
    assert host.scheduled == host._ensure_scene_cuts
