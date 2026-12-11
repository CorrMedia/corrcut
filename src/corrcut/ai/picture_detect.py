"""Sample video frames and score them for exposed nudity and gore.

The ONNX sessions stay in this module so the editor can run them from the AI
subprocess, away from Paddle and ctranslate2.
"""

from __future__ import annotations

import contextlib
import importlib.util
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

from corrcut.ai.detection_result import DetectionResult
from corrcut.ai.gore_detect import INPUT_SIZE as GORE_INPUT_SIZE
from corrcut.ai.gore_detect import (
    ensure_gore_model,
    nsfl_score,
    open_gore_session,
)
from corrcut.ai.picture_spans import CONSIDERED_CLASSES, FrameDetection
from corrcut.domain.ai_suggestion import DetectionSettings
from corrcut.domain.picture_scan import (
    SCORE_FLOOR,
    PictureScanCache,
    PictureScanDetection,
    PictureScanFrame,
    clamped_picture_fps,
)
from corrcut.engine.hidden_process import above_normal_kwargs, raise_above_normal
from corrcut.engine.jobs.cancel import check_cancelled
from corrcut.engine.toolchain import resolve_executable

# GitHub release downloads currently redirect anonymous clients to a login page.
# The same 320n.onnx ships inside the NudeNet wheel on PyPI.
WHEEL_URL = (
    "https://files.pythonhosted.org/packages/1c/ee/"
    "1aa02d44ba958cc77e16ff1e41a0aac5e721037db7bf62b9c9d124917f87/"
    "nudenet-3.4.2-py3-none-any.whl"
)
WHEEL_MEMBER = "nudenet/320n.onnx"
MODEL_NAME = "320n.onnx"
MIN_MODEL_BYTES = 1_000_000
INPUT_SIZE = 320
# Frames per ONNX call. One image at a time leaves the GPU waiting on launch overhead.
SCORE_BATCH = 16

# Faces are not hits, but they decide the category when a scan is replayed.
_CACHED_CLASSES = CONSIDERED_CLASSES | frozenset({"FACE_FEMALE", "FACE_MALE"})

# NudeNet 320n class order. Extra scores beyond this list are ignored.
LABELS = (
    "FEMALE_GENITALIA_COVERED",
    "FACE_FEMALE",
    "BUTTOCKS_EXPOSED",
    "FEMALE_BREAST_EXPOSED",
    "FEMALE_GENITALIA_EXPOSED",
    "MALE_BREAST_EXPOSED",
    "ANUS_EXPOSED",
    "FEET_EXPOSED",
    "BELLY_COVERED",
    "FEET_COVERED",
    "ARMPITS_COVERED",
    "ARMPITS_EXPOSED",
    "FACE_MALE",
    "BELLY_EXPOSED",
    "MALE_GENITALIA_EXPOSED",
    "ANUS_COVERED",
    "FEMALE_BREAST_COVERED",
    "BUTTOCKS_COVERED",
)


def picture_runtime_available() -> bool:
    """True when the picture extra is installed. Does not import native libs."""
    return (
        importlib.util.find_spec("onnxruntime") is not None
        and importlib.util.find_spec("PIL") is not None
        and importlib.util.find_spec("numpy") is not None
    )


def picture_install_hint() -> str:
    return (
        "Picture detection needs onnxruntime, Pillow, and numpy.\n"
        "Install the project extras with: uv sync"
    )


def picture_model_path(cache_dir: Path | None) -> Path:
    root = cache_dir if cache_dir is not None else Path.home() / ".cache" / "corrcut"
    return root / "models" / MODEL_NAME


def picture_model_stamp(cache_dir: Path | None) -> dict[str, object] | None:
    """Name and size of the nudity model on disk, or None when it is not usable."""
    path = picture_model_path(cache_dir)
    if not _cached_model_ok(path):
        return None
    return {"name": MODEL_NAME, "size": path.stat().st_size}


