"""Turn body-part detections into nudity spans. No model runtime."""

from __future__ import annotations

from dataclasses import dataclass

from corrcut.domain.corr_categories import option_for_category_id

# Exposed anatomy is nudity. A bare male chest and covered breasts, genitals,
# buttocks, or belly are immodesty. Feet and armpits are not.
FEMALE_EXPOSED = frozenset({"FEMALE_BREAST_EXPOSED", "FEMALE_GENITALIA_EXPOSED"})
MALE_EXPOSED = frozenset({"MALE_GENITALIA_EXPOSED"})
AMBIGUOUS_EXPOSED = frozenset({"BUTTOCKS_EXPOSED", "ANUS_EXPOSED"})
EXPOSED_CLASSES = FEMALE_EXPOSED | MALE_EXPOSED | AMBIGUOUS_EXPOSED
MALE_IMMODEST = frozenset({"MALE_BREAST_EXPOSED"})
FEMALE_IMMODEST = frozenset({"FEMALE_BREAST_COVERED", "FEMALE_GENITALIA_COVERED"})
AMBIGUOUS_IMMODEST = frozenset({"BUTTOCKS_COVERED", "BELLY_EXPOSED"})
IMMODESTY_CLASSES = MALE_IMMODEST | FEMALE_IMMODEST | AMBIGUOUS_IMMODEST
CONSIDERED_CLASSES = EXPOSED_CLASSES | IMMODESTY_CLASSES

NUDITY_GAP_S = 2.0
NUDITY_PAD_S = 0.5

# 320n scores clothed hips, shadows, and whole frames in the band just above
# the user's minimum. These classes need extra confidence, and a box that
# fills the frame is not a body part unless the score is very high.
CLASS_SCORE_LIFT = {
    "FEMALE_BREAST_EXPOSED": 0.10,
    "FEMALE_GENITALIA_EXPOSED": 0.30,
    "MALE_GENITALIA_EXPOSED": 0.30,
    "BUTTOCKS_EXPOSED": 0.25,
    "ANUS_EXPOSED": 0.25,
    "MALE_BREAST_EXPOSED": 0.15,
    "FEMALE_BREAST_COVERED": 0.20,
    "FEMALE_GENITALIA_COVERED": 0.20,
    "BUTTOCKS_COVERED": 0.20,
    "BELLY_EXPOSED": 0.25,
}
MAX_BOX_AREA = 0.40
MAX_BOX_HEIGHT = 0.85
HUGE_BOX_SCORE = 0.85


@dataclass(frozen=True)
class FrameDetection:
    class_name: str
    score: float
    box: tuple[float, float, float, float]


@dataclass(frozen=True)
class PictureHit:
    """One sampled frame that cleared the nudity threshold."""

    time_s: float
    category: str
    label: str
    class_name: str
    score: float
    box: dict[str, float]
    classes: str


@dataclass(frozen=True)
class PictureSpan:
    start_s: float
    end_s: float
    category: str
    label: str
    class_name: str
    score: float
    box: dict[str, float]
    classes: str


def category_for_detections(
    detections: list[FrameDetection],
    *,
    width: float,
    height: float,
    min_score: float,
) -> tuple[str, str, str, float, dict[str, float], str] | None:
    """Map one frame to a catalog id, label, top class, score, box, and class list.

    Exposed genitals, breasts, and buttocks are nudity. A bare male chest,
    including a female-breast box on a male face, and covered breasts, genitals,
    buttocks, or belly are immodesty. Nudity wins when both are in the frame.
    """
    if width <= 0 or height <= 0:
        return None
    kept = [
        hit
        for hit in detections
        if hit.class_name in CONSIDERED_CLASSES
        and hit.score >= _required_score(hit.class_name, min_score)
        and _box_is_plausible(hit, width, height)
    ]
    nudity = [hit for hit in kept if _is_nudity(hit, detections, min_score)]
    if nudity:
        category, label = _nudity_category(detections, nudity, min_score)
        return _labeled(nudity, category, label, width, height)
    immodest = [hit for hit in kept if _is_immodesty(hit, detections, min_score)]
    if not immodest:
        return None
    category, label = _immodesty_category(detections, immodest, min_score)
    return _labeled(immodest, category, label, width, height)


def merge_picture_hits(
    hits: list[PictureHit],
    *,
    sample_s: float,
    gap_s: float = NUDITY_GAP_S,
    pad_s: float = NUDITY_PAD_S,
    duration_s: float | None = None,
) -> list[PictureSpan]:
    """Join nearby hits of the same category into one review span."""
    if not hits:
        return []
    ordered = sorted(hits, key=lambda hit: (hit.time_s, hit.category))
    groups: list[list[PictureHit]] = [[ordered[0]]]
    for hit in ordered[1:]:
        current = groups[-1]
        same = hit.category == current[-1].category and hit.time_s - current[-1].time_s <= gap_s
        if same:
            current.append(hit)
        else:
            groups.append([hit])
    spans: list[PictureSpan] = []
    step = max(sample_s, 0.05)
    for group in groups:
        best = max(group, key=lambda hit: hit.score)
        start = max(0.0, group[0].time_s - pad_s)
        end = group[-1].time_s + step + pad_s
        if duration_s is not None and duration_s > 0:
            end = min(end, duration_s)
        if end <= start:
            end = start + step
        spans.append(
            PictureSpan(
                start_s=start,
                end_s=end,
                category=best.category,
                label=best.label,
                class_name=best.class_name,
                score=best.score,
                box=dict(best.box),
                classes=best.classes,
            )
        )
    return spans


