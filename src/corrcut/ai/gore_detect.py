"""Score sampled frames for gore with the OwenElliott safety classifier.

NSFL is gore. NSFW and SFW are ignored so nudity stays on NudeNet. The ONNX
graph already normalizes and softmaxes; callers pass 0–255 RGB pixels.
"""

from __future__ import annotations

import shutil
import urllib.request
from collections.abc import Callable
from pathlib import Path

from corrcut.ai.picture_spans import PictureHit
from corrcut.domain.corr_categories import option_for_category_id

MODEL_URL = (
    "https://huggingface.co/OwenElliott/image-safety-classifier-m/"
    "resolve/main/onnx/image-safety-classifier-m.onnx"
)
MODEL_NAME = "image-safety-classifier-m.onnx"
MIN_MODEL_BYTES = 1_000_000
INPUT_SIZE = 224
LABELS = ("NSFL", "NSFW", "SFW")
NSFL_INDEX = 0
GORE_CATEGORY = "gore"


def gore_label() -> str:
    option = option_for_category_id(GORE_CATEGORY)
    return option.label if option is not None else "Gore"


def nsfl_score(probs: object) -> float:
    """Return the NSFL probability from a length-3 softmax vector."""
    values = list(probs)  # type: ignore[arg-type]
    if len(values) <= NSFL_INDEX:
        return 0.0
    return float(values[NSFL_INDEX])


def gore_hit_from_probs(
    time_s: float,
    probs: object,
    *,
    min_score: float,
) -> PictureHit | None:
    """Build a Gore hit when NSFL clears ``min_score``. NSFW and SFW never hit."""
    score = nsfl_score(probs)
    if score < float(min_score):
        return None
    return PictureHit(
        time_s=time_s,
        category=GORE_CATEGORY,
        label=gore_label(),
        class_name="NSFL",
        score=score,
        box={},
        classes="NSFL",
    )


def gore_model_path(cache_dir: Path | None) -> Path:
    root = cache_dir if cache_dir is not None else Path.home() / ".cache" / "corrcut"
    return root / "models" / MODEL_NAME


def gore_model_stamp(cache_dir: Path | None) -> dict[str, object] | None:
    """Name and size of the gore model on disk, or None when it is not usable."""
    path = gore_model_path(cache_dir)
    if not cached_gore_model_ok(path):
        return None
    return {"name": MODEL_NAME, "size": path.stat().st_size}


def ensure_gore_model(
    cache_dir: Path | None,
    *,
    progress: Callable[[int, str], None] | None = None,
) -> Path:
    dest = gore_model_path(cache_dir)
    if cached_gore_model_ok(dest):
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    if progress is not None:
        progress(5, "Downloading gore model…")
    _download_gore_model(dest)
    return dest


def cached_gore_model_ok(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size < MIN_MODEL_BYTES:
        return False
    with path.open("rb") as handle:
        head = handle.read(64)
    return not _is_html(head)


def onnx_gore_payload_ok(payload: bytes) -> bool:
    """Reject HTML login pages and other short downloads that are not ONNX."""
    return len(payload) >= MIN_MODEL_BYTES and not _is_html(payload)


def open_gore_session(model_path: Path) -> tuple[object, str]:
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


def gore_nsfl_file(session: object, input_name: str, path: Path) -> float:
    """Return the NSFL probability for one image. Does not apply a threshold."""
    import numpy as np
    from PIL import Image

    image = (
        Image.open(path)
        .convert("RGB")
        .resize(
            (INPUT_SIZE, INPUT_SIZE),
            Image.Resampling.BILINEAR,
        )
    )
    pixels = np.asarray(image, dtype=np.float32).transpose(2, 0, 1)[np.newaxis]
    outputs = session.run(None, {input_name: pixels})  # type: ignore[attr-defined]
    return nsfl_score(outputs[0][0])


def score_gore_file(
    session: object,
    input_name: str,
    path: Path,
    *,
    time_s: float,
    min_score: float,
) -> PictureHit | None:
    score = gore_nsfl_file(session, input_name, path)
    return gore_hit_from_probs(time_s, (score,), min_score=min_score)


def _download_gore_model(dest: Path) -> None:
    model_path = dest.with_suffix(dest.suffix + ".part")
    request = urllib.request.Request(MODEL_URL, headers={"User-Agent": "corrcut"})
    try:
        with (
            urllib.request.urlopen(request, timeout=180) as response,
            model_path.open("wb") as handle,
        ):
            shutil.copyfileobj(response, handle)
        payload = model_path.read_bytes()
        if not onnx_gore_payload_ok(payload):
            raise RuntimeError("Downloaded gore model was not an ONNX file.")
    except OSError as exc:
        model_path.unlink(missing_ok=True)
        raise RuntimeError(f"Could not download the gore model: {exc}") from exc
    model_path.replace(dest)


def _is_html(payload: bytes) -> bool:
    head = payload.lstrip()
    return head.startswith(b"<!DOCTYPE") or head.lower().startswith(b"<html")
