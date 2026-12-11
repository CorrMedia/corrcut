"""Floating task list keeps finished jobs until they are dismissed or cleared."""

from __future__ import annotations

import threading

from PySide6.QtWidgets import QApplication, QFrame, QLabel, QPushButton, QWidget

from corrcut.engine.jobs.job_runner import JobRunner
from corrcut.ui.editor_window import EditorWindow
from corrcut.ui.task_list import BackgroundTaskList, popup_origin

_app = QApplication.instance() or QApplication([])


def _list(qtbot) -> tuple[QWidget, BackgroundTaskList, JobRunner]:  # type: ignore[no-untyped-def]
    host = QWidget()
    host.resize(900, 700)
    qtbot.addWidget(host)
    tasks = BackgroundTaskList(host)
    runner = JobRunner(host)
    tasks.watch(runner)
    host.show()
    return host, tasks, runner


def _button(tasks: BackgroundTaskList, name: str, entry_id: int) -> QPushButton:
    for button in tasks.findChildren(QPushButton, name):
        if button.property("entryId") == entry_id:
            return button
    raise AssertionError(f"missing {name} for {entry_id}")


def test_finished_jobs_stay_until_dismissed_or_cleared(qtbot) -> None:  # type: ignore[no-untyped-def]
    _host, tasks, runner = _list(qtbot)
    other = JobRunner(_host)
    tasks.watch(other)

    def _fail() -> None:
        raise RuntimeError("disk full")

    assert runner.run_callable("Detect scene cuts", lambda: None)
    assert other.run_callable("Picture scan", _fail)

    def _scene_done() -> bool:
        return any(
            item.title == "Detect scene cuts" and item.status == "Completed"
            for item in tasks.items()
        )

    def _picture_failed() -> bool:
        return any(
            item.title == "Picture scan" and item.status.startswith("Failed:") and not item.running
            for item in tasks.items()
        )

    qtbot.waitUntil(_scene_done)
    qtbot.waitUntil(_picture_failed)
    assert tasks.isVisible()
    assert not tasks.expanded
    assert tasks.findChild(QPushButton, "taskListToggle").text().endswith("2 finished")

    done = next(item for item in tasks.items() if item.title == "Detect scene cuts")
    tasks.findChild(QPushButton, "taskListToggle").click()
    assert tasks.expanded
    _button(tasks, "taskRowDismiss", done.entry_id).click()
    assert [item.title for item in tasks.items()] == ["Picture scan"]

    tasks.findChild(QPushButton, "taskListClearAll").click()
    assert tasks.items() == ()
    assert tasks.isVisible()
    assert tasks.findChild(QPushButton, "taskListToggle").text() == "Tasks"
    empty = tasks.findChild(QLabel, "taskListEmpty")
    assert empty is not None
    assert empty.text() == "No tasks running"
    assert empty.isVisible()


def test_clear_all_drops_a_running_job_without_bringing_it_back(qtbot) -> None:  # type: ignore[no-untyped-def]
    _host, tasks, runner = _list(qtbot)
    release = threading.Event()

    def _work() -> None:
        release.wait(3)

    assert runner.run_callable("Filmstrip thumbnails", _work)
    qtbot.waitUntil(
        lambda: any(item.running and item.title == "Filmstrip thumbnails" for item in tasks.items())
    )
    tasks.findChild(QPushButton, "taskListToggle").click()
    running = tasks.items()[0]
    assert _button(tasks, "taskRowCancel", running.entry_id).isVisible()

    tasks.findChild(QPushButton, "taskListClearAll").click()
    assert tasks.items() == ()
    runner.job_progress.emit(40, "extracting")
    assert tasks.items() == ()

    release.set()
    qtbot.waitUntil(lambda: not runner.is_busy)
    assert tasks.items() == ()

    assert runner.run_callable("Build waveform cache", lambda: None)
    qtbot.waitUntil(lambda: any(item.title == "Waveform" for item in tasks.items()))
    qtbot.waitUntil(lambda: not runner.is_busy)


def test_restarting_a_job_updates_its_row(qtbot) -> None:  # type: ignore[no-untyped-def]
    _host, tasks, runner = _list(qtbot)

    assert runner.run_callable("Filmstrip thumbnails", lambda: None)
    def _filmstrip_done() -> bool:
        return (
            not runner.is_busy
            and any(
                item.title == "Filmstrip thumbnails" and item.status == "Completed"
                for item in tasks.items()
            )
        )

    qtbot.waitUntil(_filmstrip_done)
    first_id = tasks.items()[0].entry_id

    assert runner.run_callable("Filmstrip thumbnails", lambda: None)
    qtbot.waitUntil(lambda: tasks.items()[0].status == "Completed" and not tasks.items()[0].running)

    assert [item.title for item in tasks.items()] == ["Filmstrip thumbnails"]
    assert tasks.items()[0].entry_id == first_id


