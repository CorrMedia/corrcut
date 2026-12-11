"""Picture scans are reused when the file, sample rate, and models are unchanged."""

from pathlib import Path

import pytest

from corrcut.ai.detection_result import DetectionResult
from corrcut.ai.picture_replay import (
    clear_reusable_picture_scan,
    reusable_picture_scan,
    suggestions_from_picture_scan,
)
from corrcut.ai.pipeline import run_picture_detection
from corrcut.domain.ai_suggestion import DetectionSettings
from corrcut.domain.picture_scan import (
    PictureScanCache,
    PictureScanDetection,
    PictureScanFrame,
)
from corrcut.domain.project import Project, SourceFileRecord
from corrcut.io.picture_cache import (
    delete_picture_scan_cache,
    load_picture_scan_cache,
    save_picture_scan_cache,
)

FP = {"size": 10, "head_sha256": "abc", "tail_sha256": "def"}
PICTURE_MODEL = {"name": "320n.onnx", "size": 99}
GORE_MODEL = {"name": "image-safety-classifier-m.onnx", "size": 77}


def _frame(
    time_s: float,
    score: float,
    *,
    gore_score: float | None = None,
) -> PictureScanFrame:
    return PictureScanFrame(
        time_s=time_s,
        width=100,
        height=100,
        detections=(PictureScanDetection("FEMALE_BREAST_EXPOSED", score, (10, 20, 30, 40)),),
        gore_score=gore_score,
    )


def _scan(
    *, fps: float = 2.0, gore_scanned: bool = True, frames: list[PictureScanFrame] | None = None
) -> PictureScanCache:
    return PictureScanCache(
        fingerprint=dict(FP),
        picture_fps=fps,
        gore_scanned=gore_scanned,
        picture_model=dict(PICTURE_MODEL),
        gore_model=dict(GORE_MODEL) if gore_scanned else None,
        frames=list(
            frames if frames is not None else [_frame(1.0, 0.8, gore_score=0.4), _frame(20.0, 0.36)]
        ),
    )


def _project(scan: PictureScanCache | None = None) -> Project:
    return Project(
        source=SourceFileRecord(
            path=Path("C:/media/movie.mkv"),
            fingerprint=dict(FP),
            probe={"duration_seconds": 120.0},
        ),
        picture_scan=scan,
        selected_audio_stream_index=0,
    )


def _patch_stamps(
    monkeypatch: pytest.MonkeyPatch,
    *,
    picture: dict[str, object] | None,
    gore: dict[str, object] | None,
) -> None:
    monkeypatch.setattr(
        "corrcut.ai.picture_detect.picture_model_stamp",
        lambda _cache_dir: picture,
    )
    monkeypatch.setattr(
        "corrcut.ai.picture_replay.gore_model_stamp",
        lambda _cache_dir: gore,
    )


def test_saved_scan_round_trip_keeps_an_empty_result() -> None:
    scan = _scan(frames=[])
    restored = PictureScanCache.from_json(scan.to_json())
    assert restored is not None
    assert restored.frames == []
    assert restored.gore_scanned is True
    assert restored.covers(
        FP,
        picture_fps=2.0,
        gore_enabled=True,
        picture_model=PICTURE_MODEL,
        gore_model=GORE_MODEL,
    )


def test_cover_requires_file_rate_gore_and_model() -> None:
    scan = _scan()
    assert scan.covers(
        FP,
        picture_fps=2.0,
        gore_enabled=True,
        picture_model=PICTURE_MODEL,
        gore_model=GORE_MODEL,
    )
    assert not scan.covers(
        {**FP, "size": 11},
        picture_fps=2.0,
        gore_enabled=True,
        picture_model=PICTURE_MODEL,
        gore_model=GORE_MODEL,
    )
    assert not scan.covers(
        FP,
        picture_fps=4.0,
        gore_enabled=True,
        picture_model=PICTURE_MODEL,
        gore_model=GORE_MODEL,
    )
    assert not scan.covers(
        FP,
        picture_fps=2.0,
        gore_enabled=True,
        picture_model={"name": "320n.onnx", "size": 100},
        gore_model=GORE_MODEL,
    )
    nudity_only = _scan(gore_scanned=False, frames=[_frame(1.0, 0.8)])
    assert nudity_only.covers(
        FP,
        picture_fps=2.0,
        gore_enabled=False,
        picture_model=PICTURE_MODEL,
        gore_model=None,
    )
    assert not nudity_only.covers(
        FP,
        picture_fps=2.0,
        gore_enabled=True,
        picture_model=PICTURE_MODEL,
        gore_model=GORE_MODEL,
    )


