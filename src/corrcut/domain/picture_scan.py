"""Cached nudity and gore frame scores for one source file.

The record stores detections above the lowest score the UI can ask for, not the
suggestions shown for one threshold. A later scan replays it when the file,
sample rate, and model files are unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Lowest picture or gore score the suggestions panel can request.
SCORE_FLOOR = 0.05
# Bump when sampled detections can no longer be replayed by the current scorer.
PICTURE_SCAN_DETECTOR = "nudenet320_gore_v1"
PICTURE_SCAN_VERSION = 1


def clamped_picture_fps(value: float) -> float:
    """Sample rate actually used when extracting frames."""
    return max(0.25, min(8.0, float(value)))


@dataclass(frozen=True)
class PictureScanDetection:
    class_name: str
    score: float
    box: tuple[float, float, float, float]


@dataclass(frozen=True)
class PictureScanFrame:
    time_s: float
    width: float
    height: float
    detections: tuple[PictureScanDetection, ...] = ()
    gore_score: float | None = None


@dataclass
class PictureScanCache:
    """Raw picture scan tied to a source fingerprint, sample rate, and models."""

    fingerprint: dict[str, object] = field(default_factory=dict)
    picture_fps: float = 2.0
    gore_scanned: bool = False
    picture_model: dict[str, object] = field(default_factory=dict)
    gore_model: dict[str, object] | None = None
    frames: list[PictureScanFrame] = field(default_factory=list)
    detector: str = PICTURE_SCAN_DETECTOR

    def to_json(self) -> dict[str, Any]:
        return {
            "picture_scan_version": PICTURE_SCAN_VERSION,
            "detector": self.detector,
            "fingerprint": dict(self.fingerprint),
            "picture_fps": float(self.picture_fps),
            "gore_scanned": bool(self.gore_scanned),
            "picture_model": dict(self.picture_model),
            "gore_model": dict(self.gore_model) if self.gore_model else None,
            "frames": [_frame_to_json(frame) for frame in self.frames],
        }

    @classmethod
    def from_json(cls, data: dict[str, Any] | None) -> PictureScanCache | None:
        if not data:
            return None
        try:
            version = int(data.get("picture_scan_version", 0))
        except (TypeError, ValueError):
            return None
        if version != PICTURE_SCAN_VERSION:
            return None
        detector = str(data.get("detector") or "")
        if detector != PICTURE_SCAN_DETECTOR:
            return None
        fp_raw = data.get("fingerprint", {})
        fingerprint = dict(fp_raw) if isinstance(fp_raw, dict) else {}
        model_raw = data.get("picture_model", {})
        if not isinstance(model_raw, dict) or not model_raw:
            return None
        gore_raw = data.get("gore_model")
        gore_model = dict(gore_raw) if isinstance(gore_raw, dict) and gore_raw else None
        try:
            picture_fps = float(data.get("picture_fps", 2.0))
        except (TypeError, ValueError):
            return None
        frames_raw = data.get("frames", [])
        frames: list[PictureScanFrame] = []
        if isinstance(frames_raw, list):
            for row in frames_raw:
                frame = _frame_from_json(row)
                if frame is not None:
                    frames.append(frame)
        return cls(
            fingerprint=fingerprint,
            picture_fps=picture_fps,
            gore_scanned=bool(data.get("gore_scanned", False)),
            picture_model=dict(model_raw),
            gore_model=gore_model,
            frames=frames,
            detector=detector,
        )

    def covers(
        self,
        fingerprint: dict[str, object],
        *,
        picture_fps: float,
        gore_enabled: bool,
        picture_model: dict[str, object] | None,
        gore_model: dict[str, object] | None,
    ) -> bool:
        """True when this record can answer a scan with these settings."""
        from corrcut.domain.relink import fingerprint_matches

        if self.detector != PICTURE_SCAN_DETECTOR:
            return False
        if not fingerprint_matches(self.fingerprint, fingerprint):
            return False
        if abs(float(self.picture_fps) - float(picture_fps)) > 1e-4:
            return False
        if not model_stamp_matches(self.picture_model, picture_model):
            return False
        if gore_enabled:
            if not self.gore_scanned:
                return False
            if not model_stamp_matches(self.gore_model, gore_model):
                return False
        return True


def model_stamp_matches(
    stored: dict[str, object] | None,
    current: dict[str, object] | None,
) -> bool:
    """True when both stamps name the same model file size."""
    if not stored or not current:
        return False
    if stored.get("name") != current.get("name"):
        return False
    try:
        return int(stored.get("size", -1)) == int(current.get("size", -2))
    except (TypeError, ValueError):
        return False


def _frame_to_json(frame: PictureScanFrame) -> dict[str, Any]:
    row: dict[str, Any] = {
        "time_s": float(frame.time_s),
        "width": float(frame.width),
        "height": float(frame.height),
        "detections": [
            {
                "class_name": item.class_name,
                "score": float(item.score),
                "box": [float(value) for value in item.box],
            }
            for item in frame.detections
        ],
    }
    if frame.gore_score is not None:
        row["gore_score"] = float(frame.gore_score)
    return row


def _frame_from_json(raw: object) -> PictureScanFrame | None:
    if not isinstance(raw, dict):
        return None
    try:
        time_s = float(raw["time_s"])
        width = float(raw["width"])
        height = float(raw["height"])
    except (KeyError, TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    detections: list[PictureScanDetection] = []
    rows = raw.get("detections", [])
    if isinstance(rows, list):
        for item in rows:
            detection = _detection_from_json(item)
            if detection is not None:
                detections.append(detection)
    gore_score: float | None = None
    if "gore_score" in raw and raw.get("gore_score") is not None:
        try:
            gore_score = float(raw["gore_score"])
        except (TypeError, ValueError):
            return None
    return PictureScanFrame(
        time_s=time_s,
        width=width,
        height=height,
        detections=tuple(detections),
        gore_score=gore_score,
    )


def _detection_from_json(raw: object) -> PictureScanDetection | None:
    if not isinstance(raw, dict):
        return None
    box = raw.get("box")
    if not isinstance(box, list) or len(box) != 4:
        return None
    try:
        return PictureScanDetection(
            class_name=str(raw["class_name"]),
            score=float(raw["score"]),
            box=(float(box[0]), float(box[1]), float(box[2]), float(box[3])),
        )
    except (KeyError, TypeError, ValueError):
        return None
