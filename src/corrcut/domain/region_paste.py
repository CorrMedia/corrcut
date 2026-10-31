"""Copy a timeline edit and place the duplicate at the playhead."""

from __future__ import annotations

import uuid
from copy import deepcopy
from dataclasses import replace
from typing import Any

from corrcut.domain.operation import Operation, OperationScope, TimeRange
from corrcut.domain.time_point import TimePoint

# Same floor as timeline drags. Duplicates shorter than this are not pasted.
MIN_PASTE_DURATION_S = 0.05


def pasted_range(
    start_s: float,
    end_s: float,
    playhead_s: float,
    media_end_s: float,
    *,
    min_duration_s: float = MIN_PASTE_DURATION_S,
) -> tuple[float, float] | None:
    """Place ``[start_s, end_s]`` so it starts at the playhead and keeps its length.

    When the copy would run past the media, it slides earlier so the whole
    region still fits. A region longer than the media is clamped to the media.
    """
    duration = float(end_s) - float(start_s)
    if duration < min_duration_s:
        return None
    media_end = max(0.0, float(media_end_s))
    if media_end < min_duration_s:
        return None
    if duration >= media_end:
        return (0.0, media_end)
    playhead = min(max(0.0, float(playhead_s)), media_end)
    start = playhead
    if start + duration > media_end:
        start = media_end - duration
    return (start, start + duration)


def duplicate_operation(
    source: Operation,
    playhead_s: float,
    *,
    sample_rate: int,
    media_end_s: float,
    min_duration_s: float = MIN_PASTE_DURATION_S,
) -> Operation | None:
    """Return a new operation with the source edit placed at ``playhead_s``.

    Spatial poses keep their offset from the region, including poses that sit
    outside the enable window. The source operation is left unchanged.
    """
    old_start = float(source.time_range.start.seconds)
    old_end = float(source.time_range.end.seconds)
    placed = pasted_range(
        old_start,
        old_end,
        playhead_s,
        media_end_s,
        min_duration_s=min_duration_s,
    )
    if placed is None:
        return None
    rate = sample_rate if sample_rate > 0 else 48000
    start_tp = TimePoint.from_seconds_float(placed[0], rate)
    end_tp = TimePoint.from_seconds_float(placed[1], rate)
    if end_tp.seconds <= start_tp.seconds:
        return None
    params = deepcopy(source.params)
    _retime_box_keyframes(
        params,
        old_start,
        old_end - old_start,
        float(start_tp.seconds),
        float(end_tp.seconds) - float(start_tp.seconds),
    )
    return replace(
        source,
        id=str(uuid.uuid4()),
        source="user",
        scope=OperationScope(
            stream_index=source.scope.stream_index,
            channels=list(source.scope.channels),
        ),
        time_range=TimeRange(start=start_tp, end=end_tp),
        params=params,
        categories=list(source.categories),
    )


def _retime_box_keyframes(
    params: dict[str, Any],
    old_start: float,
    old_duration: float,
    new_start: float,
    new_duration: float,
) -> None:
    raw = params.get("box_keyframes")
    if not isinstance(raw, list) or old_duration <= 1e-9:
        return
    scale = new_duration / old_duration
    shifted: list[Any] = []
    for item in raw:
        if not isinstance(item, dict) or "seconds" not in item:
            shifted.append(item)
            continue
        row = dict(item)
        try:
            seconds = float(row["seconds"])
        except (TypeError, ValueError):
            shifted.append(row)
            continue
        row["seconds"] = new_start + (seconds - old_start) * scale
        shifted.append(row)
    params["box_keyframes"] = shifted
