"""Tests for the standalone video-compare script."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "compare_videos.py"


def _load():
    spec = importlib.util.spec_from_file_location("compare_videos", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses look up the module in sys.modules while the class is built.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cv = _load()


def _pattern(value: int, count: int, *, mark: int | None = None) -> np.ndarray:
    frames = np.full((count, 32, 32), value, np.uint8)
    frames[:, 2:14, 2:14] = (value * 3 + 40) % 256
    frames[:, 18:30, 16:30] = (255 - value) % 256
    if mark is not None:
        frames[:, 6:26, 6:26] = np.uint8(mark)
    return frames


def _bands(count: int, which: int) -> np.ndarray:
    bands = np.full((count, cv.N_BANDS), 0.02, np.float32)
    bands[:, which] = 0.9
    bands /= bands.sum(axis=1, keepdims=True)
    return bands


def _diff(
    original: np.ndarray,
    modified: np.ndarray,
    original_rms: np.ndarray | None = None,
    modified_rms: np.ndarray | None = None,
    original_bands: np.ndarray | None = None,
    modified_bands: np.ndarray | None = None,
    *,
    hop: float = 0.25,
    has_audio: bool = True,
):
    rate = int(cv.FEATURE_RATE)
    if original_rms is None:
        original_rms = np.full(int(len(original) / 4 * rate), 0.2, np.float32)
    if modified_rms is None:
        modified_rms = np.full(int(round(len(modified) / 4 * rate)), 0.2, np.float32)
    if original_bands is None:
        original_bands = _bands(len(original_rms), 2)
    if modified_bands is None:
        modified_bands = _bands(len(modified_rms), 2)
    return cv.diff_features(
        original,
        modified,
        original_rms,
        modified_rms,
        original_bands,
        modified_bands,
        fps=4.0,
        hop=hop,
        min_duration=0.4,
        has_audio=has_audio,
    )


def _dump(result: object) -> str:
    lines = list(getattr(result, "notes", []))
    for change in result.changes:  # type: ignore[attr-defined]
        lines.append(
            f"{change.kind} picture={change.picture} audio={change.audio} "
            f"original={change.original_start}-{change.original_end} "
            f"modified={change.modified_start}-{change.modified_end} "
            f"original_at={change.original_at} modified_at={change.modified_at}"
        )
    return "\n".join(lines)


def test_best_cut_finds_a_deleted_section() -> None:
    rng = np.random.default_rng(1)
    longer = rng.normal(size=100)
    shorter = np.concatenate([longer[:40], longer[55:]])
    cut = cv.best_cut_bins(longer, shorter)
    assert cut is not None
    assert abs(cut - 40) <= 2


def test_best_cut_leaves_a_true_tail_gap_alone() -> None:
    rng = np.random.default_rng(2)
    signal = rng.normal(size=80)
    longer = np.concatenate([signal, rng.normal(size=20)])
    assert cv.best_cut_bins(longer, signal) is None


def test_best_cut_ignores_a_flat_signal() -> None:
    longer = np.ones(100)
    shorter = np.ones(80)
    assert cv.best_cut_bins(longer, shorter) is None


def test_reencode_noise_and_a_small_pitch_wobble_are_not_edits() -> None:
    frames = _pattern(40, 32)
    rng = np.random.default_rng(5)
    wobble = rng.integers(-8, 9, frames.shape, dtype=np.int16)
    modified = np.clip(frames.astype(np.int16) + wobble, 0, 255).astype(np.uint8)
    rms = np.full(80, 0.2, np.float32)
    centroid = np.full(80, 800.0, np.float32)
    other = centroid * (1.0 + 0.1 * np.sin(np.linspace(0, 20, 80))).astype(np.float32)
    result = cv.diff_features(
        frames,
        modified,
        rms,
        rms.copy(),
        _bands(80, 2),
        _bands(80, 2),
        fps=4.0,
        hop=0.25,
        min_duration=1.5,
        has_audio=True,
        original_centroid=centroid,
        modified_centroid=other,
    )
    assert result.changes == [], _dump(result)


def test_a_steady_pitch_shift_is_one_note_not_a_list_of_edits() -> None:
    frames = _pattern(40, 80)
    rms = np.full(200, 0.2, np.float32)
    centroid = np.full(200, 800.0, np.float32)
    shifted = np.full(200, 1000.0, np.float32)
    result = cv.diff_features(
        frames,
        frames.copy(),
        rms,
        rms.copy(),
        _bands(200, 2),
        _bands(200, 2),
        fps=4.0,
        hop=0.25,
        min_duration=0.4,
        has_audio=True,
        original_centroid=centroid,
        modified_centroid=shifted,
    )
    assert result.changes == [], _dump(result)


def test_short_add_and_remove_that_cancel_are_dropped() -> None:
    added = cv.Change(
        kind="added",
        picture=True,
        audio=True,
        modified_start=100.0,
        modified_end=101.0,
        original_at=100.0,
    )
    removed = cv.Change(
        kind="removed",
        picture=True,
        audio=True,
        original_start=102.0,
        original_end=103.0,
        modified_at=101.0,
    )
    kept = cv.Change(
        kind="removed",
        picture=True,
        audio=True,
        original_start=200.0,
        original_end=208.0,
        modified_at=198.0,
    )
    result = cv._suppress_alignment_jitter([added, removed, kept])
    assert result == [kept]


def test_identical_media_has_no_changes() -> None:
    frames = _pattern(40, 16)
    rms = np.linspace(0.05, 0.4, 40).astype(np.float32)
    result = _diff(frames, frames.copy(), rms, rms.copy(), _bands(40, 1), _bands(40, 1))
    assert result.changes == [], _dump(result)


def test_an_added_opening_is_not_a_removed_scene() -> None:
    original = _pattern(30, 16)
    modified = np.concatenate([_pattern(200, 4), original])
    result = _diff(original, modified)
    assert result.changes == [], _dump(result)


def test_removed_distinct_shot_keeps_its_place() -> None:
    original = np.concatenate([_pattern(20, 8), _pattern(180, 8), _pattern(90, 8)])
    modified = np.concatenate([_pattern(20, 8), _pattern(90, 8)])
    result = _diff(original, modified)
    removed = [c for c in result.changes if c.kind == "removed"]
    assert len(removed) == 1, _dump(result)
    assert removed[0].original_start == pytest.approx(2.0, abs=0.6)
    assert removed[0].original_end == pytest.approx(4.0, abs=0.6)
    assert removed[0].modified_at == pytest.approx(2.0, abs=0.6)


def test_a_shorter_identical_shot_is_not_a_picture_edit() -> None:
    frames = _pattern(70, 32)
    shorter = frames[:24]
    result = _diff(frames, shorter)
    assert result.changes == [], _dump(result)


def test_muted_stretch_is_reported_and_a_different_tone_is_not() -> None:
    frames = _pattern(50, 24)
    rms = np.full(60, 0.25, np.float32)
    bands = _bands(60, 1)
    other = bands.copy()
    other[20:35] = _bands(15, 5)
    swapped = _diff(frames, frames.copy(), rms, rms.copy(), bands, other)
    assert swapped.changes == [], _dump(swapped)
    muted = rms.copy()
    muted[20:35] = 0.0
    result = _diff(frames, frames.copy(), rms, muted, bands, bands)
    audio = [c for c in result.changes if c.audio and not c.picture]
    assert len(audio) == 1, _dump(result)
    assert audio[0].original_start == pytest.approx(2.0, abs=0.4)
    assert audio[0].original_end == pytest.approx(3.5, abs=0.4)


def test_a_one_second_picture_slip_is_not_an_edit() -> None:
    frames = np.zeros((24, 32, 32), np.uint8)
    for index in range(24):
        frames[index, :, index % 32] = 220
        frames[index, index % 32, :] = 40
    modified = np.roll(frames, 4, axis=0)
    hops = cv.build_hops(frames, 6.0, 4.0, 0.25)
    matches = [(index, index) for index in range(len(hops))]
    rows, note, _lags = cv._picture_bad_frames(frames, modified, hops, hops, matches, 4.0)
    assert note is not None
    assert not any(flag for _orig, _mod, flag in rows)

    modified = modified.copy()
    modified[10:14, :16, :] = 0
    modified[10:14, 16:, :] = 255
    rows, _note, _lags = cv._picture_bad_frames(frames, modified, hops, hops, matches, 4.0)
    assert any(flag for _orig, _mod, flag in rows)


def test_a_quieter_stretch_is_not_an_audio_edit() -> None:
    frames = _pattern(40, 40)
    rms = np.full(100, 0.3, np.float32)
    quieter = rms.copy()
    quieter[30:70] = 0.15
    bands = _bands(100, 2)
    result = _diff(frames, frames.copy(), rms, quieter, bands, bands)
    assert result.changes == [], _dump(result)


def test_overall_loudness_is_a_note_not_a_change() -> None:
    frames = _pattern(60, 16)
    rms = np.linspace(0.1, 0.3, 40).astype(np.float32)
    result = _diff(frames, frames.copy(), rms, rms * 5, _bands(40, 3), _bands(40, 3))
    assert result.changes == [], _dump(result)
    assert any("dB" in note for note in result.notes)


def test_constant_audio_delay_is_a_note_not_a_change() -> None:
    frames = _pattern(60, 32)
    rng = np.random.default_rng(4)
    rms = rng.random(80).astype(np.float32) * 0.5 + 0.1
    bands = _bands(80, 2)
    shift = 3
    delayed_rms = np.concatenate([np.full(shift, rms[0], np.float32), rms[:-shift]])
    delayed_bands = np.concatenate([np.repeat(bands[:1], shift, axis=0), bands[:-shift]])
    result = _diff(frames, frames.copy(), rms, delayed_rms, bands, delayed_bands)
    assert result.changes == [], _dump(result)


def test_local_picture_change_does_not_mark_the_audio() -> None:
    # Each hop is different so the alignment cannot slide past the edit.
    original = np.zeros((16, 32, 32), np.uint8)
    for index in range(16):
        original[index] = 30 + index
        column = 2 + index
        original[index, 4:28, column : column + 6] = 230
    modified = original.copy()
    modified[8:12, 0:16, :] = 0
    result = _diff(original, modified)
    assert result.changes == [], _dump(result)


def test_format_notes_lead_the_report_and_are_not_edits() -> None:
    original = cv.MediaInfo(
        path="original.mkv",
        duration=100.0,
        width=1920,
        height=1080,
        fps=23.976,
        audio_streams=1,
        audio_index=0,
        audio_channels=6,
        audio_rate=48000,
        audio_layout="5.1",
        has_audio=True,
    )
    modified = cv.MediaInfo(
        path="modified.mp4",
        duration=90.0,
        width=1280,
        height=720,
        fps=23.976,
        audio_streams=2,
        audio_index=0,
        audio_channels=2,
        audio_rate=44100,
        audio_layout="stereo",
        has_audio=True,
    )
    notes = cv.format_notes(original, modified)
    text = "\n".join(notes)
    assert "Resolution differs" in text
    assert "Audio format differs" in text
    assert "Duration differs" in text
    assert "mono" in text
    report = cv.format_report(
        original,
        modified,
        cv.DiffResult(
            changes=[
                cv.Change(
                    kind="removed",
                    picture=True,
                    audio=True,
                    original_start=12.0,
                    original_end=14.5,
                    modified_at=12.0,
                )
            ]
        ),
        format_notes_text=notes,
    )
    assert report.index("Not counted as edits") < report.index("Changes (1)")
    assert "Removed picture and audio" in report
    assert "1920x1080" in report
    assert "6 channels" in report


def test_choose_hop_shrinks_for_short_files() -> None:
    assert cv.choose_hop(30, 0) == 0.25
    assert cv.choose_hop(20 * 60, 0) == 0.5
    assert cv.choose_hop(2 * 60 * 60, 0) == 1.0
    assert cv.choose_hop(2 * 60 * 60, 0.5) == 0.5


def _ffmpeg() -> str:
    import shutil

    found = shutil.which("ffmpeg")
    if not found:
        pytest.skip("ffmpeg is not on PATH")
    return found


def _scene_filter(pattern: str) -> str:
    boxes = {
        "left": "drawbox=x=0:y=0:w=iw/2:h=ih:color=black:t=fill",
        "top": "drawbox=x=0:y=0:w=iw:h=ih/2:color=black:t=fill",
        "right": "drawbox=x=iw/2:y=0:w=iw/2:h=ih:color=black:t=fill",
        "bottom": "drawbox=x=0:y=ih/2:w=iw:h=ih/2:color=black:t=fill",
        "center": "drawbox=x=iw/3:y=ih/3:w=iw/3:h=ih/3:color=black:t=fill",
        "bottom-mark": (
            "drawbox=x=0:y=ih/2:w=iw:h=ih/2:color=black:t=fill,"
            "drawbox=x=iw*3/4:y=ih*3/4:w=iw/8:h=ih/8:color=white:t=fill"
        ),
    }
    return boxes[pattern]


def _write_clip(
    path: Path,
    scenes: list[tuple[float, str, int]],
    *,
    size: str,
    channels: int,
) -> None:
    cmd = [_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error"]
    for duration, pattern, freq in scenes:
        cmd.extend(
            [
                "-f",
                "lavfi",
                "-i",
                (
                    f"color=c=white:s={size}:r=24:d={duration},format=yuv420p,"
                    f"{_scene_filter(pattern)}"
                ),
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency={freq}:sample_rate=48000:duration={duration}",
            ]
        )
    labels = "".join(f"[{2 * i}:v][{2 * i + 1}:a]" for i in range(len(scenes)))
    if channels == 2:
        pan = "[a]pan=stereo|c0=c0|c1=c0[aout]"
    else:
        pan = "[a]aformat=channel_layouts=mono[aout]"
    cmd.extend(
        [
            "-filter_complex",
            f"{labels}concat=n={len(scenes)}:v=1:a=1[v][a];{pan}",
            "-map",
            "[v]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "18",
            "-c:a",
            "aac",
            "-ar",
            "48000",
            str(path),
        ]
    )
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0:
        detail = (proc.stderr or b"").decode("utf-8", "replace")
        raise AssertionError(detail)


def _covers_time(change: object, start: float, end: float) -> bool:
    span_start = change.original_start  # type: ignore[attr-defined]
    span_end = change.original_end  # type: ignore[attr-defined]
    if span_start is None or span_end is None:
        span_start = change.modified_start  # type: ignore[attr-defined]
        span_end = change.modified_end  # type: ignore[attr-defined]
    if span_start is None or span_end is None:
        return False
    return span_start < end and span_end > start


def _covers(change: object, start: float, end: float, *, side: str) -> bool:
    if side == "original":
        span_start = change.original_start  # type: ignore[attr-defined]
        span_end = change.original_end  # type: ignore[attr-defined]
    else:
        span_start = change.modified_start  # type: ignore[attr-defined]
        span_end = change.modified_end  # type: ignore[attr-defined]
    if span_start is None or span_end is None:
        return False
    return span_start < end - 0.25 and span_end > start + 0.25


def test_encoded_files_report_real_edits_and_ignore_format(tmp_path: Path) -> None:
    original = tmp_path / "original.mp4"
    modified = tmp_path / "modified.mp4"
    _write_clip(
        original,
        [(2, "left", 440), (2, "top", 550), (2, "right", 660), (2, "bottom", 770)],
        size="640x360",
        channels=2,
    )
    _write_clip(
        modified,
        [(1, "center", 1000), (2, "left", 440), (2, "right", 880), (2, "bottom-mark", 770)],
        size="320x180",
        channels=1,
    )
    ffmpeg = _ffmpeg()
    ffprobe = cv.find_tool("ffprobe")
    original_info, modified_info, result = cv.compare_files(
        original,
        modified,
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        hop=0.25,
        min_duration=0.4,
        progress=False,
    )
    report = cv.format_report(original_info, modified_info, result)
    assert "Resolution differs" in report
    assert "Audio format differs" in report
    assert "Duration differs" in report
    assert report.index("Not counted as edits") < report.index("Changes")

    removed = [c for c in result.changes if c.kind == "removed" and c.picture]
    assert any(_covers(c, 2.0, 4.0, side="original") for c in removed), _dump(result)
    assert not any(c.kind == "added" for c in result.changes), _dump(result)
    assert not any(c.kind == "altered" and c.picture for c in result.changes), _dump(result)
    assert not any(c.audio and not c.picture for c in result.changes), _dump(result)


def _info(path: Path, *, duration: float = 2.0) -> object:
    return cv.MediaInfo(
        path=str(path),
        duration=duration,
        width=320,
        height=180,
        fps=24.0,
        audio_streams=1,
        audio_index=0,
        audio_channels=1,
        audio_rate=48000,
        audio_layout="mono",
        has_audio=True,
    )


def test_review_clips_match_the_kind_of_change() -> None:
    audio = cv.Change(
        kind="altered",
        picture=False,
        audio=True,
        original_start=1.0,
        original_end=3.0,
        modified_start=1.5,
        modified_end=3.5,
    )
    audio_clips = [(c.side, c.medium, c.start, c.end) for c in cv.plan_review_clips(1, audio)]
    assert audio_clips == [
        ("original", "audio", 1.0, 3.0),
        ("modified", "audio", 1.5, 3.5),
    ]

    removed = cv.Change(
        kind="removed",
        picture=True,
        audio=True,
        original_start=4.0,
        original_end=6.0,
        modified_at=4.0,
    )
    removed_clips = cv.plan_review_clips(2, removed)
    assert [(c.side, c.medium) for c in removed_clips] == [("original", "video")]
    assert removed_clips[0].with_audio

    added = cv.Change(
        kind="added",
        picture=True,
        audio=False,
        modified_start=0.0,
        modified_end=0.2,
        original_at=0.0,
    )
    added_clips = cv.plan_review_clips(3, added)
    assert [(c.side, c.medium) for c in added_clips] == [("modified", "image")]

    shot = cv.Change(
        kind="altered",
        picture=True,
        audio=True,
        original_start=8.0,
        original_end=10.0,
        modified_start=8.0,
        modified_end=10.0,
    )
    shot_clips = cv.plan_review_clips(4, shot)
    assert [(c.side, c.medium, c.with_audio) for c in shot_clips] == [
        ("original", "video", True),
        ("modified", "video", True),
    ]


def test_review_page_pairs_media_and_shows_a_removal_once() -> None:
    original = _info(Path("original.mkv"))
    modified = _info(Path("modified.mkv"))
    changes = [
        cv.Change(
            kind="altered",
            picture=True,
            audio=True,
            original_start=1.0,
            original_end=3.0,
            modified_start=1.0,
            modified_end=3.0,
        ),
        cv.Change(
            kind="altered",
            picture=False,
            audio=True,
            original_start=4.0,
            original_end=5.0,
            modified_start=4.0,
            modified_end=5.0,
        ),
        cv.Change(
            kind="removed",
            picture=True,
            audio=False,
            original_start=0.0,
            original_end=0.2,
            modified_at=0.0,
        ),
    ]
    result = cv.DiffResult(changes=changes)
    assets = [
        cv.ReviewAsset(1, "original", "video", "media/0001-original.mp4", with_audio=True),
        cv.ReviewAsset(1, "modified", "video", "media/0001-modified.mp4", with_audio=True),
        cv.ReviewAsset(2, "original", "audio", "media/0002-original.m4a", with_audio=True),
        cv.ReviewAsset(2, "modified", "audio", "media/0002-modified.m4a", with_audio=True),
        cv.ReviewAsset(3, "original", "image", "media/0003-original.jpg"),
    ]
    page = cv.render_review_html(original, modified, result, [], assets)
    assert page.count("<video") == 2
    assert page.count("<audio") == 2
    assert page.count("<img") == 1
    assert "data-pair" in page
    assert 'data-hear="0"' in page
    assert "0003-modified" not in page
    assert "media/0003-original.jpg" in page


def test_review_folder_extracts_stills_video_and_audio(tmp_path: Path) -> None:
    original = tmp_path / "original.mp4"
    modified = tmp_path / "modified.mp4"
    _write_clip(original, [(2, "left", 440)], size="320x180", channels=1)
    _write_clip(modified, [(2, "right", 880)], size="320x180", channels=1)
    changes = [
        cv.Change(
            kind="altered",
            picture=False,
            audio=True,
            original_start=0.0,
            original_end=0.8,
            modified_start=0.0,
            modified_end=0.8,
        ),
        cv.Change(
            kind="removed",
            picture=True,
            audio=True,
            original_start=0.2,
            original_end=1.2,
            modified_at=0.2,
        ),
        cv.Change(
            kind="altered",
            picture=True,
            audio=False,
            original_start=0.1,
            original_end=0.3,
            modified_start=0.1,
            modified_end=0.3,
        ),
    ]
    result = cv.DiffResult(changes=changes)
    page = cv.write_review(
        tmp_path / "review",
        _info(original),
        _info(modified),
        result,
        [],
        ffmpeg=_ffmpeg(),
        workers=1,
        progress=False,
    )
    folder = page.parent
    assert (folder / "report.txt").is_file()
    assert (folder / "media" / "0001-original.m4a").stat().st_size > 0
    assert (folder / "media" / "0001-modified.m4a").stat().st_size > 0
    video = folder / "media" / "0002-original.mp4"
    assert video.stat().st_size > 0
    assert not (folder / "media" / "0002-modified.mp4").exists()
    assert (folder / "media" / "0003-original.jpg").stat().st_size > 0
    assert (folder / "media" / "0003-modified.jpg").stat().st_size > 0
    text = page.read_text(encoding="utf-8")
    assert "0002-modified" not in text
    assert "data-pair" in text
