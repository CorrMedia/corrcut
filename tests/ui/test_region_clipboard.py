"""Copy and paste timeline edit regions."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication

from corrcut.domain.dialogue_target import DialogueTargetStrategy
from corrcut.domain.operation import Operation, OperationType
from corrcut.domain.project import Project, SourceFileRecord, TrackRecord
from corrcut.domain.time_point import TimePoint
from corrcut.ui.editor_window import EditorWindow


def _mute_project() -> Project:
    op = Operation.create(
        OperationType.MUTE,
        1,
        ["FL", "FR"],
        TimePoint.from_seconds_float(2.0, 48000),
        TimePoint.from_seconds_float(5.0, 48000),
        description="original",
    )
    return Project(
        source=SourceFileRecord(
            path=Path(__file__).with_name("missing_editor_fixture.mkv"),
            fingerprint={"test": True},
            probe={"duration_seconds": 120.0, "subtitle_streams": []},
        ),
        tracks=[
            TrackRecord(
                stream_index=1,
                codec="aac",
                channel_layout="stereo",
                channels=2,
                sample_rate=48000,
                language="eng",
                dialogue_target_strategy=DialogueTargetStrategy.FULL_MIX,
            ),
        ],
        selected_audio_stream_index=1,
        operations=[op],
    )


def _show(qtbot, window: EditorWindow) -> None:  # type: ignore[no-untyped-def]
    window.show()
    qtbot.waitExposed(window)
    window.activateWindow()
    qtbot.waitUntil(lambda: QApplication.activeWindow() is window, timeout=1000)


def test_paste_at_playhead_is_undoable(editor_window: EditorWindow) -> None:
    project = _mute_project()
    original = project.operations[0]
    editor_window._set_project(project)
    editor_window._on_timeline_region_selected(original.id)
    editor_window._timeline.set_playhead(10.0)

    assert editor_window._copy_region_action.isEnabled() is True
    assert editor_window._paste_region_action.isEnabled() is False
    editor_window._copy_selected_region()
    original.description = "edited after copy"
    editor_window._paste_region()

    assert len(project.operations) == 2
    pasted = project.operations[1]
    assert pasted.id != original.id
    assert pasted.type == OperationType.MUTE
    assert pasted.description == "original"
    assert float(pasted.time_range.start.seconds) == 10.0
    assert float(pasted.time_range.end.seconds) == 13.0
    assert editor_window._timeline.selected_operation_id() == pasted.id
    assert float(original.time_range.start.seconds) == 2.0

    editor_window._undo()
    assert [op.id for op in project.operations] == [original.id]
    editor_window._redo()
    assert len(project.operations) == 2
    assert float(project.operations[1].time_range.start.seconds) == 10.0


def test_paste_follows_the_selected_audio_language(editor_window: EditorWindow) -> None:
    project = _mute_project()
    project.tracks.append(
        TrackRecord(
            stream_index=2,
            codec="aac",
            channel_layout="stereo",
            channels=2,
            sample_rate=48000,
            language="spa",
            dialogue_target_strategy=DialogueTargetStrategy.FULL_MIX,
        )
    )
    editor_window._set_project(project)
    editor_window._on_timeline_region_selected(project.operations[0].id)
    editor_window._copy_selected_region()
    project.selected_audio_stream_index = 2
    editor_window._timeline.set_playhead(10.0)
    editor_window._paste_region()

    pasted = project.operations[1]
    assert pasted.scope.stream_index == 2
    assert pasted.language == "spa"
    track = project.selected_track()
    assert track is not None
    assert project.audio_op_matches_track(pasted, track)


def test_paste_slides_back_when_the_playhead_is_near_the_end(editor_window: EditorWindow) -> None:
    project = _mute_project()
    editor_window._set_project(project)
    editor_window._on_timeline_region_selected(project.operations[0].id)
    editor_window._copy_selected_region()
    editor_window._timeline.set_playhead(119.0)
    editor_window._paste_region()
    pasted = project.operations[1]
    assert float(pasted.time_range.start.seconds) == 117.0
    assert float(pasted.time_range.end.seconds) == 120.0


def test_copy_and_paste_shortcuts(qtbot, editor_window: EditorWindow) -> None:  # type: ignore[no-untyped-def]
    project = _mute_project()
    editor_window._set_project(project)
    editor_window._on_timeline_region_selected(project.operations[0].id)
    editor_window._timeline.set_playhead(8.0)
    _show(qtbot, editor_window)
    editor_window._timeline.setFocus()

    qtbot.keyClick(editor_window._timeline, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    qtbot.keyClick(editor_window._timeline, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)

    assert len(project.operations) == 2
    assert float(project.operations[1].time_range.start.seconds) == 8.0
    assert float(project.operations[1].time_range.end.seconds) == 11.0


def test_text_fields_keep_their_own_clipboard(qtbot, editor_window: EditorWindow) -> None:  # type: ignore[no-untyped-def]
    project = _mute_project()
    original = project.operations[0]
    editor_window._set_project(project)
    editor_window._on_timeline_region_selected(original.id)
    editor_window._copy_selected_region()
    _show(qtbot, editor_window)
    description = editor_window._operations_panel._description_edit
    description.setFocus()
    description.setText("hello region")
    description.selectAll()

    qtbot.keyClick(description, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert editor_window._copied_region is not None
    assert editor_window._copied_region.id == original.id
    assert QApplication.clipboard().text() == "hello region"

    description.clear()
    qtbot.keyClick(description, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    assert description.text() == "hello region"
    assert len(project.operations) == 1


def test_copy_and_paste_shortcuts_are_bound(editor_window: EditorWindow) -> None:
    copy_text = QKeySequence(QKeySequence.StandardKey.Copy).toString(
        QKeySequence.SequenceFormat.PortableText
    )
    paste_text = QKeySequence(QKeySequence.StandardKey.Paste).toString(
        QKeySequence.SequenceFormat.PortableText
    )
    bound = [
        action.shortcut().toString(QKeySequence.SequenceFormat.PortableText)
        for action in editor_window.findChildren(type(editor_window._copy_region_action))
        if action.shortcut().toString(QKeySequence.SequenceFormat.PortableText)
    ]
    assert bound.count(copy_text) == 1
    assert bound.count(paste_text) == 1
