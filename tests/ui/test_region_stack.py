"""Stacking geometry for overlapping timeline regions."""

import pytest

from corrcut.domain.operation import OperationType
from corrcut.ui.timeline.region_stack import StackRegion, layout_region_stacks
from corrcut.ui.timeline.timeline_lanes import (
    LANE_HEIGHT,
    TimelineLane,
    audio_top_for,
    lane_rect,
)


def _region(
    region_id: str,
    op_type: OperationType,
    start: float,
    end: float,
    order: int,
) -> StackRegion:
    return StackRegion(region_id, op_type, start, end, order)


def test_lone_regions_fill_their_own_lane() -> None:
    laid = layout_region_stacks(
        [
            _region("cover", OperationType.COVER, 1.0, 4.0, 0),
            _region("mute", OperationType.MUTE, 1.0, 4.0, 1),
            _region("skip", OperationType.SKIP, 8.0, 10.0, 2),
        ],
        lane_height=LANE_HEIGHT,
    )
    cover = lane_rect(TimelineLane.VIDEO, 1.0, 4.0, pps=10.0, scroll_x=0.0)
    mute = lane_rect(TimelineLane.AUDIO, 1.0, 4.0, pps=10.0, scroll_x=0.0)
    skip = lane_rect(TimelineLane.SKIP, 8.0, 10.0, pps=10.0, scroll_x=0.0)
    assert laid["cover"][0].top == pytest.approx(cover.top())
    assert laid["cover"][0].bottom == pytest.approx(cover.bottom())
    assert laid["mute"][0].top == pytest.approx(mute.top())
    assert laid["mute"][0].bottom == pytest.approx(mute.bottom())
    assert len(laid["skip"]) == 1
    assert laid["skip"][0].top == pytest.approx(skip.top())
    assert laid["skip"][0].bottom == pytest.approx(skip.bottom())


def test_overlapping_visuals_split_only_the_video_lane() -> None:
    laid = layout_region_stacks(
        [
            _region("cover", OperationType.COVER, 1.0, 5.0, 0),
            _region("blur", OperationType.BLUR, 1.0, 5.0, 1),
        ],
        lane_height=LANE_HEIGHT,
    )
    cover, blur = laid["cover"][0], laid["blur"][0]
    audio_top = audio_top_for(LANE_HEIGHT)
    assert cover.bottom < blur.top
    assert blur.bottom < audio_top
    assert cover.top < audio_top
    assert abs((cover.bottom - cover.top) - (blur.bottom - blur.top)) < 0.1


def test_skip_with_cover_keeps_cover_on_top_and_reaches_audio() -> None:
    laid = layout_region_stacks(
        [
            _region("skip", OperationType.SKIP, 2.0, 6.0, 0),
            _region("cover", OperationType.COVER, 2.0, 6.0, 1),
        ],
        lane_height=LANE_HEIGHT,
    )
    cover = laid["cover"][0]
    skip = laid["skip"]
    audio_top = audio_top_for(LANE_HEIGHT)
    skip_rect = lane_rect(TimelineLane.SKIP, 2.0, 6.0, pps=10.0, scroll_x=0.0)
    assert len(skip) == 1
    assert cover.bottom <= skip[0].top
    assert cover.bottom < audio_top
    assert skip[0].top > cover.top
    assert skip[0].bottom == pytest.approx(skip_rect.bottom())
    assert skip[0].bottom > audio_top


def test_skip_with_mute_splits_the_audio_lane_only() -> None:
    laid = layout_region_stacks(
        [
            _region("skip", OperationType.SKIP, 1.0, 4.0, 0),
            _region("mute", OperationType.MUTE, 1.0, 4.0, 1),
        ],
        lane_height=LANE_HEIGHT,
    )
    skip = laid["skip"][0]
    mute = laid["mute"][0]
    video = lane_rect(TimelineLane.VIDEO, 1.0, 4.0, pps=10.0, scroll_x=0.0)
    audio_top = audio_top_for(LANE_HEIGHT)
    assert len(laid["skip"]) == 1
    assert skip.top < video.bottom()
    assert skip.bottom > audio_top
    assert skip.bottom < mute.top
    assert mute.top >= audio_top