def test_replay_applies_thresholds_without_a_new_scan() -> None:
    scan = _scan()
    strict = suggestions_from_picture_scan(
        scan,
        DetectionSettings(picture_min_score=0.45, gore_min_score=0.50, gore_enabled=True),
        stream_index=0,
        duration_seconds=120.0,
    )
    assert [item.category for item in strict] == ["female_nudity"]
    relaxed = suggestions_from_picture_scan(
        scan,
        DetectionSettings(picture_min_score=0.20, gore_min_score=0.30, gore_enabled=True),
        stream_index=0,
        duration_seconds=120.0,
    )
    assert [item.category for item in relaxed] == ["female_nudity", "gore", "female_nudity"]
    assert relaxed[1].picture_action == ""
    assert relaxed[0].picture_action == "cover"


def _refuse_scan(*_args: object, **_kwargs: object) -> DetectionResult:
    raise AssertionError("scan ran")


def test_clear_removes_only_the_requested_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_stamps(monkeypatch, picture=PICTURE_MODEL, gore=GORE_MODEL)
    project = _project(_scan())
    save_picture_scan_cache(tmp_path, _scan())
    settings = DetectionSettings()

    message, changed = clear_reusable_picture_scan(project, tmp_path, "project")

    assert changed is True
    assert project.picture_scan is None
    assert "saved picture scan" in message
    assert load_picture_scan_cache(tmp_path, FP) is not None
    assert reusable_picture_scan(project, settings, tmp_path) is not None

    project.picture_scan = _scan()
    message, changed = clear_reusable_picture_scan(project, tmp_path, "disk")

    assert changed is False
    assert project.picture_scan is not None
    assert load_picture_scan_cache(tmp_path, FP) is None
    assert "disk cache" in message
    assert reusable_picture_scan(project, settings, tmp_path) is not None

    message, changed = clear_reusable_picture_scan(project, tmp_path, "all")

    assert changed is True
    assert project.picture_scan is None
    assert load_picture_scan_cache(tmp_path, FP) is None
    assert delete_picture_scan_cache(tmp_path, FP) is False
    assert reusable_picture_scan(project, settings, tmp_path) is None
    assert "saved picture scan and its disk cache" in message


def test_run_reuses_project_scan(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_stamps(monkeypatch, picture=PICTURE_MODEL, gore=GORE_MODEL)
    monkeypatch.setattr("corrcut.ai.pipeline._spawn_ai_worker", _refuse_scan)
    messages: list[str] = []
    result = run_picture_detection(
        _project(_scan()),
        DetectionSettings(),
        cache_dir=tmp_path,
        log=messages.append,
    )
    assert result.picture_scan_reused is True
    assert len(result.suggestions) == 1
    assert messages == ["Using saved picture scan"]
    assert load_picture_scan_cache(tmp_path, FP) is not None


def test_run_reuses_disk_scan_for_a_new_project(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_stamps(monkeypatch, picture=PICTURE_MODEL, gore=GORE_MODEL)
    save_picture_scan_cache(tmp_path, _scan(frames=[]))
    monkeypatch.setattr("corrcut.ai.pipeline._spawn_ai_worker", _refuse_scan)
    result = run_picture_detection(
        _project(None),
        DetectionSettings(),
        cache_dir=tmp_path,
    )
    assert result.picture_scan_reused is True
    assert result.suggestions == []
    assert result.picture_scan is not None
    assert result.picture_scan.frames == []


def test_run_scans_when_the_saved_rate_is_lower(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_stamps(monkeypatch, picture=PICTURE_MODEL, gore=GORE_MODEL)
    fresh = _scan(fps=4.0, frames=[])
    calls: list[str] = []

    def _spawn(*_args: object, **_kwargs: object) -> DetectionResult:
        calls.append("scan")
        return DetectionResult(suggestions=[], picture_scan=fresh)

    monkeypatch.setattr("corrcut.ai.pipeline._spawn_ai_worker", _spawn)
    result = run_picture_detection(
        _project(_scan(fps=2.0)),
        DetectionSettings(picture_fps=4.0),
        cache_dir=tmp_path,
    )
    assert calls == ["scan"]
    assert result.picture_scan_reused is False
    stored = load_picture_scan_cache(tmp_path, FP)
    assert stored is not None
    assert stored.picture_fps == 4.0