def test_running_row_shows_percent_and_cancel(qtbot) -> None:  # type: ignore[no-untyped-def]
    _host, tasks, runner = _list(qtbot)
    release = threading.Event()

    def _work() -> None:
        release.wait(3)

    assert runner.run_callable("Picture scan", _work)
    qtbot.waitUntil(lambda: tasks.items() and tasks.items()[0].running)
    tasks.findChild(QPushButton, "taskListToggle").click()
    entry_id = tasks.items()[0].entry_id
    assert tasks.items()[0].percent == 0
    percent = tasks.findChild(QLabel, "taskRowPercent")
    assert percent is not None
    assert percent.text() == "0%"
    assert _button(tasks, "taskRowCancel", entry_id).isVisible()
    assert not _button(tasks, "taskRowDismiss", entry_id).isVisible()

    runner.job_progress.emit(40, "Scoring frames")
    assert tasks.items()[0].percent == 40
    assert percent.text() == "40%"

    release.set()
    qtbot.waitUntil(lambda: not runner.is_busy)
    assert tasks.items()[0].status == "Completed"
    assert _button(tasks, "taskRowDismiss", entry_id).text() == "Dismiss"
    assert _button(tasks, "taskRowDismiss", entry_id).isVisible()
    assert not _button(tasks, "taskRowCancel", entry_id).isVisible()


def test_waveform_parts_share_one_row(qtbot) -> None:  # type: ignore[no-untyped-def]
    _host, tasks, runner = _list(qtbot)

    def _idle() -> bool:
        return not runner.is_busy and any(item.title == "Waveform" for item in tasks.items())

    assert runner.run_callable("Preload waveform peaks", lambda: None)
    qtbot.waitUntil(_idle)
    first_id = next(item.entry_id for item in tasks.items() if item.title == "Waveform")

    release = threading.Event()

    def _build() -> None:
        release.wait(3)

    assert runner.run_callable("Build waveform cache", _build)
    qtbot.waitUntil(lambda: tasks.items()[0].running and tasks.items()[0].title == "Waveform")
    assert tasks.items()[0].entry_id == first_id
    assert tasks.items()[0].percent == 50
    runner.job_progress.emit(50, "Building waveform")
    assert tasks.items()[0].percent == 75
    assert [item.title for item in tasks.items()] == ["Waveform"]
    release.set()
    qtbot.waitUntil(lambda: not runner.is_busy)


def test_cancel_leaves_a_cancelled_row(qtbot) -> None:  # type: ignore[no-untyped-def]
    _host, tasks, runner = _list(qtbot)
    release = threading.Event()

    def _work() -> None:
        release.wait(3)

    assert runner.run_callable("Whisper subtitles", _work)
    qtbot.waitUntil(lambda: tasks.items() and tasks.items()[0].running)
    tasks.findChild(QPushButton, "taskListToggle").click()
    entry_id = tasks.items()[0].entry_id
    _button(tasks, "taskRowCancel", entry_id).click()
    assert tasks.items()[0].status == "Cancelling…"
    release.set()

    def _cancelled() -> bool:
        item = tasks.items()[0]
        return item.status == "Cancelled" and not item.running

    qtbot.waitUntil(_cancelled)
    assert _button(tasks, "taskRowCancel", entry_id).isHidden()
    assert _button(tasks, "taskRowDismiss", entry_id).isVisible()


def test_editor_task_list_lives_in_the_status_bar(editor_window: EditorWindow, qtbot) -> None:  # type: ignore[no-untyped-def]
    editor_window.show()
    qtbot.waitExposed(editor_window)
    tasks = editor_window._task_list
    status = editor_window.statusBar()
    assert tasks.parentWidget() is status
    assert status.findChild(type(tasks), "backgroundTaskList") is tasks
    assert tasks.isVisible()
    assert tasks.findChild(QPushButton, "taskListToggle").text() == "Tasks"

    assert editor_window._scene_cut_job_runner.run_callable("Detect scene cuts", lambda: None)

    def _done() -> bool:
        return any(
            item.title == "Detect scene cuts" and item.status == "Completed"
            for item in tasks.items()
        )

    qtbot.waitUntil(_done)
    assert tasks.isVisible()
    assert tasks.width() >= tasks.sizeHint().width()
    center = tasks.mapTo(status, tasks.rect().center())
    assert status.rect().contains(center)
    task_rect = tasks.geometry()
    assert not task_rect.intersects(editor_window._duration_label.geometry())
    assert not task_rect.intersects(editor_window._tool_status.geometry())

    tasks.findChild(QPushButton, "taskListToggle").click()
    panel = tasks.findChild(QFrame, "taskListPanel")
    assert tasks.expanded
    assert panel.isWindow()
    assert panel.isVisible()
    assert panel.y() < tasks.mapToGlobal(tasks.rect().topLeft()).y()
    assert abs(panel.x() - tasks.mapToGlobal(tasks.rect().topLeft()).x()) < 80


def test_popup_stays_on_a_monitor_left_of_the_origin() -> None:
    x, y = popup_origin(
        -400,
        1000,
        360,
        180,
        screen_left=-1920,
        screen_top=0,
        screen_right=-1,
        screen_bottom=1079,
    )
    assert x == -400
    assert y == 816


def test_popup_slides_back_onto_its_screen_without_crossing_zero() -> None:
    x, y = popup_origin(
        -100,
        200,
        360,
        80,
        screen_left=-1920,
        screen_top=0,
        screen_right=-1,
        screen_bottom=1079,
    )
    assert x == -360
    assert x < 0
    assert y == 116