def test_partial_overlap_keeps_one_solid_band() -> None:
    laid = layout_region_stacks(
        [
            _region("cover", OperationType.COVER, 0.0, 10.0, 0),
            _region("blur", OperationType.BLUR, 4.0, 6.0, 1),
        ],
        lane_height=LANE_HEIGHT,
    )
    cover = laid["cover"]
    blur = laid["blur"]
    assert len(cover) == 1
    assert len(blur) == 1
    assert cover[0].start_s == pytest.approx(0.0)
    assert cover[0].end_s == pytest.approx(10.0)
    assert blur[0].start_s == pytest.approx(4.0)
    assert blur[0].end_s == pytest.approx(6.0)
    full = lane_rect(TimelineLane.VIDEO, 0.0, 1.0, pps=10.0, scroll_x=0.0)
    assert cover[0].top == pytest.approx(full.top())
    assert cover[0].bottom < full.bottom()
    assert cover[0].bottom <= blur[0].top
    assert abs((cover[0].bottom - cover[0].top) - (blur[0].bottom - blur[0].top)) < 0.1


def test_suggestions_stack_under_a_mute_and_with_each_other() -> None:
    laid = layout_region_stacks(
        [
            _region("mute", OperationType.MUTE, 1.0, 4.0, 0),
            StackRegion("sug-a", OperationType.MUTE, 1.0, 4.0, 1, suggestion=True),
            StackRegion("sug-b", OperationType.MUTE, 2.0, 5.0, 2, suggestion=True),
        ],
        lane_height=LANE_HEIGHT,
    )
    mute = laid["mute"][0]
    first = laid["sug-a"][0]
    second = laid["sug-b"][0]
    audio = lane_rect(TimelineLane.AUDIO, 1.0, 4.0, pps=10.0, scroll_x=0.0)
    assert len(laid["mute"]) == 1
    assert len(laid["sug-a"]) == 1
    assert len(laid["sug-b"]) == 1
    assert mute.top == pytest.approx(audio.top())
    assert mute.bottom <= first.top
    assert first.bottom <= second.top
    assert second.bottom == pytest.approx(audio.bottom())
    assert first.start_s == pytest.approx(1.0)
    assert first.end_s == pytest.approx(4.0)
    assert second.start_s == pytest.approx(2.0)
    assert second.end_s == pytest.approx(5.0)


def test_staggered_cover_skip_and_mute_stay_solid() -> None:
    laid = layout_region_stacks(
        [
            _region("cover", OperationType.COVER, 1.0, 3.0, 0),
            _region("skip", OperationType.SKIP, 2.0, 4.0, 1),
            _region("mute", OperationType.MUTE, 3.0, 5.0, 2),
        ],
        lane_height=LANE_HEIGHT,
    )
    cover = laid["cover"][0]
    skip = laid["skip"][0]
    mute = laid["mute"][0]
    video = lane_rect(TimelineLane.VIDEO, 1.0, 3.0, pps=10.0, scroll_x=0.0)
    audio = lane_rect(TimelineLane.AUDIO, 3.0, 5.0, pps=10.0, scroll_x=0.0)
    audio_top = audio_top_for(LANE_HEIGHT)

    assert len(laid["cover"]) == 1
    assert len(laid["skip"]) == 1
    assert len(laid["mute"]) == 1
    assert (cover.start_s, cover.end_s) == (pytest.approx(1.0), pytest.approx(3.0))
    assert (skip.start_s, skip.end_s) == (pytest.approx(2.0), pytest.approx(4.0))
    assert (mute.start_s, mute.end_s) == (pytest.approx(3.0), pytest.approx(5.0))

    assert cover.top == pytest.approx(video.top())
    assert cover.bottom < video.bottom()
    assert cover.bottom < audio_top
    assert skip.top >= cover.bottom
    assert skip.bottom > audio_top
    assert skip.bottom < audio.bottom()
    assert mute.top >= audio_top
    assert mute.top >= skip.bottom
    assert mute.bottom == pytest.approx(audio.bottom())
