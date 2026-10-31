from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMimeData, QPoint, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QWidget

from corrcut.domain.project import Project, SourceFileRecord


def _file_mime(path: Path) -> QMimeData:
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path))])
    return mime


def _drag_enter(mime: QMimeData) -> QDragEnterEvent:
    return QDragEnterEvent(
        QPoint(20, 20),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )


def _drop(mime: QMimeData) -> QDropEvent:
    return QDropEvent(
        QPoint(20, 20),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )


def test_empty_editor_drop_opens_media(qtbot, editor_window, tmp_path: Path) -> None:
    media = tmp_path / "clip.mkv"
    media.write_bytes(b"")
    opened: list[Path] = []
    editor_window._begin_media_open = opened.append  # type: ignore[method-assign]

    mime = _file_mime(media)
    enter = _drag_enter(mime)
    assert editor_window.eventFilter(editor_window, enter)
    assert enter.isAccepted()

    drop = _drop(mime)
    assert editor_window.eventFilter(editor_window, drop)
    assert opened == [media]


def test_empty_editor_drop_opens_project(qtbot, editor_window, tmp_path: Path) -> None:
    project = tmp_path / "edit.corrcut"
    project.write_text("{}", encoding="utf-8")
    opened: list[Path] = []
    editor_window.load_project_file = lambda path: opened.append(path) or True  # type: ignore[method-assign]

    mime = _file_mime(project)
    drop = _drop(mime)
    assert editor_window.eventFilter(editor_window._preview_panel, drop)
    assert opened == [project]


def test_loaded_media_ignores_file_drop(qtbot, editor_window, tmp_path: Path) -> None:
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"")
    editor_window._project = Project()
    editor_window._project.source = type("Source", (), {"path": media})()
    opened: list[Path] = []
    editor_window._begin_media_open = opened.append  # type: ignore[method-assign]

    mime = _file_mime(media)
    drop = _drop(mime)
    assert not editor_window.eventFilter(editor_window, drop)
    assert opened == []


def test_drop_after_close_project_opens_media(qtbot, editor_window, tmp_path: Path) -> None:
    media = tmp_path / "clip.mkv"
    media.write_bytes(b"")
    editor_window._set_project(
        Project(
            source=SourceFileRecord(
                path=media,
                fingerprint={},
                probe={"duration_seconds": 1.0, "subtitle_streams": []},
            ),
        )
    )
    editor_window._close_project()
    assert editor_window._project is None

    opened: list[Path] = []
    editor_window._begin_media_open = opened.append  # type: ignore[method-assign]
    mime = _file_mime(media)
    drop = _drop(mime)
    assert editor_window.eventFilter(editor_window._preview_panel, drop)
    assert opened == [media]


def test_drop_on_preview_tool_window_after_close(qtbot, editor_window, tmp_path: Path) -> None:
    """Overlays are top-level tool windows. A drop on one still opens the file."""
    editor_window._close_project()
    tool = QWidget(editor_window._preview_panel, Qt.WindowType.Tool)
    qtbot.addWidget(tool)
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"")
    opened: list[Path] = []
    editor_window._begin_media_open = opened.append  # type: ignore[method-assign]
    mime = _file_mime(media)
    drop = _drop(mime)
    assert editor_window.eventFilter(tool, drop)
    assert opened == [media]


def test_unknown_drop_is_ignored(qtbot, editor_window, tmp_path: Path) -> None:
    notes = tmp_path / "notes.txt"
    notes.write_text("hello", encoding="utf-8")
    # Keep mime alive: QDropEvent does not hold a Python reference to QMimeData.
    mime = _file_mime(notes)
    drop = _drop(mime)
    assert not editor_window.eventFilter(editor_window, drop)
