"""Compare two video files and list picture and audio edits.

This is a standalone script. It is not part of the CorrCut application and is
not installed with it. It needs ffmpeg, ffprobe, and numpy. If you run it with
a Python that has no numpy, it restarts itself with the repo ``.venv`` when
that environment exists.

What it ignores as a per-edit difference (these are listed once at the top
when they differ):

- resolution and aspect handling (both pictures are scaled to the same tiny
  frame before comparison)
- a longer or shorter runtime caused by a bumper or by removed material
  (the timelines are aligned)
- audio channel count, layout, and sample rate (both are converted to mono)

What it lists:

- a scene that is in the original and missing from the edited file
- a stretch where the edited file's sound was cut or muted and the original
  still has that sound

Usage (from the repo root, with ffmpeg on PATH):

    python scripts/compare_videos.py ORIGINAL.mkv MODIFIED.mkv
    python scripts/compare_videos.py ORIGINAL.mkv MODIFIED.mkv --output review

The report is a folder. Open index.html in a browser. Each change has the
original and the modified clip side by side: a still when the picture change
is a single moment, a short web video when it is a shot, and two audio
players when only the sound changed. A removal or an addition shows just that
one side. report.txt in the same folder is the text list. The terminal prints
a short summary. Pass --output name.txt to write only the text file.

Shots are found from the pictures, then the two shot lists are aligned.
Compression, frame rate, resolution, and loudness do not become edits. A
change shorter than 0.5s is left out unless you pass --min-duration.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from html import escape
from pathlib import Path


def _repo_venv_python() -> Path | None:
    """The project virtualenv, when this file lives in the repo's scripts folder."""
    root = Path(__file__).resolve().parents[1]
    if sys.platform == "win32":
        candidate = root / ".venv" / "Scripts" / "python.exe"
    else:
        candidate = root / ".venv" / "bin" / "python"
    if not candidate.is_file():
        return None
    try:
        if Path(sys.executable).resolve() == candidate.resolve():
            return None
    except OSError:
        return None
    return candidate


def _ensure_numpy() -> None:
    try:
        import numpy  # noqa: F401
    except ModuleNotFoundError:
        venv_python = _repo_venv_python()
        if venv_python is None:
            raise SystemExit(
                "This script needs numpy, and this Python does not have it.\n"
                "Run it with the repo virtualenv, for example:\n"
                "  .\\.venv\\Scripts\\python.exe scripts\\compare_videos.py ORIGINAL MODIFIED"
            ) from None
        # subprocess quotes paths that contain spaces. os.execv on Windows does not.
        completed = subprocess.run([str(venv_python), *sys.argv], check=False)
        raise SystemExit(completed.returncode) from None


_ensure_numpy()

import numpy as np  # noqa: E402

FRAME_W = 32
FRAME_H = 32
AUDIO_SR = 8000
FEATURE_RATE = 10.0
N_BANDS = 6
BAND_EDGES = (0, 200, 500, 800, 1200, 2000, 4000)
GAP_COST = 0.46
DIFFERENT_COST = 1.05
SIMILAR_COST = 0.24


@dataclass(frozen=True)
class MediaInfo:
    path: str
    duration: float
    width: int
    height: int
    fps: float
    audio_streams: int
    audio_index: int
    audio_channels: int
    audio_rate: int
    audio_layout: str
    has_audio: bool


@dataclass(frozen=True)
class Change:
    kind: str  # added, removed, altered
    picture: bool
    audio: bool
    original_start: float | None = None
    original_end: float | None = None
    modified_start: float | None = None
    modified_end: float | None = None
    original_at: float | None = None
    modified_at: float | None = None

    def to_json(self) -> dict[str, object]:
        return asdict(self)


@dataclass
class DiffResult:
    changes: list[Change] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class _Signature:
    bits: int
    mean: float
    std: float


@dataclass
class _Hop:
    start: float
    end: float
    signature: _Signature


def format_ts(seconds: float) -> str:
    """Format seconds as H:MM:SS.t (one decimal)."""
    if seconds < 0:
        seconds = 0.0
    tenths_total = int(round(seconds * 10))
    tenths = tenths_total % 10
    total_s = tenths_total // 10
    secs = total_s % 60
    mins = (total_s // 60) % 60
    hours = total_s // 3600
    return f"{hours}:{mins:02d}:{secs:02d}.{tenths}"


def format_dur(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    return format_ts(seconds)


def format_fps(fps: float) -> str:
    return f"{fps:.3f}".rstrip("0").rstrip(".")


def choose_hop(duration: float, requested: float) -> float:
    if requested > 0:
        return requested
    if duration <= 10 * 60:
        return 0.25
    if duration <= 40 * 60:
        return 0.5
    return 1.0


def format_notes(original: MediaInfo, modified: MediaInfo) -> list[str]:
    """Header notes for differences that are not listed as edits."""
    notes: list[str] = []
    if (original.width, original.height) != (modified.width, modified.height):
        notes.append(
            "Resolution differs: "
            f"{original.width}x{original.height} vs {modified.width}x{modified.height}. "
            "Both pictures are scaled to the same size before comparison."
        )
    audio_differs = (
        original.has_audio != modified.has_audio
        or original.audio_channels != modified.audio_channels
        or original.audio_rate != modified.audio_rate
    )
    if original.has_audio and modified.has_audio and audio_differs:
        notes.append(
            "Audio format differs: "
            f"{_audio_phrase(original)} vs {_audio_phrase(modified)}. "
            "Both are converted to mono before comparison."
        )
    elif original.has_audio != modified.has_audio:
        which = "original" if original.has_audio else "modified"
        notes.append(
            f"Only the {which} file has an audio stream. " "Channel layout is not compared."
        )
    delta = abs(original.duration - modified.duration)
    if delta >= 0.15:
        notes.append(
            f"Duration differs by {format_dur(delta)} "
            f"(original {format_ts(original.duration)}, "
            f"modified {format_ts(modified.duration)}). "
            "The timelines are aligned, so a bumper or a removed section is "
            "reported on its own instead of shifting every later shot."
        )
    return notes


def _audio_phrase(info: MediaInfo) -> str:
    layout = info.audio_layout or "unspecified layout"
    rate = f"{info.audio_rate} Hz" if info.audio_rate else "unknown rate"
    channels = info.audio_channels
    label = "channel" if channels == 1 else "channels"
    return f"{channels} {label}, {rate}, {layout}"


def default_report_path(original: Path, modified: Path) -> Path:
    return Path.cwd() / f"{original.stem} vs {modified.stem}.txt"


def default_report_dir(original: Path, modified: Path) -> Path:
    return Path.cwd() / f"{original.stem} vs {modified.stem}"


def format_summary(
    original: MediaInfo,
    modified: MediaInfo,
    result: DiffResult,
    report_path: Path,
    header_notes: list[str],
) -> str:
    """Short terminal summary. The full list lives in the report file."""
    lines = [
        f"Original  {original.path}",
        f"Modified  {modified.path}",
        "",
    ]
    notes = [*header_notes, *result.notes]
    if notes:
        lines.append("Not counted as edits")
        lines.extend(f"  {note}" for note in notes)
        lines.append("")
    count = len(result.changes)
    if count == 0:
        lines.append("No picture or audio changes.")
    elif count == 1:
        lines.append("1 change.")
    else:
        lines.append(f"{count} changes.")
    lines.append(f"Report: {report_path}")
    if report_path.suffix.lower() == ".html":
        lines.append("Open that page in a browser.")
    return "\n".join(lines) + "\n"


def format_report(
    original: MediaInfo,
    modified: MediaInfo,
    result: DiffResult,
    *,
    format_notes_text: list[str] | None = None,
) -> str:
    header_notes = (
        format_notes(original, modified) if format_notes_text is None else format_notes_text
    )
    lines = [
        "Original",
        f"  {original.path}",
        f"  {_video_phrase(original)}",
        f"  {_stream_phrase(original)}",
        "",
        "Modified",
        f"  {modified.path}",
        f"  {_video_phrase(modified)}",
        f"  {_stream_phrase(modified)}",
        "",
    ]
    notes = [*header_notes, *result.notes]
    if notes:
        lines.append("Not counted as edits")
        for note in notes:
            lines.append(f"  {note}")
        lines.append("")
    if not result.changes:
        lines.append("No picture or audio changes.")
        return "\n".join(lines) + "\n"
    lines.append(f"Changes ({len(result.changes)})")
    for index, change in enumerate(result.changes, start=1):
        lines.append(f"  {index}. {_change_heading(change)}")
        lines.extend(f"     {row}" for row in _change_rows(change))
    return "\n".join(lines) + "\n"


def _video_phrase(info: MediaInfo) -> str:
    return f"{info.width}x{info.height}, {format_fps(info.fps)} fps, " f"{format_ts(info.duration)}"


def _stream_phrase(info: MediaInfo) -> str:
    if not info.has_audio:
        return "audio: none"
    which = info.audio_index + 1
    total = info.audio_streams
    return f"audio: {_audio_phrase(info)} (stream {which} of {total})"


def _change_heading(change: Change) -> str:
    if change.audio and not change.picture:
        return f"Muted audio — {format_dur(_change_duration(change))}"
    if change.picture and change.audio:
        what = "picture and audio"
    elif change.picture:
        what = "picture"
    else:
        what = "audio"
    verb = {"added": "Added", "removed": "Removed", "altered": "Altered"}[change.kind]
    return f"{verb} {what} — {format_dur(_change_duration(change))}"


def _change_duration(change: Change) -> float:
    spans: list[float] = []
    if change.original_start is not None and change.original_end is not None:
        spans.append(change.original_end - change.original_start)
    if change.modified_start is not None and change.modified_end is not None:
        spans.append(change.modified_end - change.modified_start)
    return max(spans) if spans else 0.0


def _change_rows(change: Change) -> list[str]:
    rows: list[str] = []
    if change.original_start is not None and change.original_end is not None:
        rows.append(
            "original " f"{format_ts(change.original_start)} - {format_ts(change.original_end)}"
        )
    if change.modified_start is not None and change.modified_end is not None:
        rows.append(
            "modified " f"{format_ts(change.modified_start)} - {format_ts(change.modified_end)}"
        )
    if change.kind == "added" and change.original_at is not None:
        rows.append(f"inserted in the original at {format_ts(change.original_at)}")
    if change.kind == "removed" and change.modified_at is not None:
        rows.append(f"modified continues at {format_ts(change.modified_at)}")
    return rows


def find_tool(name: str, override: str | None = None) -> str:
    if override:
        return override
    found = shutil.which(name)
    if found:
        return found
    candidates: list[Path] = []
    tools_dir = os.environ.get("CORRCUT_TOOLS_DIR")
    if tools_dir:
        candidates.append(Path(tools_dir) / f"{name}.exe")
        candidates.append(Path(tools_dir) / name)
    repo = Path(__file__).resolve().parents[1]
    bundled = repo / "src" / "corrcut" / "resources" / "ffmpeg" / "win-amd64"
    candidates.append(bundled / f"{name}.exe")
    candidates.append(bundled / name)
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise SystemExit(
        f"Could not find {name}. Install FFmpeg and make sure it is on PATH, " f"or pass --{name}."
    )


def _parse_rate(text: str | None) -> float:
    if not text or text in {"0/0", "N/A"}:
        return 0.0
    if "/" in text:
        num, den = text.split("/", 1)
        denom = float(den)
        if denom == 0:
            return 0.0
        return float(num) / denom
    return float(text)


def _parse_float(value: object) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def probe(path: Path, ffprobe: str, *, audio_index: int) -> MediaInfo:
    proc = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or b"").decode("utf-8", "replace").strip()
        raise SystemExit(f"ffprobe failed for {path}: {detail}")
    data = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
    videos = [s for s in data.get("streams", []) if s.get("codec_type") == "video"]
    audios = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
    if not videos:
        raise SystemExit(f"No video stream in {path}")
    video = videos[0]
    duration = _parse_float(data.get("format", {}).get("duration"))
    if duration <= 0:
        duration = _parse_float(video.get("duration"))
    fps = _parse_rate(str(video.get("avg_frame_rate") or video.get("r_frame_rate") or ""))
    if fps <= 0:
        fps = 24.0
    has_audio = bool(audios)
    if has_audio and audio_index >= len(audios):
        raise SystemExit(
            f"{path} has {len(audios)} audio stream(s); "
            f"audio index {audio_index} is out of range."
        )
    audio = audios[audio_index] if has_audio else {}
    layout = str(audio.get("channel_layout") or "")
    return MediaInfo(
        path=str(path),
        duration=duration,
        width=int(video.get("width") or 0),
        height=int(video.get("height") or 0),
        fps=fps,
        audio_streams=len(audios),
        audio_index=audio_index if has_audio else 0,
        audio_channels=int(audio.get("channels") or 0),
        audio_rate=int(audio.get("sample_rate") or 0),
        audio_layout=layout,
        has_audio=has_audio,
    )


def _pump_progress(
    stream: object,
    duration: float,
    label: str,
    progress: bool,
    errors: list[str],
) -> None:
    if stream is None:
        return
    last_pct = -1
    for raw in stream:  # type: ignore[union-attr]
        line = raw.decode("utf-8", "replace").strip()
        if line and not line.startswith("out_time") and not line.startswith("progress="):
            errors.append(line)
        if not line.startswith("out_time"):
            continue
        _key, _, value = line.partition("=")
        try:
            ticks = int(value)
        except ValueError:
            continue
        # ffmpeg's out_time_ms is microseconds; out_time_us is too.
        seconds = ticks / 1_000_000.0
        if not progress or duration <= 0:
            continue
        pct = int(min(99, max(0, seconds / duration * 100)))
        if pct >= last_pct + 5:
            last_pct = pct
            print(f"\r{label} {pct}%", end="", file=sys.stderr, flush=True)
    if progress:
        print(f"\r{label} 100%", file=sys.stderr, flush=True)


def _ffmpeg_failure(label: str, code: int, errors: list[str]) -> SystemExit:
    detail = " ".join(errors[-6:]).strip()
    if detail:
        return SystemExit(f"ffmpeg failed ({label}, exit {code}): {detail}")
    return SystemExit(f"ffmpeg failed ({label}, exit {code}).")


def _run_pipe(cmd: list[str], duration: float, label: str, progress: bool) -> bytes:
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    errors: list[str] = []
    thread = threading.Thread(
        target=_pump_progress,
        args=(proc.stderr, duration, label, progress, errors),
        daemon=True,
    )
    thread.start()
    assert proc.stdout is not None
    payload = proc.stdout.read()
    proc.stdout.close()
    thread.join()
    code = proc.wait()
    if code != 0:
        raise _ffmpeg_failure(label, code, errors)
    return payload


def extract_frames(
    path: Path,
    ffmpeg: str,
    *,
    fps: float,
    duration: float,
    label: str,
    progress: bool,
) -> np.ndarray:
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostats",
        "-threads",
        "0",
        "-progress",
        "pipe:2",
        "-i",
        str(path),
        "-map",
        "0:v:0",
        "-an",
        "-vf",
        f"fps={fps},scale={FRAME_W}:{FRAME_H}:flags=area,format=gray",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "gray",
        "pipe:1",
    ]
    if progress:
        print(f"Reading pictures: {label}", file=sys.stderr, flush=True)
    payload = _run_pipe(cmd, duration, f"Reading pictures ({label})", progress)
    frame_bytes = FRAME_W * FRAME_H
    count = len(payload) // frame_bytes
    if count <= 0:
        raise SystemExit(f"No pictures decoded from {path}")
    frames = np.frombuffer(payload[: count * frame_bytes], dtype=np.uint8)
    return frames.reshape(count, FRAME_H, FRAME_W).copy()