def _is_misread_male_chest(
    hit: FrameDetection,
    detections: list[FrameDetection],
    min_score: float,
) -> bool:
    """320n calls a bare male chest a female breast. A male face corrects it."""
    return (
        hit.class_name == "FEMALE_BREAST_EXPOSED" and _face_gender(detections, min_score) == "male"
    )


def _is_nudity(hit: FrameDetection, detections: list[FrameDetection], min_score: float) -> bool:
    if hit.class_name not in EXPOSED_CLASSES:
        return False
    return not _is_misread_male_chest(hit, detections, min_score)


def _is_immodesty(hit: FrameDetection, detections: list[FrameDetection], min_score: float) -> bool:
    return hit.class_name in IMMODESTY_CLASSES or _is_misread_male_chest(hit, detections, min_score)


def _nudity_category(
    detections: list[FrameDetection],
    hits: list[FrameDetection],
    min_score: float,
) -> tuple[str, str]:
    gender = _gender(detections, hits, min_score)
    if gender == "female":
        return "female_nudity", _catalog_label("female_nudity", "Female Nudity")
    if gender == "male":
        return "male_nudity", _catalog_label("male_nudity", "Male Nudity")
    return "other", "Nudity"


def _immodesty_category(
    detections: list[FrameDetection],
    hits: list[FrameDetection],
    min_score: float,
) -> tuple[str, str]:
    male = any(
        hit.class_name in MALE_IMMODEST or _is_misread_male_chest(hit, detections, min_score)
        for hit in hits
    )
    female = any(hit.class_name in FEMALE_IMMODEST for hit in hits)
    if not male and not female:
        face = _face_gender(detections, min_score)
        male = face == "male"
        female = face == "female"
    if male and female:
        return "male_female_immodesty", _catalog_label(
            "male_female_immodesty",
            "Male & Female Immodesty",
        )
    if female:
        return "female_immodesty", _catalog_label("female_immodesty", "Female Immodesty")
    if male:
        return "male_immodesty", _catalog_label("male_immodesty", "Male Immodesty")
    return "other", "Immodesty"


def _labeled(
    hits: list[FrameDetection],
    category: str,
    label: str,
    width: float,
    height: float,
) -> tuple[str, str, str, float, dict[str, float], str]:
    best = max(hits, key=lambda hit: hit.score)
    classes = ", ".join(sorted({hit.class_name for hit in hits}))
    return category, label, best.class_name, best.score, _union_box(hits, width, height), classes


def _catalog_label(category: str, fallback: str) -> str:
    option = option_for_category_id(category)
    return option.label if option is not None else fallback


def _required_score(class_name: str, min_score: float) -> float:
    return min(0.95, min_score + CLASS_SCORE_LIFT.get(class_name, 0.0))


def _box_is_plausible(hit: FrameDetection, width: float, height: float) -> bool:
    """Reject a detection that covers the frame instead of a body region."""
    if hit.score >= HUGE_BOX_SCORE or width <= 0 or height <= 0:
        return True
    _x, _y, box_w, box_h = hit.box
    area = (box_w * box_h) / (width * height)
    if area > MAX_BOX_AREA:
        return False
    return (box_h / height) <= MAX_BOX_HEIGHT


def _gender(
    detections: list[FrameDetection],
    exposed: list[FrameDetection],
    min_score: float,
) -> str | None:
    female_score = max(
        (
            hit.score
            for hit in exposed
            if hit.class_name in FEMALE_EXPOSED
            and not _is_misread_male_chest(hit, detections, min_score)
        ),
        default=0.0,
    )
    male_score = max(
        (hit.score for hit in exposed if hit.class_name in MALE_EXPOSED),
        default=0.0,
    )
    if female_score > 0 or male_score > 0:
        if female_score >= male_score and female_score > 0:
            return "female"
        return "male"
    return _face_gender(detections, min_score)


def _face_gender(detections: list[FrameDetection], min_score: float) -> str | None:
    face_female = max(
        (
            hit.score
            for hit in detections
            if hit.class_name == "FACE_FEMALE" and hit.score >= min_score
        ),
        default=0.0,
    )
    face_male = max(
        (
            hit.score
            for hit in detections
            if hit.class_name == "FACE_MALE" and hit.score >= min_score
        ),
        default=0.0,
    )
    if face_female > face_male:
        return "female"
    if face_male > face_female:
        return "male"
    return None


def _union_box(
    exposed: list[FrameDetection],
    width: float,
    height: float,
) -> dict[str, float]:
    x0 = min(hit.box[0] for hit in exposed)
    y0 = min(hit.box[1] for hit in exposed)
    x1 = max(hit.box[0] + hit.box[2] for hit in exposed)
    y1 = max(hit.box[1] + hit.box[3] for hit in exposed)
    box_w = max(1.0, x1 - x0)
    box_h = max(1.0, y1 - y0)
    x0 -= box_w * 0.08
    y0 -= box_h * 0.08
    x1 += box_w * 0.08
    y1 += box_h * 0.08
    x0 = min(width, max(0.0, x0))
    y0 = min(height, max(0.0, y0))
    x1 = min(width, max(x0 + 1.0, x1))
    y1 = min(height, max(y0 + 1.0, y1))
    return {
        "x": x0 / width,
        "y": y0 / height,
        "width": max(0.02, (x1 - x0) / width),
        "height": max(0.02, (y1 - y0) / height),
    }
