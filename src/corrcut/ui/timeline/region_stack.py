"""Vertical stacking for timeline regions that overlap in time.

Each lane is shared by the effects that change it. A region keeps one band for
its whole span: the split is chosen from everything it overlaps, and it does
not step taller or shorter where those neighbors start and end. Visual edits
split the video lane only. Audio edits split the audio lane only. A skip takes
part in both, and when its video band sits on the bottom of the video lane its
shape continues through the gutter and down the audio lane.
"""

from __future__ import annotations

from dataclasses import dataclass

from corrcut.domain.operation import OperationType, is_audio_operation
from corrcut.ui.timeline.timeline_lanes import (
    REGION_PAD_Y,
    TimelineLane,
    lane_y_band,
)

# Space between stacked bands so each layer stays readable.
STACK_GAP = 2.0


@dataclass(frozen=True)
class StackRegion:
    region_id: str
    op_type: OperationType
    start_s: float
    end_s: float
    order: int = 0
    suggestion: bool = False


@dataclass(frozen=True)
class StackSlice:
    """One vertical band of a region, in seconds and scene Y."""

    start_s: float
    end_s: float
    top: float
    bottom: float


def affects_video(op_type: OperationType) -> bool:
    return not is_audio_operation(op_type)


def affects_audio(op_type: OperationType) -> bool:
    return op_type == OperationType.SKIP or is_audio_operation(op_type)


def layout_region_stacks(
    regions: list[StackRegion] | tuple[StackRegion, ...],
    *,
    lane_height: float,
) -> dict[str, tuple[StackSlice, ...]]:
    """Return the visible slices for each region at this lane height."""
    normalized = [_normalized(region) for region in regions if region.region_id]
    if not normalized:
        return {}

    video_top, video_bottom = _content_edges(TimelineLane.VIDEO, lane_height)
    audio_top, audio_bottom = _content_edges(TimelineLane.AUDIO, lane_height)
    skip_top, skip_bottom = _content_edges(TimelineLane.SKIP, lane_height)
    video_slots = _assign_slots(
        [region for region in normalized if affects_video(region.op_type)],
        skips_on_top=False,
    )
    audio_slots = _assign_slots(
        [region for region in normalized if affects_audio(region.op_type)],
        skips_on_top=True,
    )

    result: dict[str, tuple[StackSlice, ...]] = {}
    for region in normalized:
        video_band = _band_for(
            region,
            video_slots,
            lane_top=video_top,
            lane_bottom=video_bottom,
            outer_top=skip_top,
            outer_bottom=None,
        )
        audio_band = _band_for(
            region,
            audio_slots,
            lane_top=audio_top,
            lane_bottom=audio_bottom,
            outer_top=None,
            outer_bottom=skip_bottom,
        )
        bridged = _bridge_skip(
            video_band,
            audio_band,
            video_bottom=video_bottom,
            audio_top=audio_top,
        )
        slices: list[StackSlice] = []
        if bridged is not None:
            top, bottom = bridged
            slices.append(StackSlice(region.start_s, region.end_s, top, bottom))
        else:
            if video_band is not None:
                top, bottom = video_band
                slices.append(StackSlice(region.start_s, region.end_s, top, bottom))
            if audio_band is not None:
                top, bottom = audio_band
                slices.append(StackSlice(region.start_s, region.end_s, top, bottom))
        result[region.region_id] = tuple(slices)
    return result


def _normalized(region: StackRegion) -> StackRegion:
    start = min(region.start_s, region.end_s)
    end = max(region.start_s, region.end_s)
    if start == region.start_s and end == region.end_s:
        return region
    return StackRegion(
        region.region_id,
        region.op_type,
        start,
        end,
        region.order,
        suggestion=region.suggestion,
    )


def _content_edges(lane: TimelineLane, lane_height: float) -> tuple[float, float]:
    top, height = lane_y_band(lane, lane_height=lane_height)
    pad_y = 2.0 if lane is TimelineLane.SKIP else REGION_PAD_Y
    pad = min(pad_y, height / 4.0)
    return top + pad, top + height - pad