def detect_picture(
    source: Path,
    settings: DetectionSettings,
    *,
    stream_index: int,
    cache_dir: Path | None,
    duration_seconds: float | None,
    fingerprint: dict[str, object] | None = None,
    cancel_event: threading.Event | None = None,
    progress: Callable[[int, str], None] | None = None,
    log: Callable[[str], None] | None = None,
    on_ffmpeg_pid: Callable[[int], None] | None = None,
) -> DetectionResult:
    """Sample ``source`` and return nudity and gore suggestions."""
    from corrcut.ai.picture_replay import suggestions_from_picture_scan

    if not picture_runtime_available():
        raise RuntimeError(picture_install_hint())

    def report(percent: int, message: str) -> None:
        if progress is not None:
            progress(percent, message)
        if log is not None:
            log(message)

    check_cancelled(cancel_event)
    report(2, "Preparing picture model…")
    model_path = ensure_picture_model(cache_dir, progress=report)
    check_cancelled(cancel_event)
    gore_session = None
    gore_input = ""
    gore_path: Path | None = None
    if settings.gore_enabled:
        gore_session, gore_input, gore_path = _try_open_gore(cache_dir, report=report, log=log)

    fps = clamped_picture_fps(settings.picture_fps)
    session, input_name = _open_session(model_path)
    with tempfile.TemporaryDirectory(prefix="corrcut_picture_") as tmp:
        frame_dir = Path(tmp)
        report(8, "Extracting frames…")
        scanned, frame_count = _extract_and_score(
            source,
            frame_dir,
            fps=fps,
            session=session,
            input_name=input_name,
            gore_session=gore_session,
            gore_input_name=gore_input,
            duration_seconds=duration_seconds,
            cancel_event=cancel_event,
            on_ffmpeg_pid=on_ffmpeg_pid or _noop_pid,
            progress=report,
        )
        if frame_count == 0:
            report(100, "No frames extracted")
            return DetectionResult(suggestions=[])
    scan = PictureScanCache(
        fingerprint=dict(fingerprint or {}),
        picture_fps=fps,
        gore_scanned=gore_session is not None,
        picture_model={"name": MODEL_NAME, "size": model_path.stat().st_size},
        gore_model=(
            {"name": gore_path.name, "size": gore_path.stat().st_size}
            if gore_path is not None and gore_session is not None
            else None
        ),
        frames=scanned,
    )
    suggestions = suggestions_from_picture_scan(
        scan,
        settings,
        stream_index=stream_index,
        duration_seconds=duration_seconds,
    )
    report(100, f"Found {len(suggestions)} picture span(s)")
    return DetectionResult(suggestions=suggestions, picture_scan=scan)


def _try_open_gore(
    cache_dir: Path | None,
    *,
    report: Callable[[int, str], None],
    log: Callable[[str], None] | None,
) -> tuple[object | None, str, Path | None]:
    """Load the gore model. Failures leave nudity scanning intact."""
    try:
        report(5, "Preparing gore model…")
        gore_path = ensure_gore_model(cache_dir, progress=report)
        session, input_name = open_gore_session(gore_path)
        return session, input_name, gore_path
    except Exception as exc:
        message = f"Gore model unavailable; continuing without it: {exc}"
        report(6, message)
        if log is not None:
            log(message)
        return None, "", None


def ensure_picture_model(
    cache_dir: Path | None,
    *,
    progress: Callable[[int, str], None] | None = None,
) -> Path:
    dest = picture_model_path(cache_dir)
    if _cached_model_ok(dest):
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    if progress is not None:
        progress(4, "Downloading picture model…")
    _download_picture_model(dest)
    return dest