def _band_means(spec: np.ndarray, freqs: np.ndarray) -> np.ndarray:
    bands = np.zeros((spec.shape[0], N_BANDS), dtype=np.float32)
    for index, (lo, hi) in enumerate(zip(BAND_EDGES[:-1], BAND_EDGES[1:], strict=True)):
        mask = (freqs >= lo) & (freqs < hi)
        if not np.any(mask):
            continue
        bands[:, index] = spec[:, mask].mean(axis=1)
    total = bands.sum(axis=1, keepdims=True)
    total[total <= 0] = 1.0
    bands /= total
    return bands


def features_from_pcm(
    pcm: np.ndarray, sample_rate: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    win = int(sample_rate // FEATURE_RATE)
    empty_c = np.zeros(0, np.float32)
    if win <= 0 or pcm.size < win:
        return empty_c, np.zeros((0, N_BANDS), np.float32), empty_c
    count = pcm.size // win
    shaped = pcm[: count * win].reshape(count, win)
    rms = np.sqrt(np.mean(shaped * shaped, axis=1) + 1e-12).astype(np.float32)
    window = np.hanning(win).astype(np.float32)
    spec = np.abs(np.fft.rfft(shaped * window, axis=1))
    freqs = np.fft.rfftfreq(win, 1.0 / sample_rate)
    weight = spec.sum(axis=1) + 1e-8
    centroid = ((spec * freqs).sum(axis=1) / weight).astype(np.float32)
    return rms, _band_means(spec, freqs), centroid


def extract_audio_features(
    path: Path,
    ffmpeg: str,
    *,
    audio_index: int,
    duration: float,
    label: str,
    progress: bool,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostats",
        "-threads",
        "0",
        "-progress",
        "pipe:2",
        "-i",
        str(path),
        "-map",
        f"0:a:{audio_index}",
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(AUDIO_SR),
        "-f",
        "f32le",
        "-acodec",
        "pcm_f32le",
        "pipe:1",
    ]
    if progress:
        print(f"Reading audio: {label}", file=sys.stderr, flush=True)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    errors: list[str] = []
    thread = threading.Thread(
        target=_pump_progress,
        args=(proc.stderr, duration, f"Reading audio ({label})", progress, errors),
        daemon=True,
    )
    thread.start()
    assert proc.stdout is not None
    win = int(AUDIO_SR // FEATURE_RATE)
    bytes_per = win * 4
    pending = b""
    rms_parts: list[np.ndarray] = []
    band_parts: list[np.ndarray] = []
    centroid_parts: list[np.ndarray] = []
    while True:
        chunk = proc.stdout.read(1 << 20)
        if not chunk:
            break
        pending += chunk
        take = len(pending) // bytes_per * bytes_per
        if take <= 0:
            continue
        pcm = np.frombuffer(pending[:take], dtype=np.float32).copy()
        pending = pending[take:]
        rms, bands, centroid = features_from_pcm(pcm, AUDIO_SR)
        if rms.size:
            rms_parts.append(rms)
            band_parts.append(bands)
            centroid_parts.append(centroid)
    proc.stdout.close()
    thread.join()
    code = proc.wait()
    if code != 0:
        raise _ffmpeg_failure(f"audio from {path}", code, errors)
    if not rms_parts:
        empty = np.zeros(0, np.float32)
        return empty, np.zeros((0, N_BANDS), np.float32), empty
    return (
        np.concatenate(rms_parts),
        np.concatenate(band_parts),
        np.concatenate(centroid_parts),
    )


_DCT: np.ndarray | None = None


def _dct_matrix(n: int = 32) -> np.ndarray:
    global _DCT
    if _DCT is not None and _DCT.shape[0] == n:
        return _DCT
    rows = np.arange(n)[:, None]
    cols = np.arange(n)[None, :]
    matrix = np.cos(np.pi * (cols + 0.5) * rows / n).astype(np.float32)
    matrix[0] *= 1 / np.sqrt(2)
    matrix *= np.sqrt(2 / n)
    _DCT = matrix
    return matrix


def _pack_bits(bits: np.ndarray) -> int:
    flat = bits.astype(np.uint8).reshape(-1)
    packed = 0
    for index, bit in enumerate(flat[:64]):
        if bit:
            packed |= 1 << index
    return packed


def signature_for_frames(frames: np.ndarray) -> _Signature:
    mean_frame = frames.astype(np.float32).mean(axis=0)
    dct = _dct_matrix(FRAME_W)
    coeffs = dct @ mean_frame @ dct.T
    low = coeffs[:8, :8]
    median = float(np.median(low))
    bits = _pack_bits(low > median)
    return _Signature(
        bits=bits,
        mean=float(mean_frame.mean()),
        std=float(mean_frame.std()),
    )


def visual_distance(left: _Signature, right: _Signature) -> int:
    """How unlike two hop signatures are. Higher means a different picture."""
    ham = (left.bits ^ right.bits).bit_count()
    mean_term = int(abs(left.mean - right.mean) // 10)
    if left.std < 8 and right.std < 8:
        # A flat field has no texture, so brightness is the picture.
        mean_term *= 3
    return ham + mean_term


def hop_bounds(duration: float, hop: float) -> list[tuple[float, float]]:
    bounds: list[tuple[float, float]] = []
    start = 0.0
    if duration <= 0 or hop <= 0:
        return bounds
    while start < duration - 1e-6:
        end = min(duration, start + hop)
        if duration - end < hop * 0.35 and end < duration:
            end = duration
        bounds.append((start, end))
        start = end
    return bounds


def _frame_slice(start: float, end: float, fps: float, count: int) -> tuple[int, int]:
    first = int(np.floor(start * fps + 1e-6))
    last = int(np.floor((end - 1e-6) * fps)) + 1
    first = min(max(0, first), max(0, count - 1))
    last = min(count, max(first + 1, last))
    return first, last


def build_hops(frames: np.ndarray, duration: float, fps: float, hop: float) -> list[_Hop]:
    hops: list[_Hop] = []
    for start, end in hop_bounds(duration, hop):
        first, last = _frame_slice(start, end, fps, len(frames))
        hops.append(_Hop(start=start, end=end, signature=signature_for_frames(frames[first:last])))
    return hops


def calibrate_thresholds(original: list[_Hop], modified: list[_Hop]) -> tuple[int, int]:
    if not original or not modified:
        return 8, 16
    step = max(1, len(original) // 150)
    bests: list[int] = []
    for index in range(0, len(original), step):
        left = original[index].signature
        best = min(visual_distance(left, hop.signature) for hop in modified)
        bests.append(best)
    median = float(np.median(np.array(bests)))
    if median > 14:
        return 8, 16
    same = int(min(14, max(6, round(median + 3))))
    similar = int(min(24, same + 8))
    return same, similar


def align_visual(
    original: list[_Hop],
    modified: list[_Hop],
    *,
    same_max: int,
    similar_max: int,
    progress: bool = False,
) -> list[tuple[str, int, int]]:
    """Needleman-Wunsch alignment. Ops are match / removed / added with hop indices."""
    n = len(original)
    m = len(modified)
    if n == 0 and m == 0:
        return []
    width = m + 1
    ptr = bytearray((n + 1) * width)
    for j in range(1, m + 1):
        ptr[j] = 2  # added
    for i in range(1, n + 1):
        ptr[i * width] = 1  # removed
    prev = [j * GAP_COST for j in range(m + 1)]

    def cost(i: int, j: int) -> float:
        dist = visual_distance(original[i].signature, modified[j].signature)
        if dist <= same_max:
            return 0.0
        if dist <= similar_max:
            return SIMILAR_COST
        return DIFFERENT_COST

    for i in range(1, n + 1):
        curr = [i * GAP_COST]
        diag = prev[0]
        row = i * width
        for j in range(1, m + 1):
            substitute = diag + cost(i - 1, j - 1)
            delete = prev[j] + GAP_COST
            insert = curr[j - 1] + GAP_COST
            # On a tie, drop or insert the extra hop instead of matching it.
            # That parks a bumper or a repeated stretch at the end, where the
            # audio pass can slide it to the right place. A strictly better
            # match still wins.
            if substitute < delete and substitute < insert:
                curr.append(substitute)
                ptr[row + j] = 0
            elif delete < insert or (delete == substitute and delete <= insert):
                curr.append(delete)
                ptr[row + j] = 1
            elif insert < delete or (insert == substitute and insert < delete):
                curr.append(insert)
                ptr[row + j] = 2
            elif delete <= insert:
                curr.append(delete)
                ptr[row + j] = 1
            else:
                curr.append(insert)
                ptr[row + j] = 2
            diag = prev[j]
        prev = curr
        if progress and n > 800 and i % max(1, n // 8) == 0:
            print(f"\rAligning pictures {int(i / n * 100)}%", end="", file=sys.stderr, flush=True)
    if progress and n > 800:
        print("\rAligning pictures 100%", file=sys.stderr, flush=True)

    ops: list[tuple[str, int, int]] = []
    i, j = n, m
    while i > 0 or j > 0:
        mark = ptr[i * width + j]
        if i > 0 and j > 0 and mark == 0:
            ops.append(("match", i - 1, j - 1))
            i -= 1
            j -= 1
        elif i > 0 and (j == 0 or mark == 1):
            ops.append(("removed", i - 1, -1))
            i -= 1
        elif j > 0:
            ops.append(("added", -1, j - 1))
            j -= 1
        else:
            break
    ops.reverse()
    return ops


def best_cut_bins(longer: np.ndarray, shorter: np.ndarray) -> int | None:
    """Where to skip `len(longer) - len(shorter)` bins so the signals line up.

    Returns a bin index into `shorter`, or None when the signals are flat or
    the best skip is no better than leaving the extra samples at the end.
    """
    if len(longer) <= len(shorter) or len(shorter) < 8:
        return None
    gap = len(longer) - len(shorter)
    left = _znorm(longer.astype(np.float64))
    right = _znorm(shorter.astype(np.float64))
    if left is None or right is None:
        return None
    length = len(right)
    diff_end = (left[:length] - right) ** 2
    diff_shift = (left[gap : gap + length] - right) ** 2
    csum_end = np.cumsum(diff_end)
    csum_shift = np.cumsum(diff_shift)
    total_shift = float(csum_shift[-1])
    costs = np.empty(length + 1, dtype=np.float64)
    costs[0] = total_shift
    costs[1:] = csum_end + (total_shift - csum_shift)
    best = int(np.argmin(costs))
    # The current alignment already drops the tail of `longer`.
    current = length
    if abs(best - current) <= max(1, int(0.15 * FEATURE_RATE)):
        return None
    if costs[best] > 0.9 * costs[current]:
        return None
    if _stitch_corr(left, right, best, gap) < 0.72:
        return None
    return best


def _znorm(values: np.ndarray) -> np.ndarray | None:
    if values.size < 8:
        return None
    std = float(values.std())
    if std < 1e-4:
        return None
    return (values - float(values.mean())) / std


def _stitch_corr(longer: np.ndarray, shorter: np.ndarray, cut: int, gap: int) -> float:
    left = np.concatenate([longer[:cut], longer[cut + gap :]])
    right = shorter
    count = min(len(left), len(right))
    if count < 8:
        return 0.0
    a = left[:count] - left[:count].mean()
    b = right[:count] - right[:count].mean()
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denom < 1e-8:
        return 0.0
    return float(np.dot(a, b) / denom)


def constant_offset_seconds(
    original: np.ndarray,
    modified: np.ndarray,
    *,
    rate: float,
    max_lag_s: float = 1.0,
) -> float:
    """Seconds to add to modified time so its audio matches the original.

    Positive means the modified audio lags (read it later).
    """
    count = min(len(original), len(modified))
    if count < int(rate):
        return 0.0
    left = _znorm(original[:count].astype(np.float64))
    right = _znorm(modified[:count].astype(np.float64))
    if left is None or right is None:
        return 0.0
    corr = np.correlate(left, right, mode="full")
    mid = count - 1
    max_bins = max(1, int(round(max_lag_s * rate)))
    lo = max(0, mid - max_bins)
    hi = min(len(corr), mid + max_bins + 1)
    peak = lo + int(np.argmax(corr[lo:hi]))
    lag_bins = peak - mid
    # np.correlate(a, b) peaks at a positive index when `a` is delayed relative
    # to `b`. If the original lags the modified signal, lag_bins > 0 and the
    # modified audio itself leads, so the correction is negative.
    zero = float(corr[mid])
    best = float(corr[peak])
    if lag_bins == 0 or best < zero * 1.05 or best <= 0:
        return 0.0
    # lag_bins > 0: original is delayed vs modified, so modified leads.
    return -lag_bins / rate


def _activity(rms: np.ndarray, bands: np.ndarray) -> np.ndarray | None:
    if rms.size < 8:
        return None
    level = float(np.median(rms)) + 1e-3
    if float(rms.std()) > max(0.005, 0.02 * level):
        return rms.astype(np.float64)
    if bands.size == 0:
        return None
    varying = bands.std(axis=0)
    index = int(np.argmax(varying))
    if float(varying[index]) < 0.01:
        return None
    return bands[:, index].astype(np.float64)


def _slice_time(
    values: np.ndarray,
    rate: float,
    start: float,
    end: float,
) -> np.ndarray:
    if values.size == 0 or end <= start:
        return values[:0]
    first = int(np.floor(start * rate + 1e-6))
    last = int(np.ceil(end * rate - 1e-6))
    first = min(max(0, first), values.shape[0])
    last = min(values.shape[0], max(first, last))
    return values[first:last]


def _group_ops(
    ops: list[tuple[str, int, int]],
) -> list[tuple[str, list[tuple[str, int, int]]]]:
    if not ops:
        return []
    groups: list[tuple[str, list[tuple[str, int, int]]]] = []
    kind = ops[0][0]
    bucket = [ops[0]]
    for op in ops[1:]:
        if op[0] == kind and _contiguous(bucket[-1], op):
            bucket.append(op)
            continue
        groups.append((kind, bucket))
        kind = op[0]
        bucket = [op]
    groups.append((kind, bucket))
    return groups


def _contiguous(left: tuple[str, int, int], right: tuple[str, int, int]) -> bool:
    if left[0] == "match" and right[0] == "match":
        return right[1] == left[1] + 1 and right[2] == left[2] + 1
    if left[0] == "removed" and right[0] == "removed":
        return right[1] == left[1] + 1
    if left[0] == "added" and right[0] == "added":
        return right[2] == left[2] + 1
    return False


def _median_distance(hops: list[_Hop], indices: list[int], reference: _Signature) -> float:
    if not indices:
        return 999.0
    dists = [visual_distance(hops[index].signature, reference) for index in indices]
    return float(np.median(dists))


def relocate_ambiguous_gaps(
    ops: list[tuple[str, int, int]],
    original: list[_Hop],
    modified: list[_Hop],
    original_rms: np.ndarray,
    original_bands: np.ndarray,
    modified_rms: np.ndarray,
    modified_bands: np.ndarray,
    *,
    same_max: int,
    has_audio: bool,
) -> tuple[list[tuple[str, int, int]], list[str]]:
    """Move a length gap along a static stretch when the audio shows where it belongs."""
    notes: list[str] = []
    if not has_audio:
        return ops, notes
    current = list(ops)
    for _ in range(8):
        groups = _group_ops(current)
        moved = False
        rebuilt: list[tuple[str, int, int]] | None = None
        for index, (kind, _bucket) in enumerate(groups):
            if kind == "removed" and index > 0 and groups[index - 1][0] == "match":
                rebuilt = _try_move_removal(
                    groups,
                    index,
                    original,
                    modified,
                    original_rms,
                    original_bands,
                    modified_rms,
                    modified_bands,
                    same_max=same_max,
                    notes=notes,
                )
            elif kind == "added" and index > 0 and groups[index - 1][0] == "match":
                rebuilt = _try_move_addition(
                    groups,
                    index,
                    original,
                    modified,
                    original_rms,
                    original_bands,
                    modified_rms,
                    modified_bands,
                    same_max=same_max,
                    notes=notes,
                )
            if rebuilt is not None:
                current = rebuilt
                moved = True
                break
        if not moved:
            break
    return current, notes


def _region_activity(
    rms: np.ndarray,
    bands: np.ndarray,
    start: float,
    end: float,
) -> np.ndarray | None:
    rms_slice = _slice_time(rms, FEATURE_RATE, start, end)
    band_slice = _slice_time(bands, FEATURE_RATE, start, end)
    return _activity(rms_slice, band_slice)


def _try_move_removal(
    groups: list[tuple[str, list[tuple[str, int, int]]]],
    gap_index: int,
    original: list[_Hop],
    modified: list[_Hop],
    original_rms: np.ndarray,
    original_bands: np.ndarray,
    modified_rms: np.ndarray,
    modified_bands: np.ndarray,
    *,
    same_max: int,
    notes: list[str],
) -> list[tuple[str, int, int]] | None:
    match = groups[gap_index - 1][1]
    removed = groups[gap_index][1]
    if len(match) < 2 or not removed:
        return None
    reference = match[len(match) // 2]
    ref_sig = original[reference[1]].signature
    removed_ids = [op[1] for op in removed]
    if _median_distance(original, removed_ids, ref_sig) > same_max:
        return None
    orig_start = original[match[0][1]].start
    orig_end = original[removed[-1][1]].end
    mod_start = modified[match[0][2]].start
    mod_end = modified[match[-1][2]].end
    longer = _region_activity(original_rms, original_bands, orig_start, orig_end)
    shorter = _region_activity(modified_rms, modified_bands, mod_start, mod_end)
    if longer is None or shorter is None:
        _note_uncertain(notes, original[removed[0][1]].start, original[removed[-1][1]].end)
        return None
    cut = best_cut_bins(longer, shorter)
    if cut is None:
        return None
    cut_time = orig_start + cut / FEATURE_RATE
    return _rebuild_removal(groups, gap_index, original, modified, cut_time)


def _try_move_addition(
    groups: list[tuple[str, list[tuple[str, int, int]]]],
    gap_index: int,
    original: list[_Hop],
    modified: list[_Hop],
    original_rms: np.ndarray,
    original_bands: np.ndarray,
    modified_rms: np.ndarray,
    modified_bands: np.ndarray,
    *,
    same_max: int,
    notes: list[str],
) -> list[tuple[str, int, int]] | None:
    match = groups[gap_index - 1][1]
    added = groups[gap_index][1]
    if len(match) < 2 or not added:
        return None
    reference = match[len(match) // 2]
    ref_sig = modified[reference[2]].signature
    added_ids = [op[2] for op in added]
    if _median_distance(modified, added_ids, ref_sig) > same_max:
        return None
    mod_start = modified[match[0][2]].start
    mod_end = modified[added[-1][2]].end
    orig_start = original[match[0][1]].start
    orig_end = original[match[-1][1]].end
    longer = _region_activity(modified_rms, modified_bands, mod_start, mod_end)
    shorter = _region_activity(original_rms, original_bands, orig_start, orig_end)
    if longer is None or shorter is None:
        _note_uncertain(notes, modified[added[0][2]].start, modified[added[-1][2]].end)
        return None
    cut = best_cut_bins(longer, shorter)
    if cut is None:
        return None
    cut_time = mod_start + cut / FEATURE_RATE
    return _rebuild_addition(groups, gap_index, original, modified, cut_time)


def _note_uncertain(notes: list[str], start: float, end: float) -> None:
    text = (
        "A "
        f"{format_dur(end - start)} length difference sits where the picture repeats "
        "and the audio has no timing cue, so that item's position may be earlier or later."
    )
    if text not in notes:
        notes.append(text)


def _rebuild_removal(
    groups: list[tuple[str, list[tuple[str, int, int]]]],
    gap_index: int,
    original: list[_Hop],
    modified: list[_Hop],
    cut_time: float,
) -> list[tuple[str, int, int]] | None:
    match = groups[gap_index - 1][1]
    removed = groups[gap_index][1]
    orig_ids = [op[1] for op in match] + [op[1] for op in removed]
    mod_ids = [op[2] for op in match]
    cut_hop = _hop_index_at(original, orig_ids, cut_time)
    gap = len(removed)
    # cut_hop == len(mod_ids) means the extra original hops stay at the end.
    if cut_hop >= len(mod_ids) or cut_hop + gap > len(orig_ids):
        return None
    new_ops = _pair_with_gap(orig_ids, mod_ids, cut_hop, gap, side="original")
    return _splice_groups(groups, gap_index - 1, gap_index + 1, new_ops)


def _rebuild_addition(
    groups: list[tuple[str, list[tuple[str, int, int]]]],
    gap_index: int,
    original: list[_Hop],
    modified: list[_Hop],
    cut_time: float,
) -> list[tuple[str, int, int]] | None:
    match = groups[gap_index - 1][1]
    added = groups[gap_index][1]
    orig_ids = [op[1] for op in match]
    mod_ids = [op[2] for op in match] + [op[2] for op in added]
    cut_hop = _hop_index_at(modified, mod_ids, cut_time)
    gap = len(added)
    if cut_hop >= len(orig_ids):
        return None
    new_ops = _pair_with_gap(orig_ids, mod_ids, cut_hop, gap, side="modified")
    return _splice_groups(groups, gap_index - 1, gap_index + 1, new_ops)


def _hop_index_at(hops: list[_Hop], ids: list[int], time: float) -> int:
    for index, hop_index in enumerate(ids):
        if time < hops[hop_index].end:
            return index
    return len(ids)


def _pair_with_gap(
    orig_ids: list[int],
    mod_ids: list[int],
    cut_hop: int,
    gap: int,
    *,
    side: str,
) -> list[tuple[str, int, int]]:
    ops: list[tuple[str, int, int]] = []
    if side == "original":
        for index in range(cut_hop):
            ops.append(("match", orig_ids[index], mod_ids[index]))
        for index in range(cut_hop, cut_hop + gap):
            ops.append(("removed", orig_ids[index], -1))
        for index in range(cut_hop, len(mod_ids)):
            ops.append(("match", orig_ids[index + gap], mod_ids[index]))
        return ops
    for index in range(cut_hop):
        ops.append(("match", orig_ids[index], mod_ids[index]))
    for index in range(cut_hop, cut_hop + gap):
        ops.append(("added", -1, mod_ids[index]))
    for index in range(cut_hop, len(orig_ids)):
        ops.append(("match", orig_ids[index], mod_ids[index + gap]))
    return ops


def _splice_groups(
    groups: list[tuple[str, list[tuple[str, int, int]]]],
    start: int,
    end: int,
    new_ops: list[tuple[str, int, int]],
) -> list[tuple[str, int, int]]:
    ops: list[tuple[str, int, int]] = []
    for index, (_kind, bucket) in enumerate(groups):
        if index == start:
            ops.extend(new_ops)
        elif start < index < end:
            continue
        else:
            ops.extend(bucket)
    return ops


def _fit_audio(
    rms: np.ndarray,
    bands: np.ndarray,
    duration: float,
) -> tuple[np.ndarray, np.ndarray]:
    expect = int(round(duration * FEATURE_RATE))
    if expect <= 0:
        return np.zeros(0, np.float32), np.zeros((0, N_BANDS), np.float32)
    if rms.size == 0:
        silent = np.zeros(expect, np.float32)
        flat = np.full((expect, N_BANDS), 1.0 / N_BANDS, np.float32)
        return silent, flat
    if rms.size < expect:
        pad = expect - rms.size
        rms = np.concatenate([rms, np.zeros(pad, np.float32)])
        extra = np.full((pad, N_BANDS), 1.0 / N_BANDS, np.float32)
        bands = np.concatenate([bands, extra])
    elif rms.size > expect:
        rms = rms[:expect]
        bands = bands[:expect]
    return rms, bands


def _level(rms: np.ndarray) -> float:
    if rms.size == 0:
        return 0.0
    floor = float(np.percentile(rms, 20))
    voiced = rms[rms >= floor]
    if voiced.size == 0:
        return float(np.median(rms))
    return float(np.median(voiced))


def _loudness_note(original_rms: np.ndarray, modified_rms: np.ndarray) -> tuple[str | None, float]:
    left = _level(original_rms)
    right = _level(modified_rms)
    if left <= 1e-4 or right <= 1e-4:
        return None, 0.0
    db = 20.0 * float(np.log10(right / left))
    if abs(db) < 1.5:
        return None, db
    direction = "louder" if db > 0 else "quieter"
    note = (
        f"Modified audio is {abs(db):.1f} dB {direction} overall. "
        "Loudness was normalized before comparison."
    )
    return note, db


# Rough center of each analysis band, used when a caller has no FFT centroid.
_BAND_CENTERS = np.array([100.0, 350.0, 650.0, 1000.0, 1600.0, 3000.0], np.float32)
# Used when a replaced shot is checked for a different soundtrack.
_PITCH_RATIO = 1.15


def _centroids_from_bands(bands: np.ndarray) -> np.ndarray:
    if bands.size == 0:
        return np.zeros(0, np.float32)
    return (bands @ _BAND_CENTERS).astype(np.float32)


def _fit_1d(values: np.ndarray, expect: int, fill: float) -> np.ndarray:
    if expect <= 0:
        return np.zeros(0, np.float32)
    if values.size == 0:
        return np.full(expect, fill, np.float32)
    if values.size < expect:
        pad = np.full(expect - values.size, fill, np.float32)
        return np.concatenate([values, pad])
    return values[:expect]


def _audio_masks(
    original_rms: np.ndarray,
    modified_rms: np.ndarray,
    original_centroid: np.ndarray,
    modified_centroid: np.ndarray,
    pairs: list[tuple[float, float]],
    *,
    offset_s: float,
) -> tuple[np.ndarray, str | None]:
    """Return a boolean per pair, and a note when the whole track differs."""
    if not pairs:
        return np.zeros(0, dtype=bool), None
    orig_idx = np.array([int(round(t * FEATURE_RATE)) for t, _u in pairs], dtype=int)
    mod_idx = np.array(
        [int(round((u + offset_s) * FEATURE_RATE)) for _t, u in pairs],
        dtype=int,
    )
    orig_idx = np.clip(orig_idx, 0, max(0, len(original_rms) - 1))
    mod_idx = np.clip(mod_idx, 0, max(0, len(modified_rms) - 1))
    if original_rms.size == 0 or modified_rms.size == 0:
        return np.ones(len(pairs), dtype=bool), None
    left_level = max(_level(original_rms), 1e-4)
    right_level = max(_level(modified_rms), 1e-4)
    left = original_rms[orig_idx] / left_level
    right = modified_rms[mod_idx] / right_level
    # Louder, quieter, or one side turned down is not an edit. Compare pitch
    # only where both sides are clearly present, so a quiet stretch is not
    # mistaken for a different sound.
    both = (left > 0.2) & (right > 0.2)
    pitch = np.maximum(original_centroid[orig_idx], 1.0) / np.maximum(
        modified_centroid[mod_idx], 1.0
    )
    log_ratio = np.abs(np.log(np.maximum(pitch, 1e-3)))
    pitch_limit, tone_note = _pitch_limit(log_ratio[both])
    pitch_jump = both & (log_ratio > pitch_limit)
    return pitch_jump, tone_note


def _pitch_limit(voiced_logs: np.ndarray) -> tuple[float, str | None]:
    """How far the pitch must move before it is a local edit.

    The same mix at a different volume, or a slightly brighter downmix, stays
    inside one spread. That is not a list of edits. A replaced sound sits in
    its own clump, with a gap under it.
    """
    if voiced_logs.size < 20:
        return float(np.log(1.35)), None
    low = float(np.percentile(voiced_logs, 25))
    high = float(np.percentile(voiced_logs, 75))
    spread = high - low
    separated = False
    if spread >= 0.18:
        mid_lo = low + 0.3 * spread
        mid_hi = low + 0.7 * spread
        middle = float(np.mean((voiced_logs > mid_lo) & (voiced_logs < mid_hi)))
        separated = middle < 0.08
    limit = (low + high) / 2.0 if separated else high + 0.2
    note = None
    if low >= 0.12 and not separated:
        note = (
            "The soundtrack's tone differs throughout. "
            "That overall difference is not listed as separate edits."
        )
    return limit, note


_SYNC_SECONDS = 2.0


def _match_runs(matches: list[tuple[int, int]]) -> list[list[tuple[int, int]]]:
    runs: list[list[tuple[int, int]]] = []
    current: list[tuple[int, int]] = []
    for pair in matches:
        continues = (
            current
            and pair[0] == current[-1][0] + 1
            and pair[1] == current[-1][1] + 1
        )
        if current and not continues:
            runs.append(current)
            current = []
        current.append(pair)
    if current:
        runs.append(current)
    return runs


def _sample_matched_frames(
    original_frames: np.ndarray,
    modified_frames: np.ndarray,
    original_hops: list[_Hop],
    modified_hops: list[_Hop],
    run: list[tuple[int, int]],
    fps: float,
) -> tuple[np.ndarray, np.ndarray, list[tuple[float, float]]]:
    left_parts: list[np.ndarray] = []
    right_parts: list[np.ndarray] = []
    times: list[tuple[float, float]] = []
    for orig_i, mod_i in run:
        o0, o1 = original_hops[orig_i].start, original_hops[orig_i].end
        m0, m1 = modified_hops[mod_i].start, modified_hops[mod_i].end
        a0, a1 = _frame_slice(o0, o1, fps, len(original_frames))
        b0, b1 = _frame_slice(m0, m1, fps, len(modified_frames))
        left = original_frames[a0:a1]
        right = modified_frames[b0:b1]
        count = min(len(left), len(right))
        if count <= 0:
            continue
        left_i = np.linspace(0, len(left) - 1, count).round().astype(int)
        right_i = np.linspace(0, len(right) - 1, count).round().astype(int)
        left_parts.append(left[left_i])
        right_parts.append(right[right_i])
        for k in range(count):
            frac = (k + 0.5) / count
            times.append((o0 + (o1 - o0) * frac, m0 + (m1 - m0) * frac))
    if not left_parts:
        empty = np.zeros((0, FRAME_W, FRAME_H), np.uint8)
        return empty, empty, []
    return np.concatenate(left_parts), np.concatenate(right_parts), times


def _pair_structure(left: np.ndarray, right: np.ndarray, lag: int) -> float | None:
    """Mean picture difference when the modified frames are shifted by `lag`."""
    count = min(len(left), len(right)) - abs(lag)
    if count < 4:
        return None
    if lag >= 0:
        original = left[:count]
        modified = right[lag : lag + count]
    else:
        original = left[-lag : -lag + count]
        modified = right[:count]
    return float(_frame_metrics(original, modified)[0].mean())


def _best_frame_lag(left: np.ndarray, right: np.ndarray, max_lag: int) -> int:
    """Shift, in frames, that makes this stretch line up. Zero when it already does."""
    if max_lag <= 0 or len(left) < 4 or len(right) < 4:
        return 0
    best_lag = 0
    best_score = _pair_structure(left, right, 0)
    if best_score is None:
        return 0
    for lag in range(-max_lag, max_lag + 1):
        if lag == 0:
            continue
        score = _pair_structure(left, right, lag)
        if score is not None and score + 0.02 < best_score:
            best_score = score
            best_lag = lag
    return best_lag


def _apply_frame_lag(
    left: np.ndarray,
    right: np.ndarray,
    times: list[tuple[float, float]],
    lag: int,
) -> tuple[np.ndarray, np.ndarray, list[tuple[float, float]]]:
    count = min(len(left), len(right), len(times)) - abs(lag)
    if count < 1:
        empty = np.zeros((0, FRAME_W, FRAME_H), np.uint8)
        return empty, empty, []
    if lag >= 0:
        paired = [(times[i][0], times[i + lag][1]) for i in range(count)]
        return left[:count], right[lag : lag + count], paired
    paired = [(times[i - lag][0], times[i][1]) for i in range(count)]
    return left[-lag : -lag + count], right[:count], paired


def _picture_bad_frames(
    original_frames: np.ndarray,
    modified_frames: np.ndarray,
    original_hops: list[_Hop],
    modified_hops: list[_Hop],
    matches: list[tuple[int, int]],
    fps: float,
) -> tuple[list[tuple[float, float, bool]], str | None, dict[int, float]]:
    """Per matched frame: original time, modified time, picture differs.

    Each matched stretch is slid by up to a couple of seconds first. If the
    same shot lines up at that shift, the slip is not an edit.
    """
    max_lag = int(round(_SYNC_SECONDS * fps))
    pieces_a: list[np.ndarray] = []
    pieces_b: list[np.ndarray] = []
    times: list[tuple[float, float]] = []
    hop_lag: dict[int, float] = {}
    slipped = False
    for run in _match_runs(matches):
        left, right, run_times = _sample_matched_frames(
            original_frames,
            modified_frames,
            original_hops,
            modified_hops,
            run,
            fps,
        )
        if len(run_times) == 0:
            continue
        lag = _best_frame_lag(left, right, max_lag)
        if lag != 0:
            slipped = True
        lag_s = lag / fps
        for orig_i, _mod_i in run:
            hop_lag[orig_i] = lag_s
        left, right, run_times = _apply_frame_lag(left, right, run_times, lag)
        if len(run_times) == 0:
            continue
        pieces_a.append(left)
        pieces_b.append(right)
        times.extend(run_times)
    if not pieces_a:
        return [], None, hop_lag
    structure, blocks = _frame_metrics(np.concatenate(pieces_a), np.concatenate(pieces_b))
    thr_structure, thr_block = _picture_thresholds(structure, blocks)
    bad = (structure > thr_structure) | (blocks > thr_block)
    rows = [
        (orig_t, mod_t, bool(flag))
        for (orig_t, mod_t), flag in zip(times, bad, strict=True)
    ]
    note = None
    if slipped:
        note = (
            "Some matched shots sit a fraction of a second apart. "
            "Lining them up is not listed as an edit."
        )
    return rows, note, hop_lag


def _frame_metrics(left: np.ndarray, right: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    af = left.astype(np.float32)
    bf = right.astype(np.float32)
    afc = af - af.mean(axis=(1, 2), keepdims=True)
    bfc = bf - bf.mean(axis=(1, 2), keepdims=True)
    structure = np.mean(np.abs(afc - bfc), axis=(1, 2)) / 255.0
    ar = af.reshape(-1, 4, 8, 4, 8)
    br = bf.reshape(-1, 4, 8, 4, 8)
    ar = ar - ar.mean(axis=(2, 4), keepdims=True)
    br = br - br.mean(axis=(2, 4), keepdims=True)
    block = np.mean(np.abs(ar - br), axis=(2, 4)) / 255.0
    return structure, block.max(axis=(1, 2))


def _picture_thresholds(structure: np.ndarray, blocks: np.ndarray) -> tuple[float, float]:
    """How different a frame must be before it counts as an edit.

    Most matched frames are the same shot through a different encode. The
    threshold sits above that typical difference, so grain and a resolution
    change do not become a list of edits.
    """

    def _thr(values: np.ndarray, floor: float, multiple: float) -> float:
        if values.size == 0:
            return floor
        baseline = float(np.percentile(values, 50))
        return max(floor, baseline * multiple)

    return _thr(structure, 0.11, 2.5), _thr(blocks, 0.28, 2.2)


def _runs_of_matches(
    ops: list[tuple[str, int, int]],
) -> list[list[tuple[int, int]]]:
    runs: list[list[tuple[int, int]]] = []
    current: list[tuple[int, int]] = []
    for kind, i, j in ops:
        continues = bool(current) and i == current[-1][0] + 1 and j == current[-1][1] + 1
        if kind == "match" and (not current or continues):
            current.append((i, j))
            continue
        if current:
            runs.append(current)
            current = []
        if kind == "match":
            current.append((i, j))
    if current:
        runs.append(current)
    return runs


def _grid_changes(
    original_hops: list[_Hop],
    modified_hops: list[_Hop],
    run: list[tuple[int, int]],
    picture_rows: list[tuple[float, float, bool]],
    audio_bad: np.ndarray,
    audio_times: list[tuple[float, float]],
    *,
    min_duration: float,
    has_audio: bool,
    fps: float,
) -> list[Change]:
    o0 = original_hops[run[0][0]].start
    o1 = original_hops[run[-1][0]].end
    m0 = modified_hops[run[0][1]].start
    m1 = modified_hops[run[-1][1]].end
    step = 0.1
    count = max(1, int(round((o1 - o0) / step)))
    pic = np.zeros(count, dtype=bool)
    aud = np.zeros(count, dtype=bool)
    half = 0.5 / max(fps, 0.1)
    for orig_t, _mod_t, flag in picture_rows:
        if not flag:
            continue
        paint_from = max(o0, orig_t - half)
        paint_to = min(o1, orig_t + half)
        if paint_to <= o0 or paint_from >= o1:
            continue
        first = min(count - 1, max(0, int((paint_from - o0) / step)))
        last = min(count, max(first + 1, int(np.ceil((paint_to - o0) / step - 1e-9))))
        pic[first:last] = True
    if has_audio:
        for (orig_t, _mod_t), flag in zip(audio_times, audio_bad, strict=False):
            if not flag or orig_t < o0 or orig_t >= o1:
                continue
            index = min(count - 1, int((orig_t - o0) / step))
            aud[index] = True
    pic = _close_short_holes(pic, holes=3)
    aud = _close_short_holes(aud, holes=3)
    changes: list[Change] = []
    index = 0
    while index < count:
        if not pic[index] and not aud[index]:
            index += 1
            continue
        flags = (bool(pic[index]), bool(aud[index]))
        end = index + 1
        while end < count and (bool(pic[end]), bool(aud[end])) == flags:
            end += 1
        t_start = o0 + index * step
        t_end = o0 + end * step
        if t_end - t_start >= min_duration - 1e-6:
            u_start = _map_span(t_start, o0, o1, m0, m1)
            u_end = _map_span(t_end, o0, o1, m0, m1)
            changes.append(
                Change(
                    kind="altered",
                    picture=flags[0],
                    audio=flags[1] and has_audio,
                    original_start=t_start,
                    original_end=min(t_end, o1),
                    modified_start=u_start,
                    modified_end=min(u_end, m1),
                )
            )
        index = end
    return [c for c in changes if c.picture or c.audio]


def _close_short_holes(mask: np.ndarray, holes: int) -> np.ndarray:
    if mask.size == 0 or not mask.any():
        return mask
    out = mask.copy()
    index = 0
    while index < len(out):
        if out[index]:
            index += 1
            continue
        end = index
        while end < len(out) and not out[end]:
            end += 1
        left = index > 0 and out[index - 1]
        right = end < len(out) and out[end]
        if left and right and (end - index) <= holes:
            out[index:end] = True
        index = end
    return out


def _map_span(time: float, o0: float, o1: float, m0: float, m1: float) -> float:
    if o1 <= o0:
        return m0
    return m0 + (m1 - m0) * ((time - o0) / (o1 - o0))


def _audio_similar_span(
    original_rms: np.ndarray,
    original_bands: np.ndarray,
    modified_rms: np.ndarray,
    modified_bands: np.ndarray,
    o0: float,
    o1: float,
    m0: float,
    m1: float,
) -> bool:
    left_rms = _slice_time(original_rms, FEATURE_RATE, o0, o1)
    right_rms = _slice_time(modified_rms, FEATURE_RATE, m0, m1)
    left_b = _slice_time(original_bands, FEATURE_RATE, o0, o1)
    right_b = _slice_time(modified_bands, FEATURE_RATE, m0, m1)
    if left_rms.size == 0 or right_rms.size == 0:
        return True
    left_silent = _level(left_rms) < 0.004
    right_silent = _level(right_rms) < 0.004
    if left_silent != right_silent:
        return False
    count = min(len(left_b), len(right_b))
    if count == 0:
        return True
    left_c = float(_centroids_from_bands(left_b[:count]).mean())
    right_c = float(_centroids_from_bands(right_b[:count]).mean())
    ratio = max(left_c, 1.0) / max(right_c, 1.0)
    return ratio < _PITCH_RATIO and ratio > 1.0 / _PITCH_RATIO


def _changes_from_gaps(
    ops: list[tuple[str, int, int]],
    original: list[_Hop],
    modified: list[_Hop],
    original_rms: np.ndarray,
    original_bands: np.ndarray,
    modified_rms: np.ndarray,
    modified_bands: np.ndarray,
    *,
    has_audio: bool,
    min_duration: float,
) -> list[Change]:
    groups = _group_ops(ops)
    changes: list[Change] = []
    index = 0
    orig_time = original[0].start if original else 0.0
    mod_time = modified[0].start if modified else 0.0
    while index < len(groups):
        kind, bucket = groups[index]
        if kind == "match":
            orig_time = original[bucket[-1][1]].end
            mod_time = modified[bucket[-1][2]].end
            index += 1
            continue
        end = index
        while end < len(groups) and groups[end][0] in {"removed", "added"}:
            end += 1
        block = groups[index:end]
        kinds = {item[0] for item in block}
        if kinds == {"removed", "added"}:
            changes.append(
                _replacement_change(
                    block,
                    original,
                    modified,
                    original_rms,
                    original_bands,
                    modified_rms,
                    modified_bands,
                    has_audio=has_audio,
                )
            )
        elif kinds == {"removed"}:
            removed = [op for _kind, ops_ in block for op in ops_]
            o0 = original[removed[0][1]].start
            o1 = original[removed[-1][1]].end
            changes.append(
                Change(
                    kind="removed",
                    picture=True,
                    audio=has_audio,
                    original_start=o0,
                    original_end=o1,
                    modified_at=mod_time,
                )
            )
        else:
            added = [op for _kind, ops_ in block for op in ops_]
            m0 = modified[added[0][2]].start
            m1 = modified[added[-1][2]].end
            changes.append(
                Change(
                    kind="added",
                    picture=True,
                    audio=has_audio,
                    modified_start=m0,
                    modified_end=m1,
                    original_at=orig_time,
                )
            )
        for block_kind, block_ops in block:
            if block_kind == "removed":
                orig_time = original[block_ops[-1][1]].end
            else:
                mod_time = modified[block_ops[-1][2]].end
        index = end
    return [c for c in changes if _change_duration(c) >= min_duration - 1e-6]


def _replacement_change(
    block: list[tuple[str, list[tuple[str, int, int]]]],
    original: list[_Hop],
    modified: list[_Hop],
    original_rms: np.ndarray,
    original_bands: np.ndarray,
    modified_rms: np.ndarray,
    modified_bands: np.ndarray,
    *,
    has_audio: bool,
) -> Change:
    removed = [op for kind, ops in block if kind == "removed" for op in ops]
    added = [op for kind, ops in block if kind == "added" for op in ops]
    o0 = original[removed[0][1]].start
    o1 = original[removed[-1][1]].end
    m0 = modified[added[0][2]].start
    m1 = modified[added[-1][2]].end
    audio = False
    if has_audio:
        audio = not _audio_similar_span(
            original_rms,
            original_bands,
            modified_rms,
            modified_bands,
            o0,
            o1,
            m0,
            m1,
        )
    return Change(
        kind="altered",
        picture=True,
        audio=audio,
        original_start=o0,
        original_end=o1,
        modified_start=m0,
        modified_end=m1,
    )


def _suppress_alignment_jitter(changes: list[Change]) -> list[Change]:
    """Drop a short add and a short remove that undo each other.

    A one-step alignment slip shows up as a second removed and a second added
    a moment later. Together they are not a new shot.
    """
    drop: set[int] = set()
    for index, left in enumerate(changes):
        if index in drop or left.kind not in {"added", "removed"}:
            continue
        for other in range(index + 1, len(changes)):
            if other in drop:
                continue
            right = changes[other]
            if right.kind not in {"added", "removed"} or right.kind == left.kind:
                continue
            if _jitter_pair(left, right):
                drop.add(index)
                drop.add(other)
                break
    return [change for index, change in enumerate(changes) if index not in drop]


def _jitter_pair(left: Change, right: Change) -> bool:
    left_len = _change_duration(left)
    right_len = _change_duration(right)
    if left_len > 2.5 or right_len > 2.5 or abs(left_len - right_len) > 0.75:
        return False
    left_at = left.original_start if left.original_start is not None else left.original_at
    right_at = right.original_start if right.original_start is not None else right.original_at
    if left_at is None or right_at is None:
        return False
    return abs(left_at - right_at) <= 4.0


def _sort_changes(changes: list[Change]) -> list[Change]:
    def key(change: Change) -> tuple[float, float]:
        orig = change.original_start
        if orig is None:
            orig = change.original_at if change.original_at is not None else 0.0
        mod = change.modified_start
        if mod is None:
            mod = change.modified_at if change.modified_at is not None else 0.0
        return (orig, mod)

    return sorted(changes, key=key)


@dataclass(frozen=True)
class _Shot:
    start: float
    end: float
    mid: int
    signature: _Signature


def _detect_shots(frames: np.ndarray, fps: float) -> list[_Shot]:
    """Split a picture into shots. A cut is a jump, not ordinary motion."""
    count = len(frames)
    if count == 0 or fps <= 0:
        return []
    if count == 1:
        return [_Shot(0.0, 1.0 / fps, 0, signature_for_frames(frames[:1]))]
    left = frames[:-1].astype(np.float32)
    right = frames[1:].astype(np.float32)
    delta = np.mean(np.abs(left - right), axis=(1, 2)) / 255.0
    med = float(np.median(delta))
    mad = float(np.median(np.abs(delta - med))) + 1e-6
    threshold = max(0.22, med + 10 * 1.4826 * mad)
    bounds = [0]
    for index, value in enumerate(delta):
        if value < threshold:
            continue
        previous = float(delta[index - 1]) if index else 0.0
        nxt = float(delta[index + 1]) if index + 1 < len(delta) else 0.0
        if value + 1e-9 >= previous and value + 1e-9 >= nxt:
            bounds.append(index + 1)
    bounds.append(count)
    edges = sorted(set(bounds))
    shots: list[_Shot] = []
    for start, end in zip(edges, edges[1:], strict=False):
        if end <= start:
            continue
        mid = (start + end) // 2
        shots.append(
            _Shot(
                start / fps,
                end / fps,
                mid,
                signature_for_frames(frames[mid : mid + 1]),
            )
        )
    return shots


def _mean_chroma(bands: np.ndarray, start: float, end: float) -> np.ndarray | None:
    chunk = _slice_time(bands, FEATURE_RATE, start, end)
    if chunk.size == 0:
        return None
    mean = np.asarray(chunk, np.float64).mean(axis=0)
    total = float(mean.sum())
    if total <= 1e-8:
        return None
    return mean / total


def _chroma_distance(left: np.ndarray, right: np.ndarray) -> float:
    return 0.5 * float(np.abs(left - right).sum())


def _audio_windows(
    original_bands: np.ndarray,
    modified_bands: np.ndarray,
    original_start: float,
    original_end: float,
    modified_start: float,
    modified_end: float,
) -> list[tuple[float, float, float, float, float]]:
    length = max(original_end - original_start, modified_end - modified_start)
    if length <= 0.05:
        return []
    window = min(1.0, length)
    step = min(0.5, window)
    rows: list[tuple[float, float, float, float, float]] = []
    cursor = 0.0
    while cursor < length - 1e-6:
        stop = min(length, cursor + window)
        if rows and stop - cursor < 0.4:
            break
        original_span = original_end - original_start
        modified_span = modified_end - modified_start
        o0 = original_start + original_span * (cursor / length)
        o1 = original_start + original_span * (stop / length)
        m0 = modified_start + modified_span * (cursor / length)
        m1 = modified_start + modified_span * (stop / length)
        left = _mean_chroma(original_bands, o0, o1)
        right = _mean_chroma(modified_bands, m0, m1)
        if left is not None and right is not None:
            rows.append((o0, o1, m0, m1, _chroma_distance(left, right)))
        cursor += step
    return rows


def _audio_threshold(distances: list[float]) -> tuple[float, str | None]:
    if len(distances) < 8:
        return 0.55, None
    typical = float(np.median(np.array(distances)))
    note = None
    if typical >= 0.4:
        note = (
            "The soundtrack's tone differs throughout. "
            "That overall difference is not listed as separate edits."
        )
    return max(0.55, typical + 0.3), note


def _group_windows(
    windows: list[tuple[float, float, float, float, float]],
    threshold: float,
    min_duration: float,
) -> list[tuple[float, float, float, float]]:
    bad = [row for row in windows if row[4] >= threshold]
    if not bad:
        return []
    spans: list[tuple[float, float, float, float]] = []
    o0, o1, m0, m1, _dist = bad[0]
    for row in bad[1:]:
        if row[0] <= o1 + 0.35:
            o1 = max(o1, row[1])
            m1 = max(m1, row[3])
            continue
        spans.append((o0, o1, m0, m1))
        o0, o1, m0, m1 = row[:4]
    spans.append((o0, o1, m0, m1))
    return [span for span in spans if span[1] - span[0] >= min_duration - 1e-6]


def _picture_inside_shot(
    original_frames: np.ndarray,
    modified_frames: np.ndarray,
    original: _Shot,
    modified: _Shot,
    fps: float,
    min_duration: float,
) -> list[tuple[float, float, float, float]]:
    """Stretches inside one matched shot whose picture actually changed."""
    o_first = int(np.floor(original.start * fps + 1e-6))
    o_last = max(o_first + 1, int(np.ceil(original.end * fps - 1e-6)))
    m_first = int(np.floor(modified.start * fps + 1e-6))
    m_last = max(m_first + 1, int(np.ceil(modified.end * fps - 1e-6)))
    o_last = min(len(original_frames), o_last)
    m_last = min(len(modified_frames), m_last)
    count = min(o_last - o_first, m_last - m_first)
    if count <= 0:
        return []
    left_i = np.linspace(o_first, o_last - 1, count).round().astype(int)
    right_i = np.linspace(m_first, m_last - 1, count).round().astype(int)
    structure, blocks = _frame_metrics(original_frames[left_i], modified_frames[right_i])
    bad = (structure > 0.22) | (blocks > 0.4)
    spans: list[tuple[float, float, float, float]] = []
    index = 0
    while index < count:
        if not bad[index]:
            index += 1
            continue
        end = index + 1
        while end < count and bad[end]:
            end += 1
        o0 = float(left_i[index]) / fps
        o1 = float(left_i[end - 1] + 1) / fps
        m0 = float(right_i[index]) / fps
        m1 = float(right_i[end - 1] + 1) / fps
        if o1 - o0 >= min_duration - 1e-6:
            spans.append((o0, o1, m0, m1))
        index = end
    return spans


def _mute_spans(
    original_rms: np.ndarray,
    modified_rms: np.ndarray,
    original_start: float,
    original_end: float,
    modified_start: float,
    modified_end: float,
    min_duration: float,
) -> list[tuple[float, float, float, float]]:
    """Where the original is audible and the edited file is silent."""
    length = max(original_end - original_start, modified_end - modified_start)
    if length < min_duration or original_rms.size == 0 or modified_rms.size == 0:
        return []
    left_level = max(_level(original_rms), 1e-4)
    right_level = max(_level(modified_rms), 1e-4)
    step = 0.1
    flagged: list[tuple[float, float, float, float]] = []
    cursor = 0.0
    while cursor < length - 1e-6:
        stop = min(length, cursor + step)
        original_span = original_end - original_start
        modified_span = modified_end - modified_start
        o0 = original_start + original_span * (cursor / length)
        o1 = original_start + original_span * (stop / length)
        m0 = modified_start + modified_span * (cursor / length)
        m1 = modified_start + modified_span * (stop / length)
        left = _slice_time(original_rms, FEATURE_RATE, o0, o1)
        right = _slice_time(modified_rms, FEATURE_RATE, m0, m1)
        left_value = float(np.median(left)) / left_level if left.size else 0.0
        right_value = float(np.median(right)) / right_level if right.size else 0.0
        if left_value > 0.4 and right_value < 0.06:
            flagged.append((o0, o1, m0, m1))
        cursor = stop
    if not flagged:
        return []
    spans: list[tuple[float, float, float, float]] = []
    o0, o1, m0, m1 = flagged[0]
    for row in flagged[1:]:
        if row[0] <= o1 + 0.15:
            o1 = row[1]
            m1 = row[3]
            continue
        spans.append((o0, o1, m0, m1))
        o0, o1, m0, m1 = row
    spans.append((o0, o1, m0, m1))
    return [span for span in spans if span[1] - span[0] >= min_duration - 1e-6]


def _diff_shots(
    ops: list[tuple[str, int, int]],
    original_shots: list[_Shot],
    modified_shots: list[_Shot],
    original_frames: np.ndarray,
    modified_frames: np.ndarray,
    original_bands: np.ndarray,
    modified_bands: np.ndarray,
    original_rms: np.ndarray,
    modified_rms: np.ndarray,
    *,
    fps: float,
    has_audio: bool,
    min_duration: float,
    same_max: int,
) -> tuple[list[Change], list[str]]:
    """Scenes missing from the edit, and sound that was muted there."""
    del original_frames, modified_frames, original_bands, modified_bands, fps, same_max
    groups = _group_ops(ops)
    changes: list[Change] = []
    index = 0
    while index < len(groups):
        kind, bucket = groups[index]
        if kind == "match":
            if has_audio:
                for _kind, left, right in bucket:
                    shot_o = original_shots[left]
                    shot_m = modified_shots[right]
                    changes.extend(
                        Change(
                            kind="altered",
                            picture=False,
                            audio=True,
                            original_start=o0,
                            original_end=o1,
                            modified_start=m0,
                            modified_end=m1,
                        )
                        for o0, o1, m0, m1 in _mute_spans(
                            original_rms,
                            modified_rms,
                            shot_o.start,
                            shot_o.end,
                            shot_m.start,
                            shot_m.end,
                            min_duration,
                        )
                    )
            index += 1
            continue
        block: list[tuple[str, list[tuple[str, int, int]]]] = []
        while index < len(groups) and groups[index][0] != "match":
            block.append(groups[index])
            index += 1
        removed = [op for name, ops in block if name == "removed" for op in ops]
        if removed:
            o0 = original_shots[removed[0][1]].start
            o1 = original_shots[removed[-1][1]].end
            anchor = modified_shots[-1].end if modified_shots else 0.0
            following = index
            if following < len(groups) and groups[following][0] == "match":
                anchor = modified_shots[groups[following][1][0][2]].start
            changes.append(
                Change(
                    kind="removed",
                    picture=True,
                    audio=has_audio,
                    original_start=o0,
                    original_end=o1,
                    modified_at=anchor,
                )
            )
    kept = [
        c
        for c in changes
        if (c.picture or c.audio) and _change_duration(c) >= min_duration - 1e-6
    ]
    return _sort_changes(kept), []


def diff_features(
    original_frames: np.ndarray,
    modified_frames: np.ndarray,
    original_rms: np.ndarray,
    modified_rms: np.ndarray,
    original_bands: np.ndarray,
    modified_bands: np.ndarray,
    *,
    fps: float = 4.0,
    hop: float = 0.25,
    min_duration: float = 0.4,
    has_audio: bool = True,
    progress: bool = False,
    original_centroid: np.ndarray | None = None,
    modified_centroid: np.ndarray | None = None,
) -> DiffResult:
    """Find scenes missing from the edit, and sound that was muted there.

    `original_frames` and `modified_frames` are grayscale arrays shaped
    (count, 32, 32), sampled by presentation time. Audio features are mono
    RMS and 6 normalized bands at 10 Hz. A quieter mix is not a mute. Pass
    `has_audio=False` when either side has no audio.
    """
    duration_o = len(original_frames) / fps
    duration_m = len(modified_frames) / fps
    if has_audio:
        original_rms, original_bands = _fit_audio(original_rms, original_bands, duration_o)
        modified_rms, modified_bands = _fit_audio(modified_rms, modified_bands, duration_m)
    notes: list[str] = []
    if has_audio:
        loud_note, _db = _loudness_note(original_rms, modified_rms)
        if loud_note:
            notes.append(loud_note)

    original_shots = _detect_shots(original_frames, fps)
    modified_shots = _detect_shots(modified_frames, fps)
    if progress:
        print(
            f"Shots: {len(original_shots)} original, {len(modified_shots)} modified",
            file=sys.stderr,
            flush=True,
        )
    original_hops = [_Hop(shot.start, shot.end, shot.signature) for shot in original_shots]
    modified_hops = [_Hop(shot.start, shot.end, shot.signature) for shot in modified_shots]
    same_max, _similar_max = calibrate_thresholds(original_hops, modified_hops)
    ops = align_visual(
        original_hops,
        modified_hops,
        same_max=same_max,
        similar_max=_similar_max,
        progress=progress,
    )
    changes, shot_notes = _diff_shots(
        ops,
        original_shots,
        modified_shots,
        original_frames,
        modified_frames,
        original_bands,
        modified_bands,
        original_rms,
        modified_rms,
        fps=fps,
        has_audio=has_audio,
        min_duration=min_duration,
        same_max=same_max,
    )
    notes.extend(shot_notes)
    return DiffResult(changes=changes, notes=notes)


def _estimate_offset(
    ops: list[tuple[str, int, int]],
    original_hops: list[_Hop],
    modified_hops: list[_Hop],
    original_rms: np.ndarray,
    original_bands: np.ndarray,
    modified_rms: np.ndarray,
    modified_bands: np.ndarray,
) -> float:
    lags: list[float] = []
    weights: list[float] = []
    for run in _runs_of_matches(ops):
        if len(run) < 2:
            continue
        o0 = original_hops[run[0][0]].start
        o1 = original_hops[run[-1][0]].end
        m0 = modified_hops[run[0][1]].start
        m1 = modified_hops[run[-1][1]].end
        left = _region_activity(original_rms, original_bands, o0, o1)
        right = _region_activity(modified_rms, modified_bands, m0, m1)
        if left is None or right is None:
            continue
        lag = constant_offset_seconds(left, right, rate=FEATURE_RATE, max_lag_s=_SYNC_SECONDS)
        lags.append(lag)
        weights.append(float(len(run)))
    if not lags:
        return 0.0
    order = np.argsort(lags)
    lags_a = np.array(lags)[order]
    weights_a = np.array(weights)[order]
    half = weights_a.sum() / 2
    acc = 0.0
    for lag, weight in zip(lags_a, weights_a, strict=True):
        acc += float(weight)
        if acc >= half:
            return float(lag)
    return float(lags_a[-1])


def _matched_audio_flags(
    ops: list[tuple[str, int, int]],
    original_hops: list[_Hop],
    modified_hops: list[_Hop],
    original_rms: np.ndarray,
    modified_rms: np.ndarray,
    original_centroid: np.ndarray,
    modified_centroid: np.ndarray,
    *,
    offset_s: float,
    hop_lag: dict[int, float] | None = None,
) -> tuple[list[tuple[float, float]], np.ndarray, str | None]:
    times: list[tuple[float, float]] = []
    lags = hop_lag or {}
    for run in _runs_of_matches(ops):
        o0 = original_hops[run[0][0]].start
        o1 = original_hops[run[-1][0]].end
        m0 = modified_hops[run[0][1]].start
        m1 = modified_hops[run[-1][1]].end
        step = 1.0 / FEATURE_RATE
        t = o0
        while t < o1 - 1e-6:
            u = _map_span(t, o0, o1, m0, m1)
            # The picture slip for this shot. A constant audio delay is applied
            # later, on top of this, and is not itself an edit.
            picture_lag = lags.get(run[0][0], 0.0)
            times.append((t, u + picture_lag))
            t += step
    if not times:
        return [], np.zeros(0, dtype=bool), None
    bad, tone_note = _audio_masks(
        original_rms,
        modified_rms,
        original_centroid,
        modified_centroid,
        times,
        offset_s=offset_s,
    )
    return times, bad, tone_note


def compare_files(
    original: Path,
    modified: Path,
    *,
    ffmpeg: str,
    ffprobe: str,
    hop: float = 0.0,
    fps: float = 4.0,
    min_duration: float = 0.4,
    original_audio: int = 0,
    modified_audio: int = 0,
    progress: bool = True,
) -> tuple[MediaInfo, MediaInfo, DiffResult]:
    original_info = probe(original, ffprobe, audio_index=original_audio)
    modified_info = probe(modified, ffprobe, audio_index=modified_audio)
    step = choose_hop(max(original_info.duration, modified_info.duration), hop)
    original_frames = extract_frames(
        original,
        ffmpeg,
        fps=fps,
        duration=original_info.duration,
        label="original",
        progress=progress,
    )
    modified_frames = extract_frames(
        modified,
        ffmpeg,
        fps=fps,
        duration=modified_info.duration,
        label="modified",
        progress=progress,
    )
    has_audio = original_info.has_audio and modified_info.has_audio
    if original_info.has_audio:
        original_rms, original_bands, original_centroid = extract_audio_features(
            original,
            ffmpeg,
            audio_index=original_audio,
            duration=original_info.duration,
            label="original",
            progress=progress,
        )
    else:
        original_rms = np.zeros(0, np.float32)
        original_bands = np.zeros((0, N_BANDS), np.float32)
        original_centroid = np.zeros(0, np.float32)
    if modified_info.has_audio:
        modified_rms, modified_bands, modified_centroid = extract_audio_features(
            modified,
            ffmpeg,
            audio_index=modified_audio,
            duration=modified_info.duration,
            label="modified",
            progress=progress,
        )
    else:
        modified_rms = np.zeros(0, np.float32)
        modified_bands = np.zeros((0, N_BANDS), np.float32)
        modified_centroid = np.zeros(0, np.float32)
    # One side missing audio: still compare pictures, and don't pretend the
    # missing track is a timeline of tiny edits. format_notes records it.
    result = diff_features(
        original_frames,
        modified_frames,
        original_rms,
        modified_rms,
        original_bands,
        modified_bands,
        fps=fps,
        hop=step,
        min_duration=min_duration,
        has_audio=has_audio,
        progress=progress,
        original_centroid=original_centroid,
        modified_centroid=modified_centroid,
    )
    return original_info, modified_info, result


_STILL_SECONDS = 0.5
_WEB_SCALE = r"scale=trunc(min(960\,iw)/2)*2:-2"


@dataclass(frozen=True)
class ReviewClip:
    change_index: int
    side: str
    medium: str
    start: float
    end: float
    with_audio: bool

    @property
    def filename(self) -> str:
        ext = {"image": "jpg", "video": "mp4", "audio": "m4a"}[self.medium]
        return f"{self.change_index:04d}-{self.side}.{ext}"


@dataclass(frozen=True)
class ReviewAsset:
    change_index: int
    side: str
    medium: str
    href: str
    with_audio: bool = False
    error: str | None = None


def _side_span(change: Change, side: str) -> tuple[float, float] | None:
    if side == "original":
        start, end = change.original_start, change.original_end
    else:
        start, end = change.modified_start, change.modified_end
    if start is None or end is None or end <= start:
        return None
    return start, end


def _review_sides(change: Change) -> list[str]:
    if change.kind == "removed":
        return ["original"]
    if change.kind == "added":
        return ["modified"]
    return ["original", "modified"]


def plan_review_clips(change_index: int, change: Change) -> list[ReviewClip]:
    """Media to extract for one change.

    A picture change shorter than half a second is one frame from each side.
    A longer picture change is a web video. Audio-only changes are audio
    files. A removal or an addition has only the side that was cut or added.
    """
    still = change.picture and _change_duration(change) <= _STILL_SECONDS
    clips: list[ReviewClip] = []
    for side in _review_sides(change):
        span = _side_span(change, side)
        if span is None:
            continue
        start, end = span
        if change.picture:
            medium = "image" if still else "video"
            clips.append(
                ReviewClip(
                    change_index,
                    side,
                    medium,
                    start,
                    end,
                    change.audio and medium == "video",
                )
            )
        if change.audio and (not change.picture or still):
            clips.append(ReviewClip(change_index, side, "audio", start, end, True))
    return clips


def _ffmpeg_seek(start: float) -> tuple[list[str], list[str]]:
    """Fast seek near the cut, then an accurate seek inside that window."""
    start = max(0.0, start)
    pre = min(1.0, start)
    if pre <= 0:
        return [], []
    return ["-ss", f"{start - pre:.3f}"], ["-ss", f"{pre:.3f}"]


def _clip_error(stderr: bytes) -> str:
    text = stderr.decode("utf-8", "replace").strip()
    line = text.splitlines()[-1] if text else "ffmpeg failed"
    return line[:240]


def _extract_clip(
    ffmpeg: str,
    source: Path,
    audio_index: int,
    clip: ReviewClip,
    dest: Path,
) -> str | None:
    if clip.medium == "image":
        seek = (clip.start + clip.end) / 2.0
        tail = ["-frames:v", "1", "-an", "-vf", _WEB_SCALE, "-q:v", "3"]
    else:
        seek = max(0.0, clip.start)
        length = max(0.05, clip.end - clip.start)
        tail = ["-t", f"{length:.3f}"]
        if clip.medium == "audio":
            tail += ["-map", f"0:a:{audio_index}", "-vn", "-c:a", "aac", "-b:a", "128k", "-ac", "2"]
        else:
            tail += [
                "-map",
                "0:v:0",
                "-vf",
                _WEB_SCALE,
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "28",
                "-pix_fmt",
                "yuv420p",
            ]
            if clip.with_audio:
                tail += ["-map", f"0:a:{audio_index}", "-c:a", "aac", "-b:a", "128k", "-ac", "2"]
            else:
                tail += ["-an"]
            tail += ["-movflags", "+faststart"]
    before, after = _ffmpeg_seek(seek)
    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        *before,
        "-i",
        str(source),
        *after,
        *tail,
        str(dest),
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0 or not dest.is_file() or dest.stat().st_size == 0:
        if dest.is_file():
            dest.unlink()
        return _clip_error(proc.stderr or b"")
    return None


def _extract_review_media(
    directory: Path,
    original: MediaInfo,
    modified: MediaInfo,
    result: DiffResult,
    *,
    ffmpeg: str,
    workers: int,
    progress: bool,
) -> list[ReviewAsset]:
    planned: list[ReviewClip] = []
    for index, change in enumerate(result.changes, start=1):
        planned.extend(plan_review_clips(index, change))
    media = directory / "media"
    media.mkdir(exist_ok=True)
    for child in media.iterdir():
        if child.is_file():
            child.unlink()
    if not planned:
        return []
    total = len(planned)
    counter = {"n": 0}
    lock = threading.Lock()

    def run(clip: ReviewClip) -> ReviewAsset:
        source_info = original if clip.side == "original" else modified
        try:
            error = _extract_clip(
                ffmpeg,
                Path(source_info.path),
                source_info.audio_index,
                clip,
                media / clip.filename,
            )
        except OSError as exc:
            error = str(exc)
        with lock:
            counter["n"] += 1
            if progress:
                print(
                    f"Extracting {counter['n']} of {total}: {clip.filename}",
                    file=sys.stderr,
                    flush=True,
                )
        return ReviewAsset(
            clip.change_index,
            clip.side,
            clip.medium,
            f"media/{clip.filename}",
            with_audio=clip.with_audio,
            error=error,
        )

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return list(pool.map(run, planned))


def _asset_markup(asset: ReviewAsset) -> str:
    label = "Original" if asset.side == "original" else "Modified"
    if asset.error:
        return (
            f"<figure><figcaption>{label}</figcaption>"
            f'<p class="miss">{escape(asset.error)}</p></figure>'
        )
    href = escape(asset.href, quote=True)
    if asset.medium == "image":
        body = f'<img src="{href}" alt="{label}">'
    elif asset.medium == "audio":
        body = f'<audio controls preload="none" src="{href}"></audio>'
    else:
        heard = "1" if asset.with_audio else "0"
        body = (
            "<video controls playsinline loop muted preload=\"metadata\" "
            f'data-audio="{heard}" src="{href}"></video>'
        )
    return f"<figure><figcaption>{label}</figcaption>{body}</figure>"


def _blocks_for(assets: list[ReviewAsset]) -> str:
    blocks: list[str] = []
    for medium in ("image", "video", "audio"):
        group = [asset for asset in assets if asset.medium == medium]
        if not group:
            continue
        group.sort(key=lambda asset: asset.side != "original")
        single = " single" if len({asset.side for asset in group}) < 2 else ""
        paired = medium == "video" and any(asset.error is None for asset in group)
        pair = " data-pair" if paired else ""
        figures = "".join(_asset_markup(asset) for asset in group)
        sound = _sound_bar(group) if medium == "video" else ""
        blocks.append(f'<div class="pair{single}"{pair}>{figures}{sound}</div>')
    return "".join(blocks)


def _sound_bar(assets: list[ReviewAsset]) -> str:
    videos = [asset for asset in assets if asset.medium == "video" and asset.error is None]
    if len(videos) < 2 or not any(asset.with_audio for asset in videos):
        return ""
    buttons = []
    for position, asset in enumerate(videos):
        label = "Original" if asset.side == "original" else "Modified"
        buttons.append(f'<button type="button" data-hear="{position}">{label}</button>')
    buttons.append('<button type="button" data-hear="none">Mute</button>')
    return '<div class="sound">' + "".join(buttons) + "</div>"


def _change_section(index: int, change: Change, assets: list[ReviewAsset]) -> str:
    heading = escape(f"{index}. {_change_heading(change)}")
    rows = "<br>".join(escape(row) for row in _change_rows(change))
    when = f'<p class="when">{rows}</p>' if rows else ""
    return f'<article id="c{index}"><h2>{heading}</h2>{when}{_blocks_for(assets)}</article>'


def render_review_html(
    original: MediaInfo,
    modified: MediaInfo,
    result: DiffResult,
    header_notes: list[str],
    assets: list[ReviewAsset],
) -> str:
    """A single page that plays each change."""
    title = f"{Path(original.path).stem} vs {Path(modified.path).stem}"
    by_change: dict[int, list[ReviewAsset]] = {}
    for asset in assets:
        by_change.setdefault(asset.change_index, []).append(asset)
    notes = [*header_notes, *result.notes]
    note_html = ""
    if notes:
        items = "".join(f"<li>{escape(note)}</li>" for note in notes)
        note_html = f"<h2>Not counted as edits</h2><ul>{items}</ul>"
    if result.changes:
        links = []
        for index, change in enumerate(result.changes, start=1):
            label = escape(f"{index}. {_change_heading(change)}")
            links.append(f'<a href="#c{index}">{label}</a>')
        nav = "<nav>" + "".join(links) + "</nav>"
        sections = "".join(
            _change_section(index, change, by_change.get(index, []))
            for index, change in enumerate(result.changes, start=1)
        )
        count = f"<p>{len(result.changes)} changes.</p>"
    else:
        nav = ""
        sections = "<p>No picture or audio changes.</p>"
        count = ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<style>
:root {{ color-scheme: dark; }}
body {{ margin: 0; font: 16px/1.45 system-ui, sans-serif; background: #141414; color: #eee; }}
main {{ max-width: 1100px; margin: 0 auto; padding: 24px 20px 80px; }}
h1 {{ font-size: 1.4rem; }}
.files {{ color: #bbb; word-break: break-all; }}
nav {{ display: flex; flex-direction: column; gap: 4px; margin: 24px 0; }}
nav {{ max-height: 240px; overflow: auto; }}
nav a {{ color: #9cf; }}
article {{ border-top: 1px solid #333; padding: 28px 0; }}
.when {{ color: #bbb; }}
.pair {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; align-items: start; }}
.pair.single {{ grid-template-columns: minmax(0, 640px); }}
figure {{ margin: 0; }}
figcaption {{ margin-bottom: 6px; color: #ccc; }}
video, img {{ width: 100%; height: auto; background: #000; }}
audio {{ width: 100%; }}
.sound {{ grid-column: 1 / -1; display: flex; gap: 8px; }}
button {{ background: #2a2a2a; color: #eee; border: 1px solid #555; padding: 6px 10px; }}
.miss {{ color: #f99; }}
@media (max-width: 720px) {{
  .pair {{ grid-template-columns: 1fr; }}
}}
</style>
</head>
<body>
<main>
<h1>{escape(title)}</h1>
<p class="files">Original {escape(original.path)}<br>Modified {escape(modified.path)}</p>
<p>Picture changes play together, muted, while the card is on screen.
Original and Modified turn on that side's sound.
Audio changes are separate players.
A removal or an addition shows only the side that changed.</p>
{note_html}
{count}
{nav}
{sections}
</main>
<script>
const pairs = document.querySelectorAll("[data-pair]");
function videosOf(pair) {{
  return [...pair.querySelectorAll("video")];
}}
function restart(videos) {{
  videos.forEach((video) => {{ video.currentTime = 0; }});
  videos.forEach((video) => {{ video.play().catch(() => {{}}); }});
}}
const observer = new IntersectionObserver((entries) => {{
  entries.forEach((entry) => {{
    const videos = videosOf(entry.target);
    if (entry.isIntersecting) {{
      restart(videos);
    }} else {{
      videos.forEach((video) => video.pause());
    }}
  }});
}}, {{ threshold: 0.55 }});
pairs.forEach((pair) => {{
  observer.observe(pair);
  pair.querySelectorAll("[data-hear]").forEach((button) => {{
    button.addEventListener("click", () => {{
      const which = button.getAttribute("data-hear");
      videosOf(pair).forEach((video, index) => {{
        video.muted = which === "none" || String(index) !== which;
      }});
    }});
  }});
}});
setInterval(() => {{
  pairs.forEach((pair) => {{
    const playing = videosOf(pair).filter((video) => !video.paused && video.duration);
    if (playing.length < 2) return;
    const loopAt = Math.min(...playing.map((video) => video.duration));
    if (!Number.isFinite(loopAt) || loopAt <= 0) return;
    const ahead = Math.max(...playing.map((video) => video.currentTime));
    if (ahead >= loopAt - 0.08) {{
      restart(videosOf(pair));
      return;
    }}
    const behind = Math.min(...playing.map((video) => video.currentTime));
    if (ahead - behind > 0.15) {{
      playing.forEach((video) => {{ video.currentTime = behind; }});
    }}
  }});
}}, 250);
</script>
</body>
</html>
"""


def write_review(
    directory: Path,
    original: MediaInfo,
    modified: MediaInfo,
    result: DiffResult,
    header_notes: list[str],
    *,
    ffmpeg: str,
    workers: int = 4,
    progress: bool = True,
) -> Path:
    """Write report.txt, the clips, and index.html. Returns the page path."""
    directory = directory.expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    text = format_report(original, modified, result, format_notes_text=header_notes)
    (directory / "report.txt").write_text(text, encoding="utf-8")
    assets = _extract_review_media(
        directory,
        original,
        modified,
        result,
        ffmpeg=ffmpeg,
        workers=workers,
        progress=progress,
    )
    page = directory / "index.html"
    page.write_text(
        render_review_html(original, modified, result, header_notes, assets),
        encoding="utf-8",
    )
    return page


def _result_json(
    original: MediaInfo,
    modified: MediaInfo,
    result: DiffResult,
    header_notes: list[str],
) -> dict[str, object]:
    return {
        "original": asdict(original),
        "modified": asdict(modified),
        "notes": [*header_notes, *result.notes],
        "changes": [change.to_json() for change in result.changes],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "List picture and audio edits between an original video and a modified one. "
            "Resolution, runtime, and audio layout are noted once, not as edits."
        )
    )
    parser.add_argument("original", type=Path, help="Original video file")
    parser.add_argument("modified", type=Path, help="Modified video file")
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=None,
        help=(
            "Report folder, or a .txt path to skip the browser page "
            "(default: '<original> vs <modified>' in the current directory)"
        ),
    )
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="Also print the full report in the terminal",
    )
    parser.add_argument(
        "--json",
        type=Path,
        default=None,
        help="Also write a JSON report to this path",
    )
    parser.add_argument(
        "--hop",
        type=float,
        default=0.0,
        help="Alignment step in seconds (default: 0.25, 0.5, or 1 based on duration)",
    )
    parser.add_argument(
        "--min-duration",
        type=float,
        default=0.5,
        help="Ignore edits shorter than this many seconds (default 0.5)",
    )
    parser.add_argument(
        "--fps",
        type=float,
        default=4.0,
        help="Picture sample rate used for comparison (default 4)",
    )
    parser.add_argument("--ffmpeg", default=None, help="Path to ffmpeg")
    parser.add_argument("--ffprobe", default=None, help="Path to ffprobe")
    parser.add_argument(
        "--original-audio",
        type=int,
        default=0,
        help="Audio stream to compare in the original, counting from 0",
    )
    parser.add_argument(
        "--modified-audio",
        type=int,
        default=0,
        help="Audio stream to compare in the modified file, counting from 0",
    )
    parser.add_argument(
        "--quiet-progress",
        action="store_true",
        help="Do not print decode progress",
    )
    args = parser.parse_args(argv)

    original = args.original.expanduser().resolve()
    modified = args.modified.expanduser().resolve()
    if not original.is_file():
        print(f"Original file not found: {original}", file=sys.stderr)
        return 2
    if not modified.is_file():
        print(f"Modified file not found: {modified}", file=sys.stderr)
        return 2
    if args.hop < 0 or args.min_duration < 0 or args.fps <= 0:
        print("hop and min-duration must be >= 0, and fps must be > 0.", file=sys.stderr)
        return 2

    ffmpeg = find_tool("ffmpeg", args.ffmpeg)
    ffprobe = find_tool("ffprobe", args.ffprobe)
    original_info, modified_info, result = compare_files(
        original,
        modified,
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        hop=args.hop,
        fps=args.fps,
        min_duration=args.min_duration,
        original_audio=args.original_audio,
        modified_audio=args.modified_audio,
        progress=not args.quiet_progress,
    )
    header = format_notes(original_info, modified_info)
    report = format_report(original_info, modified_info, result, format_notes_text=header)
    text_only = args.output is not None and args.output.suffix.lower() == ".txt"
    if text_only:
        report_path = args.output.expanduser().resolve()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(report, encoding="utf-8")
    else:
        directory = (
            args.output if args.output is not None else default_report_dir(original, modified)
        )
        report_path = write_review(
            directory,
            original_info,
            modified_info,
            result,
            header,
            ffmpeg=ffmpeg,
            progress=not args.quiet_progress,
        )
    sys.stdout.write(format_summary(original_info, modified_info, result, report_path, header))
    if args.stdout:
        sys.stdout.write(report)
    if args.json is not None:
        payload = _result_json(original_info, modified_info, result, header)
        args.json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"Wrote {args.json}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