def _overlaps(left: StackRegion, right: StackRegion) -> bool:
    return left.start_s < right.end_s and right.start_s < left.end_s


def _components(regions: list[StackRegion]) -> list[list[StackRegion]]:
    remaining = {region.region_id: region for region in regions}
    groups: list[list[StackRegion]] = []
    for region in regions:
        if region.region_id not in remaining:
            continue
        group: list[StackRegion] = []
        stack = [region]
        del remaining[region.region_id]
        while stack:
            current = stack.pop()
            group.append(current)
            for other_id in list(remaining):
                other = remaining[other_id]
                if _overlaps(current, other):
                    del remaining[other_id]
                    stack.append(other)
        groups.append(group)
    return groups


def _slot_sort_key(region: StackRegion, *, skips_on_top: bool) -> tuple[int, int, float]:
    """Lower rank draws higher in the lane. Suggestions sit under committed edits."""
    if skips_on_top:
        if region.op_type == OperationType.SKIP:
            rank = 0
        elif region.suggestion:
            rank = 2
        else:
            rank = 1
    else:
        rank = 1 if region.op_type == OperationType.SKIP else 0
    return (rank, region.order, region.start_s)


def _assign_slots(
    regions: list[StackRegion],
    *,
    skips_on_top: bool,
) -> dict[str, tuple[int, int]]:
    """Map region id to (slot, slot_count). Slot 0 is the top of the lane."""
    assigned: dict[str, tuple[int, int]] = {}
    for group in _components(regions):
        ordered = sorted(
            group,
            key=lambda region: _slot_sort_key(region, skips_on_top=skips_on_top),
        )
        slots: dict[str, int] = {}
        for region in ordered:
            used = {
                slots[other.region_id]
                for other in group
                if other.region_id in slots and _overlaps(region, other)
            }
            slot = 0
            while slot in used:
                slot += 1
            slots[region.region_id] = slot
        count = max(slots.values(), default=0) + 1
        for region_id, slot in slots.items():
            assigned[region_id] = (slot, count)
    return assigned


def _band_for(
    region: StackRegion,
    slots: dict[str, tuple[int, int]],
    *,
    lane_top: float,
    lane_bottom: float,
    outer_top: float | None,
    outer_bottom: float | None,
) -> tuple[float, float] | None:
    placement = slots.get(region.region_id)
    if placement is None:
        return None
    slot, count = placement
    top, bottom = _slot_band(lane_top, lane_bottom, count, slot)
    # A skip alone on a lane keeps the inset used by a full skip span.
    if count == 1 and region.op_type == OperationType.SKIP:
        if outer_top is not None:
            top = outer_top
        if outer_bottom is not None:
            bottom = outer_bottom
    return top, bottom


def _slot_band(
    top: float,
    bottom: float,
    count: int,
    index: int,
    *,
    gap: float = STACK_GAP,
) -> tuple[float, float]:
    if count <= 1:
        return top, bottom
    span = max(1.0, bottom - top)
    slot = span / count
    y0 = top + index * slot
    y1 = y0 + slot
    if slot <= gap + 1.0:
        return y0, y1
    if index > 0:
        y0 += gap / 2.0
    if index < count - 1:
        y1 -= gap / 2.0
    return y0, y1


def _bridge_skip(
    video_band: tuple[float, float] | None,
    audio_band: tuple[float, float] | None,
    *,
    video_bottom: float,
    audio_top: float,
) -> tuple[float, float] | None:
    """Join a skip that owns the bottom of video and the top of audio."""
    if video_band is None or audio_band is None:
        return None
    video_top, video_end = video_band
    audio_start, audio_bottom = audio_band
    if abs(video_end - video_bottom) > 0.05:
        return None
    if abs(audio_start - audio_top) > 0.05:
        return None
    return video_top, audio_bottom