def _cached_model_ok(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size < MIN_MODEL_BYTES:
        return False
    with path.open("rb") as handle:
        head = handle.read(64)
    return not _is_html(head)


def _onnx_payload_ok(payload: bytes) -> bool:
    """Reject HTML login pages and other short downloads that are not ONNX."""
    return len(payload) >= MIN_MODEL_BYTES and not _is_html(payload)


def _is_html(payload: bytes) -> bool:
    head = payload.lstrip()
    return head.startswith(b"<!DOCTYPE") or head.lower().startswith(b"<html")


def _download_picture_model(dest: Path) -> None:
    wheel_path = dest.with_suffix(".whl.part")
    model_path = dest.with_suffix(".part")
    request = urllib.request.Request(WHEEL_URL, headers={"User-Agent": "corrcut"})
    try:
        with (
            urllib.request.urlopen(request, timeout=180) as response,
            wheel_path.open("wb") as handle,
        ):
            shutil.copyfileobj(response, handle)
        with zipfile.ZipFile(wheel_path) as archive:
            try:
                payload = archive.read(WHEEL_MEMBER)
            except KeyError as exc:
                raise RuntimeError("The picture model package did not contain 320n.onnx.") from exc
        if not _onnx_payload_ok(payload):
            raise RuntimeError("Downloaded picture model was not an ONNX file.")
        model_path.write_bytes(payload)
    except zipfile.BadZipFile as exc:
        raise RuntimeError("Downloaded picture model package was not a zip file.") from exc
    except OSError as exc:
        raise RuntimeError(f"Could not download the picture model: {exc}") from exc
    finally:
        wheel_path.unlink(missing_ok=True)
    model_path.replace(dest)


def complete_jpeg_count(file_count: int, *, ffmpeg_running: bool) -> int:
    """JPEGs safe to read. The newest file may still be open while ffmpeg runs."""
    if file_count <= 0:
        return 0
    if ffmpeg_running:
        return file_count - 1
    return file_count


def ready_sample_frames(
    dest: Path,
    *,
    fps: float,
    handed: int,
    ffmpeg_running: bool,
) -> list[tuple[float, Path]]:
    """Completed ``f_NNNNNN.jpg`` files not yet handed off.

    Indexes come from the filename, so deleting an earlier JPEG does not
    shift the frames that are still on disk.
    """
    numbers = sorted(int(path.stem.split("_", 1)[1]) for path in dest.glob("f_*.jpg"))
    if not numbers:
        return []
    ready = complete_jpeg_count(numbers[-1] + 1, ffmpeg_running=ffmpeg_running)
    chunk: list[tuple[float, Path]] = []
    index = handed
    while index < ready:
        path = dest / f"f_{index:06d}.jpg"
        if not path.is_file() or path.stat().st_size <= 0:
            break
        chunk.append((index / fps, path))
        index += 1
    return chunk


def extract_sample_frames(
    source: Path,
    dest: Path,
    *,
    fps: float,
    cancel_event: threading.Event | None,
    on_ffmpeg_pid: Callable[[int], None],
    on_wait: Callable[[], None] | None = None,
    on_ready: Callable[[list[tuple[float, Path]]], None] | None = None,
) -> list[tuple[float, Path]]:
    """Write 1/fps JPEGs. Call ``on_ready`` as each completed file appears."""
    check_cancelled(cancel_event)
    exe = resolve_executable("ffmpeg")
    pattern = dest / "f_%06d.jpg"
    vf = f"fps={fps},scale={INPUT_SIZE}:-2"
    cmd = [
        exe,
        "-hide_banner",
        "-loglevel",
        "error",
        "-threads",
        "2",
        "-i",
        str(source),
        "-an",
        "-map",
        "0:v:0",
        "-vf",
        vf,
        "-q:v",
        "5",
        "-start_number",
        "0",
        "-y",
        str(pattern),
    ]
    stderr_path = dest / "ffmpeg.log"
    stderr_handle = stderr_path.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=stderr_handle,
        **above_normal_kwargs(),
    )
    raise_above_normal(proc)
    on_ffmpeg_pid(proc.pid or 0)
    handed = 0
    last_wait = 0.0

    def publish(*, ffmpeg_running: bool) -> None:
        nonlocal handed
        chunk = ready_sample_frames(
            dest,
            fps=fps,
            handed=handed,
            ffmpeg_running=ffmpeg_running,
        )
        if not chunk:
            return
        handed += len(chunk)
        if on_ready is not None:
            on_ready(chunk)

    try:
        while proc.poll() is None:
            check_cancelled(cancel_event)
            publish(ffmpeg_running=True)
            now = time.monotonic()
            if on_wait is not None and now - last_wait >= 1.0:
                on_wait()
                last_wait = now
            time.sleep(0.05)
        publish(ffmpeg_running=False)
    except Exception:
        proc.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)
        raise
    finally:
        on_ffmpeg_pid(0)
        stderr_handle.close()
    if proc.returncode != 0:
        detail = stderr_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        tail = detail[-1] if detail else f"ffmpeg exit {proc.returncode}"
        raise RuntimeError(tail)
    # Paths may already be deleted by on_ready. The count is how many were handed off.
    return [(index / fps, dest / f"f_{index:06d}.jpg") for index in range(handed)]


