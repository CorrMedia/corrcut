"""Params-panel category guess from original captions."""

from fractions import Fraction

from corrcut.domain.operation import Operation, OperationType
from corrcut.domain.subtitle_cue import SubtitleCue, SubtitleSource
from corrcut.domain.time_point import TimePoint
from corrcut.ui.operations_panel import OperationsPanel


def _op(op_type: OperationType = OperationType.MUTE) -> Operation:
    return Operation.create(
        op_type,
        0,
        ["FC"],
        TimePoint(Fraction(1)),
        TimePoint(Fraction(2)),
    )


def _cue(
    text: str,
    *,
    source: SubtitleSource = SubtitleSource.EMBEDDED,
    edited_text: str | None = None,
) -> SubtitleCue:
    return SubtitleCue.create(
        start=TimePoint.from_seconds_float(0.5, 48_000),
        end=TimePoint.from_seconds_float(1.8, 48_000),
        text=text,
        edited_text=text if edited_text is None else edited_text,
        source=source,
    )


def _open(panel: OperationsPanel, op: Operation, cues: list[SubtitleCue]) -> None:
    panel.load_operations([op], subtitle_cues=cues)
    panel.update_operation_editor(op)


def test_audio_edit_shows_spoken_guess_from_original_text(qtbot) -> None:
    panel = OperationsPanel()
    qtbot.addWidget(panel)
    op = _op()
    _open(panel, op, [_cue("what the fuck", edited_text="what the f***")])
    assert panel._categories.category_guess_id() == "word_fuck"
    assert panel._categories.selected_ids() == ["other"]

    with qtbot.waitSignal(panel.operation_meta_changed, timeout=1000):
        panel._categories.accept_category_guess()
    assert op.categories == ["word_fuck"]
    assert panel._categories.category_guess_id() is None


def test_dismiss_hides_guess_for_the_edit(qtbot) -> None:
    panel = OperationsPanel()
    qtbot.addWidget(panel)
    op = _op()
    _open(panel, op, [_cue("what the fuck")])
    panel._categories.dismiss_category_guess()
    assert op.categories == ["other"]
    assert panel._categories.category_guess_id() is None

    panel.update_operation_editor(op)
    assert panel._categories.category_guess_id() is None


def test_visual_edit_suggests_spoken_profanity_and_caption_twin(qtbot) -> None:
    panel = OperationsPanel()
    qtbot.addWidget(panel)
    op = _op(OperationType.BLUR)
    _open(panel, op, [_cue("what the fuck", source=SubtitleSource.WHISPER)])
    assert panel._categories.category_guess_ids() == ["word_fuck"]

    panel.set_subtitle_cues([_cue("what the fuck")])
    assert panel._categories.category_guess_ids() == ["word_fuck", "word_caption_fuck"]
    with qtbot.waitSignal(panel.operation_meta_changed, timeout=1000):
        panel._categories.accept_category_guess()
    assert op.categories == ["word_fuck"]
    assert panel._categories.category_guess_ids() == []


def test_tagged_edit_does_not_show_a_guess(qtbot) -> None:
    panel = OperationsPanel()
    qtbot.addWidget(panel)
    op = _op()
    op.categories = ["word_ass"]
    _open(panel, op, [_cue("what the fuck")])
    assert panel._categories.category_guess_id() is None


def test_switching_to_a_visual_type_retargets_the_guess(qtbot) -> None:
    panel = OperationsPanel()
    qtbot.addWidget(panel)
    op = _op()
    _open(panel, op, [_cue("what the fuck")])
    assert panel._categories.category_guess_ids() == ["word_fuck"]
    panel._type_combo.setCurrentIndex(panel._type_combo.findData(OperationType.BLUR.value))
    assert panel._categories.category_guess_ids() == ["word_fuck", "word_caption_fuck"]
