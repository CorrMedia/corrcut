"""Placing a copied timeline region at the playhead."""

from __future__ import annotations

from corrcut.domain.operation import Operation, OperationType
from corrcut.domain.region_paste import duplicate_operation, pasted_range
from corrcut.domain.spatial_keyframes import (
    SpatialKeyframe,
    set_spatial_keyframes,
    spatial_keyframes,
)
from corrcut.domain.time_point import TimePoint


def _box(x: float) -> dict[str, float]:
    return {"x": x, "y": 0.2, "width": 0.3, "height": 0.3}


def _cover(start: float, end: float) -> Operation:
    return Operation.create(
        OperationType.COVER,
        -1,
        [],
        TimePoint.from_seconds_float(start, 48000),
        TimePoint.from_seconds_float(end, 48000),
    )


def test_pasted_range_keeps_duration_at_the_playhead() -> None:
    assert pasted_range(2.0, 5.0, 10.0, 120.0) == (10.0, 13.0)


def test_pasted_range_slides_back_to_stay_inside_the_media() -> None:
    assert pasted_range(2.0, 5.0, 119.0, 120.0) == (117.0, 120.0)


def test_pasted_range_clamps_when_the_region_is_longer_than_the_media() -> None:
    assert pasted_range(0.0, 10.0, 5.0, 4.0) == (0.0, 4.0)


def test_pasted_range_rejects_a_span_that_cannot_fit() -> None:
    assert pasted_range(1.0, 1.01, 0.0, 120.0) is None
    assert pasted_range(0.0, 3.0, 0.0, 0.01) is None


def test_duplicate_copies_the_edit_and_leaves_the_source_alone() -> None:
    source = Operation.create(
        OperationType.VOLUME,
        1,
        ["FL", "FR"],
        TimePoint.from_seconds_float(2.0, 48000),
        TimePoint.from_seconds_float(5.0, 48000),
        params={"gain": 0.4},
        source="ai",
        description="duck the line",
        severity=3,
        categories=["profanity"],
    )
    source.enabled = False
    cloned = duplicate_operation(source, 10.0, sample_rate=48000, media_end_s=120.0)
    assert cloned is not None
    assert cloned.id != source.id
    assert cloned.type == OperationType.VOLUME
    assert cloned.source == "user"
    assert cloned.enabled is False
    assert cloned.description == "duck the line"
    assert cloned.severity == 3
    assert cloned.categories == ["profanity"]
    assert cloned.scope.stream_index == 1
    assert cloned.scope.channels == ["FL", "FR"]
    assert cloned.params["gain"] == 0.4
    assert float(cloned.time_range.start.seconds) == 10.0
    assert float(cloned.time_range.end.seconds) == 13.0

    cloned.params["gain"] = 0.1
    cloned.description = "changed"
    assert source.params["gain"] == 0.4
    assert source.description == "duck the line"
    assert source.source == "ai"
    assert float(source.time_range.start.seconds) == 2.0


def test_duplicate_shifts_spatial_poses_with_the_region() -> None:
    source = _cover(10.0, 17.0)
    set_spatial_keyframes(
        source,
        [
            SpatialKeyframe(8.0, _box(0.1)),
            SpatialKeyframe(13.0, _box(0.4)),
            SpatialKeyframe(19.0, _box(0.8)),
        ],
    )
    cloned = duplicate_operation(source, 30.0, sample_rate=48000, media_end_s=120.0)
    assert cloned is not None
    copied = spatial_keyframes(cloned)
    assert [round(kf.seconds, 3) for kf in copied] == [28.0, 33.0, 39.0]
    assert [kf.box["x"] for kf in copied] == [0.1, 0.4, 0.8]
    assert [round(kf.seconds, 3) for kf in spatial_keyframes(source)] == [8.0, 13.0, 19.0]


def test_duplicate_keeps_endpoint_poses_on_the_new_region() -> None:
    source = _cover(2.0, 5.0)
    set_spatial_keyframes(
        source,
        [
            SpatialKeyframe(2.0, _box(0.2)),
            SpatialKeyframe(5.0, _box(0.7)),
        ],
    )
    cloned = duplicate_operation(source, 10.0, sample_rate=48000, media_end_s=120.0)
    assert cloned is not None
    copied = spatial_keyframes(cloned)
    assert [round(kf.seconds, 3) for kf in copied] == [10.0, 13.0]
    assert [kf.box["x"] for kf in copied] == [0.2, 0.7]