def _extract_and_score(
    source: Path,
    dest: Path,
    *,
    fps: float,
    session: object,
    input_name: str,
    gore_session: object | None,
    gore_input_name: str,
    duration_seconds: float | None,
    cancel_event: threading.Event | None,
    on_ffmpeg_pid: Callable[[int], None],
    progress: Callable[[int, str], None],
) -> tuple[list[PictureScanFrame], int]:
    """Score JPEGs as ffmpeg writes them. Returns hits and the frame count."""
    pending: list[tuple[float, Path]] = []
    scanned: list[PictureScanFrame] = []
    scored = 0
    expected = int(duration_seconds * fps) if duration_seconds and duration_seconds > 0 else 0

    def report_scored(count: int) -> None:
        if expected > 0:
            percent = 15 + int(75 * min(count, expected) / expected)
            message = f"Scanning frame {count} of {expected}"
        else:
            percent = min(90, 15 + count // 20)
            message = f"Scanning frame {count}"
        progress(percent, message)

    def flush(*, force: bool) -> None:
        nonlocal scored
        while len(pending) >= SCORE_BATCH or (force and pending):
            chunk = pending[:SCORE_BATCH]
            del pending[:SCORE_BATCH]
            check_cancelled(cancel_event)
            scanned.extend(
                _score_chunk(
                    chunk,
                    session,
                    input_name,
                    gore_session=gore_session,
                    gore_input_name=gore_input_name,
                )
            )
            scored += len(chunk)
            report_scored(scored)

    def on_ready(frames: list[tuple[float, Path]]) -> None:
        pending.extend(frames)
        flush(force=False)

    frames = extract_sample_frames(
        source,
        dest,
        fps=fps,
        cancel_event=cancel_event,
        on_ffmpeg_pid=on_ffmpeg_pid,
        on_wait=lambda: progress(8, "Extracting frames…") if scored == 0 else None,
        on_ready=on_ready,
    )
    flush(force=True)
    return scanned, len(frames)


def _per_image(output: object, count: int) -> list[object]:
    """Split a batch tensor into one row per image.

    A batch of one is sometimes squeezed, so ``(22, anchors)`` and ``(3,)``
    are already a single image. Anything else is indexed on axis 0.
    """
    import numpy as np

    rows = np.asarray(output)
    if count == 1 and rows.shape[0] != 1:
        return [rows]
    return [rows[index] for index in range(count)]


def _score_chunk(
    frames: list[tuple[float, Path]],
    session: object,
    input_name: str,
    *,
    gore_session: object | None,
    gore_input_name: str,
) -> list[PictureScanFrame]:
    """Score one batch. Each JPEG is decoded once and removed after the call."""
    import numpy as np

    if not frames:
        return []
    loaded = [_load_sample(path, with_gore=gore_session is not None) for _time_s, path in frames]
    nude = np.stack([item[3] for item in loaded], axis=0)
    outputs = session.run(None, {input_name: nude})  # type: ignore[attr-defined]
    nude_rows = _per_image(outputs[0], len(frames))
    gore_rows = None
    if gore_session is not None:
        gore = np.stack([item[4] for item in loaded], axis=0)
        gore_outputs = gore_session.run(None, {gore_input_name: gore})  # type: ignore[attr-defined]
        gore_rows = _per_image(gore_outputs[0], len(frames))
    scanned: list[PictureScanFrame] = []
    for index, ((time_s, path), (width, height, side, _nude, _gore)) in enumerate(
        zip(frames, loaded, strict=True)
    ):
        detections = _postprocess(nude_rows[index], width=width, height=height, side=side)
        kept = tuple(
            PictureScanDetection(item.class_name, item.score, item.box)
            for item in detections
            if item.class_name in _CACHED_CLASSES and item.score >= SCORE_FLOOR
        )
        gore_score: float | None = None
        if gore_rows is not None:
            score = nsfl_score(gore_rows[index])
            if score >= SCORE_FLOOR:
                gore_score = score
        path.unlink(missing_ok=True)
        has_body = any(item.class_name in CONSIDERED_CLASSES for item in kept)
        if not has_body and gore_score is None:
            continue
        scanned.append(
            PictureScanFrame(
                time_s=time_s,
                width=float(width),
                height=float(height),
                detections=kept,
                gore_score=gore_score,
            )
        )
    return scanned


def _load_sample(path: Path, *, with_gore: bool) -> tuple[int, int, int, object, object | None]:
    import numpy as np
    from PIL import Image

    with Image.open(path) as opened:
        image = opened.convert("RGB")
    width, height = image.size
    side = max(width, height, 1)
    canvas = Image.new("RGB", (side, side))
    canvas.paste(image, (0, 0))
    nude = canvas.resize((INPUT_SIZE, INPUT_SIZE), Image.Resampling.BILINEAR)
    nude_arr = np.transpose(np.asarray(nude, dtype=np.float32) / 255.0, (2, 0, 1))
    gore_arr = None
    if with_gore:
        gore = image.resize((GORE_INPUT_SIZE, GORE_INPUT_SIZE), Image.Resampling.BILINEAR)
        gore_arr = np.transpose(np.asarray(gore, dtype=np.float32), (2, 0, 1))
    return width, height, side, nude_arr, gore_arr


def _open_session(model_path: Path) -> tuple[object, str]:
    import onnxruntime

    available = set(onnxruntime.get_available_providers())
    providers = [
        name
        for name in ("DmlExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider")
        if name in available
    ]
    session = onnxruntime.InferenceSession(
        str(model_path),
        providers=providers or None,
    )
    return session, session.get_inputs()[0].name


def _postprocess(
    output: object,
    *,
    width: int,
    height: int,
    side: int,
) -> list[FrameDetection]:
    import numpy as np

    rows = np.transpose(np.squeeze(output))
    if rows.ndim != 2 or rows.shape[1] < 5:
        return []
    boxes: list[list[float]] = []
    scores: list[float] = []
    class_ids: list[int] = []
    scale = side / INPUT_SIZE
    for row in rows:
        class_scores = row[4:]
        score = float(np.max(class_scores))
        if score < 0.2:
            continue
        class_id = int(np.argmax(class_scores))
        if class_id >= len(LABELS):
            continue
        cx, cy, bw, bh = (float(value) for value in row[:4])
        x = (cx - bw / 2.0) * scale
        y = (cy - bh / 2.0) * scale
        bw *= scale
        bh *= scale
        x = min(float(width), max(0.0, x))
        y = min(float(height), max(0.0, y))
        bw = min(bw, float(width) - x)
        bh = min(bh, float(height) - y)
        if bw < 1 or bh < 1:
            continue
        boxes.append([x, y, bw, bh])
        scores.append(score)
        class_ids.append(class_id)
    keep = _nms(boxes, scores, iou_threshold=0.45)
    return [
        FrameDetection(LABELS[class_ids[index]], scores[index], tuple(boxes[index]))
        for index in keep
    ]


def _nms(
    boxes: list[list[float]],
    scores: list[float],
    *,
    iou_threshold: float,
) -> list[int]:
    order = sorted(range(len(boxes)), key=lambda index: scores[index], reverse=True)
    keep: list[int] = []
    while order:
        current = order.pop(0)
        keep.append(current)
        order = [index for index in order if _iou(boxes[current], boxes[index]) <= iou_threshold]
    return keep


def _iou(a: list[float], b: list[float]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix1, iy1 = max(ax, bx), max(ay, by)
    ix2, iy2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    union = aw * ah + bw * bh - inter
    if union <= 0:
        return 0.0
    return inter / union


def _noop_pid(pid: int) -> None:
    del pid
