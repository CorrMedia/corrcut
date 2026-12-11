"""Batched picture scoring and overlapped JPEG handoff."""

from pathlib import Path

import numpy as np
import pytest

from corrcut.ai.picture_detect import (
    _per_image,
    _postprocess,
    complete_jpeg_count,
    ready_sample_frames,
)
from corrcut.config import AppPaths


def test_running_ffmpeg_hides_the_newest_jpeg() -> None:
    assert complete_jpeg_count(0, ffmpeg_running=True) == 0
    assert complete_jpeg_count(1, ffmpeg_running=True) == 0
    assert complete_jpeg_count(3, ffmpeg_running=True) == 2
    assert complete_jpeg_count(3, ffmpeg_running=False) == 3


def test_ready_frames_keep_indexes_after_earlier_files_are_removed(tmp_path: Path) -> None:
    for index in (0, 1, 2):
        (tmp_path / f"f_{index:06d}.jpg").write_bytes(b"jpeg")
    (tmp_path / "f_000000.jpg").unlink()
    ready = ready_sample_frames(tmp_path, fps=2.0, handed=1, ffmpeg_running=True)
    assert [(time_s, path.name) for time_s, path in ready] == [(0.5, "f_000001.jpg")]
    done = ready_sample_frames(tmp_path, fps=2.0, handed=1, ffmpeg_running=False)
    assert [path.name for _time_s, path in done] == ["f_000001.jpg", "f_000002.jpg"]


def test_empty_jpeg_is_not_handed_off(tmp_path: Path) -> None:
    (tmp_path / "f_000000.jpg").write_bytes(b"jpeg")
    (tmp_path / "f_000001.jpg").write_bytes(b"")
    (tmp_path / "f_000002.jpg").write_bytes(b"jpeg")
    ready = ready_sample_frames(tmp_path, fps=1.0, handed=0, ffmpeg_running=False)
    assert [path.name for _time_s, path in ready] == ["f_000000.jpg"]


def test_per_image_keeps_a_squeezed_single_frame() -> None:
    squeezed = np.zeros((22, 4), dtype=np.float32)
    assert _per_image(squeezed, 1)[0].shape == (22, 4)
    batched = np.zeros((2, 22, 4), dtype=np.float32)
    batched[1, 0, 0] = 7
    rows = _per_image(batched, 2)
    assert rows[1][0, 0] == 7


def test_postprocess_reads_one_image_layout() -> None:
    output = np.zeros((22, 2), dtype=np.float32)
    output[0, 0] = 160
    output[1, 0] = 80
    output[2, 0] = 40
    output[3, 0] = 40
    output[7, 0] = 0.9  # FEMALE_BREAST_EXPOSED
    found = _postprocess(output, width=320, height=180, side=320)
    assert len(found) == 1
    assert found[0].class_name == "FEMALE_BREAST_EXPOSED"
    assert found[0].score == pytest.approx(0.9)


def test_batch_matches_one_frame_at_a_time(tmp_path: Path) -> None:
    cache = AppPaths.default().cache_dir
    model = cache / "models" / "320n.onnx"
    gore_path = cache / "models" / "image-safety-classifier-m.onnx"
    if not model.is_file():
        pytest.skip("picture model is not cached")
    from PIL import Image

    from corrcut.ai.gore_detect import nsfl_score, open_gore_session
    from corrcut.ai.picture_detect import _load_sample, _open_session

    paths = []
    for index, color in enumerate(((20, 40, 60), (180, 30, 90), (10, 200, 30))):
        path = tmp_path / f"f_{index:06d}.jpg"
        Image.new("RGB", (320, 180), color).save(path, format="JPEG")
        paths.append(path)
    session, input_name = _open_session(model)
    loaded = [_load_sample(path, with_gore=gore_path.is_file()) for path in paths]
    batched = np.stack([item[3] for item in loaded], axis=0)
    together = np.asarray(session.run(None, {input_name: batched})[0])
    alone = [
        np.asarray(session.run(None, {input_name: item[3][np.newaxis, ...]})[0]) for item in loaded
    ]
    for index, single in enumerate(alone):
        row = together[index]
        if single.shape[0] == 1:
            single = single[0]
        assert row.shape == single.shape
        assert np.allclose(row, single, atol=1e-4)
        found = _postprocess(
            row,
            width=loaded[index][0],
            height=loaded[index][1],
            side=loaded[index][2],
        )
        found_one = _postprocess(
            single,
            width=loaded[index][0],
            height=loaded[index][1],
            side=loaded[index][2],
        )
        assert [(item.class_name, item.score, item.box) for item in found] == [
            (item.class_name, item.score, item.box) for item in found_one
        ]
    if not gore_path.is_file():
        return
    gore_session, gore_input = open_gore_session(gore_path)
    gore_batch = np.stack([item[4] for item in loaded], axis=0)
    gore_together = np.asarray(gore_session.run(None, {gore_input: gore_batch})[0])
    for index, item in enumerate(loaded):
        gore_one = np.asarray(gore_session.run(None, {gore_input: item[4][np.newaxis, ...]})[0])
        row = gore_together[index]
        if gore_one.shape[0] == 1:
            gore_one = gore_one[0]
        assert np.allclose(row, gore_one, atol=1e-4)
        assert nsfl_score(row) == pytest.approx(nsfl_score(gore_one), abs=1e-4)
