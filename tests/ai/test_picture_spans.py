"""Nudity span mapping without a model or video file."""

from corrcut.ai.picture_spans import (
    FrameDetection,
    PictureHit,
    category_for_detections,
    merge_picture_hits,
)


def test_exposed_breast_maps_to_female_nudity() -> None:
    category, label, class_name, score, box, classes = category_for_detections(
        [FrameDetection("FEMALE_BREAST_EXPOSED", 0.8, (10, 20, 30, 40))],
        width=100,
        height=100,
        min_score=0.45,
    )
    assert category == "female_nudity"
    assert label == "Female Nudity"
    assert class_name == "FEMALE_BREAST_EXPOSED"
    assert score == 0.8
    assert classes == "FEMALE_BREAST_EXPOSED"
    assert 0 <= box["x"] < 1
    assert box["width"] > 0


def test_male_genitalia_maps_to_male_nudity() -> None:
    category, label, *_rest = category_for_detections(
        [FrameDetection("MALE_GENITALIA_EXPOSED", 0.8, (0, 0, 20, 20))],
        width=100,
        height=80,
        min_score=0.45,
    )
    assert category == "male_nudity"
    assert label == "Male Nudity"


def test_buttocks_use_the_face_in_frame() -> None:
    category, *_rest = category_for_detections(
        [
            FrameDetection("BUTTOCKS_EXPOSED", 0.9, (10, 10, 20, 20)),
            FrameDetection("FACE_MALE", 0.6, (40, 10, 10, 10)),
        ],
        width=100,
        height=100,
        min_score=0.45,
    )
    assert category == "male_nudity"


def test_buttocks_without_a_face_stay_ungendered() -> None:
    category, label, *_rest = category_for_detections(
        [FrameDetection("BUTTOCKS_EXPOSED", 0.9, (10, 10, 20, 20))],
        width=100,
        height=100,
        min_score=0.45,
    )
    assert category == "other"
    assert label == "Nudity"


def test_bare_male_chest_is_immodesty_not_female_nudity() -> None:
    category, label, *_rest = category_for_detections(
        [
            FrameDetection("FEMALE_BREAST_EXPOSED", 0.8, (10, 20, 30, 20)),
            FrameDetection("FACE_MALE", 0.7, (40, 10, 12, 12)),
        ],
        width=100,
        height=100,
        min_score=0.45,
    )
    assert category == "male_immodesty"
    assert label == "Male Immodesty"


def test_male_breast_class_is_male_immodesty() -> None:
    category, label, *_rest = category_for_detections(
        [FrameDetection("MALE_BREAST_EXPOSED", 0.8, (10, 20, 30, 20))],
        width=100,
        height=100,
        min_score=0.45,
    )
    assert category == "male_immodesty"
    assert label == "Male Immodesty"


def test_covered_breast_is_female_immodesty() -> None:
    category, label, *_rest = category_for_detections(
        [FrameDetection("FEMALE_BREAST_COVERED", 0.8, (10, 20, 20, 20))],
        width=100,
        height=100,
        min_score=0.45,
    )
    assert category == "female_immodesty"
    assert label == "Female Immodesty"


def test_exposed_buttocks_stay_nudity_beside_a_covered_breast() -> None:
    category, *_rest = category_for_detections(
        [
            FrameDetection("BUTTOCKS_EXPOSED", 0.9, (10, 10, 20, 20)),
            FrameDetection("FEMALE_BREAST_COVERED", 0.9, (40, 10, 20, 20)),
        ],
        width=100,
        height=100,
        min_score=0.45,
    )
    assert category == "other"


def test_weak_or_frame_filling_boxes_are_ignored() -> None:
    """The 320n model false-fires just above 0.45, often on a huge box."""
    weak_buttocks = category_for_detections(
        [FrameDetection("BUTTOCKS_EXPOSED", 0.57, (6, 29, 35, 65))],
        width=100,
        height=100,
        min_score=0.45,
    )
    full_frame = category_for_detections(
        [FrameDetection("FEMALE_GENITALIA_EXPOSED", 0.48, (0, 0, 98, 99))],
        width=100,
        height=100,
        min_score=0.45,
    )
    full_height = category_for_detections(
        [FrameDetection("MALE_GENITALIA_EXPOSED", 0.65, (48, 29, 20, 71))],
        width=100,
        height=100,
        min_score=0.45,
    )
    assert weak_buttocks is None
    assert full_frame is None
    assert full_height is None


def test_low_score_and_unrelated_body_parts_are_ignored() -> None:
    low_score = category_for_detections(
        [FrameDetection("FEMALE_BREAST_EXPOSED", 0.2, (0, 0, 10, 10))],
        width=50,
        height=50,
        min_score=0.45,
    )
    feet = category_for_detections(
        [
            FrameDetection("FEET_EXPOSED", 0.99, (0, 0, 10, 10)),
            FrameDetection("ARMPITS_EXPOSED", 0.99, (20, 0, 10, 10)),
        ],
        width=50,
        height=50,
        min_score=0.45,
    )
    assert low_score is None
    assert feet is None


def test_male_and_female_immodesty_in_one_frame() -> None:
    category, label, *_rest = category_for_detections(
        [
            FrameDetection("FEMALE_BREAST_COVERED", 0.99, (0, 0, 10, 10)),
            FrameDetection("MALE_BREAST_EXPOSED", 0.99, (20, 0, 10, 10)),
        ],
        width=50,
        height=50,
        min_score=0.45,
    )
    assert category == "male_female_immodesty"
    assert label == "Male & Female Immodesty"


def test_nearby_hits_of_one_category_become_one_span() -> None:
    hits = [
        PictureHit(1.0, "female_nudity", "Female Nudity", "FEMALE_BREAST_EXPOSED", 0.5, {}, "A"),
        PictureHit(2.0, "female_nudity", "Female Nudity", "FEMALE_BREAST_EXPOSED", 0.9, {}, "A"),
        PictureHit(8.0, "male_nudity", "Male Nudity", "MALE_GENITALIA_EXPOSED", 0.6, {}, "B"),
    ]
    spans = merge_picture_hits(hits, sample_s=1.0, duration_s=20.0)
    assert len(spans) == 2
    assert spans[0].category == "female_nudity"
    assert spans[0].start_s == 0.5
    assert spans[0].score == 0.9
    assert spans[1].category == "male_nudity"
    assert spans[1].start_s == 7.5


def test_gore_and_nudity_on_the_same_frame_stay_separate() -> None:
    hits = [
        PictureHit(1.0, "female_nudity", "Female Nudity", "FEMALE_BREAST_EXPOSED", 0.8, {}, "A"),
        PictureHit(1.0, "gore", "Gore", "NSFL", 0.7, {}, "NSFL"),
        PictureHit(1.5, "gore", "Gore", "NSFL", 0.6, {}, "NSFL"),
    ]
    spans = merge_picture_hits(hits, sample_s=0.5, duration_s=20.0)
    assert [span.category for span in spans] == ["female_nudity", "gore"]
    assert spans[1].start_s == 0.5
    assert spans[1].score == 0.7
