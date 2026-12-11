"""Rebuild picture suggestions from a saved scan. No model runtime."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

from corrcut.ai.gore_detect import GORE_CATEGORY, gore_hit_from_probs, gore_model_stamp
from corrcut.ai.picture_spans import (
    FrameDetection,
    PictureHit,
    PictureSpan,
    category_for_detections,
    merge_picture_hits,
)
from corrcut.domain.ai_suggestion import AiSuggestion, DetectionSettings, DetectionSource
from corrcut.domain.operation import TimeRange
from corrcut.domain.picture_scan import PictureScanCache, clamped_picture_fps
from corrcut.domain.project import Project
from corrcut.domain.time_point import TimePoint
from corrcut.io.picture_cache import (
    delete_picture_scan_cache,
    load_picture_scan_cache,
    save_picture_scan_cache,
)


def suggestions_from_picture_scan(
    scan: PictureScanCache,
    settings: DetectionSettings,
    *,
    stream_index: int,
    duration_seconds: float | None,
) -> list[AiSuggestion]:
    """Apply the current score thresholds to *scan* and merge hits into spans."""
    hits = hits_from_picture_scan(scan, settings)
    spans = merge_picture_hits(
        hits,
        sample_s=1.0 / clamped_picture_fps(scan.picture_fps),
        duration_s=duration_seconds,
    )
    action = settings.picture_action
    return [
        _suggestion_from_span(span, stream_index=stream_index, picture_action=action)
        for span in spans
    ]


def hits_from_picture_scan(
    scan: PictureScanCache,
    settings: DetectionSettings,
) -> list[PictureHit]:
    """Keep detections that clear the requested nudity and gore scores."""
    hits: list[PictureHit] = []
    min_score = float(settings.picture_min_score)
    gore_min = float(settings.gore_min_score)
    for frame in scan.frames:
        detections = [
            FrameDetection(item.class_name, item.score, item.box) for item in frame.detections
        ]
        mapped = category_for_detections(
            detections,
            width=frame.width,
            height=frame.height,
            min_score=min_score,
        )
        if mapped is not None:
            category, label, class_name, score, box, classes = mapped
            hits.append(
                PictureHit(
                    time_s=frame.time_s,
                    category=category,
                    label=label,
                    class_name=class_name,
                    score=score,
                    box=box,
                    classes=classes,
                )
            )
        if settings.gore_enabled and frame.gore_score is not None:
            gore_hit = gore_hit_from_probs(
                frame.time_s,
                (frame.gore_score, 0.0, 0.0),
                min_score=gore_min,
            )
            if gore_hit is not None:
                hits.append(gore_hit)
    return hits


def reusable_picture_scan(
    project: Project,
    settings: DetectionSettings,
    cache_dir: Path | None,
) -> PictureScanCache | None:
    """Return a saved scan that covers this request, or None when a new scan is required."""
    if project.source is None:
        return None
    from corrcut.ai.picture_detect import picture_model_stamp

    fingerprint = project.source.fingerprint
    fps = clamped_picture_fps(settings.picture_fps)
    picture_stamp = picture_model_stamp(cache_dir)
    gore_stamp = gore_model_stamp(cache_dir) if settings.gore_enabled else None

    def covers(scan: PictureScanCache | None) -> bool:
        return scan is not None and scan.covers(
            fingerprint,
            picture_fps=fps,
            gore_enabled=settings.gore_enabled,
            picture_model=picture_stamp,
            gore_model=gore_stamp,
        )

    scan = project.picture_scan if covers(project.picture_scan) else None
    if scan is None and cache_dir is not None:
        loaded = load_picture_scan_cache(cache_dir, fingerprint)
        if covers(loaded):
            scan = loaded
    if scan is None:
        return None
    if cache_dir is not None:
        save_picture_scan_cache(cache_dir, scan)
    return scan


def clear_reusable_picture_scan(
    project: Project,
    cache_dir: Path | None,
    target: str,
) -> tuple[str, bool]:
    """Drop the project scan, the disk scan, or both.

    *target* is ``project``, ``disk``, or ``all``. The disk file is the one
    ``reusable_picture_scan`` loads for this media. Returns the status text
    and whether ``project.picture_scan`` changed.
    """
    if target not in {"project", "disk", "all"}:
        raise ValueError(target)
    if project.source is None:
        return "Open media before clearing the picture scan cache.", False

    project_changed = False
    if target in {"project", "all"} and project.picture_scan is not None:
        project.picture_scan = None
        project_changed = True
    disk_removed = False
    if target in {"disk", "all"} and cache_dir is not None:
        disk_removed = delete_picture_scan_cache(cache_dir, project.source.fingerprint)

    if target == "project":
        if project_changed:
            return "Cleared the saved picture scan.", True
        return "This project has no saved picture scan.", False
    if target == "disk":
        if not disk_removed:
            return "No picture scan disk cache for this media.", False
        if project.picture_scan is not None:
            return (
                "Cleared the picture scan disk cache. This project still has a saved scan.",
                False,
            )
        return "Cleared the picture scan disk cache.", False
    if project_changed and disk_removed:
        return "Cleared the saved picture scan and its disk cache.", True
    if project_changed:
        return "Cleared the saved picture scan. There was no disk cache.", True
    if disk_removed:
        return "Cleared the picture scan disk cache. This project had no saved scan.", False
    return "Picture scan cache was already empty.", False


def _suggestion_from_span(
    span: PictureSpan,
    *,
    stream_index: int,
    picture_action: str,
) -> AiSuggestion:
    is_gore = span.category == GORE_CATEGORY
    return AiSuggestion.create(
        stream_index=stream_index,
        time_range=TimeRange(
            start=TimePoint(Fraction(round(span.start_s * 1000), 1000)),
            end=TimePoint(Fraction(round(span.end_s * 1000), 1000)),
        ),
        matched_word=span.label,
        matched_term=span.category,
        transcript_phrase=span.classes,
        confidence=span.score,
        whisper_probability=span.score,
        alignment_quality="good",
        category=span.category,
        detection_source=DetectionSource.PICTURE.value,
        picture_action="" if is_gore else picture_action,
        box=None if is_gore else span.box,
    )
