"""Background tasks in the editor status bar, opening upward from that footer item."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QDateTime, QEvent, QObject, QPoint, QSize, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from corrcut.engine.jobs.job_runner import JobRunner
from corrcut.ui.job_progress_banner import clip_job_detail

_WIDTH = 360
_ROW_HEIGHT = 48
_MAX_ROWS = 6
_POPUP_GAP = 4


def popup_origin(
    anchor_x: int,
    anchor_y: int,
    popup_w: int,
    popup_h: int,
    *,
    screen_left: int,
    screen_top: int,
    screen_right: int,
    screen_bottom: int,
) -> tuple[int, int]:
    """Global top-left of a flyout that opens upward from a footer item.

    *screen_left* can be negative. A monitor left of the primary screen must
    keep that position; clamping to zero drops the flyout onto the primary screen.
    """
    del screen_bottom
    x = anchor_x
    y = anchor_y - popup_h - _POPUP_GAP
    if x + popup_w - 1 > screen_right:
        x = screen_right - popup_w + 1
    if x < screen_left:
        x = screen_left
    if y < screen_top:
        y = screen_top
    return x, y


_WAVEFORM_PARTS = {
    "Preload waveform peaks": ("Waveform", 0, 2),
    "Build waveform cache": ("Waveform", 1, 2),
}


def task_identity(label: str) -> tuple[str, int, int]:
    """Row title, part index, and part count for a job label.

    Waveform preload and waveform build are parts of one row.
    """
    known = _WAVEFORM_PARTS.get(label)
    if known is not None:
        return known
    return (label.strip() or "Background task", 0, 1)


def combined_percent(part_index: int, part_count: int, part_percent: int) -> int:
    """Map one part's percent into the whole job."""
    part_percent = max(0, min(100, int(part_percent)))
    if part_count <= 1:
        return part_percent
    span = 100 / part_count
    return min(100, int(part_index * span + part_percent * span / 100))


@dataclass(frozen=True)
class TaskListItem:
    """One row the user can still see."""

    entry_id: int
    title: str
    status: str
    running: bool
    percent: int


@dataclass
class _Entry:
    entry_id: int
    runner: JobRunner
    title: str
    status: str
    running: bool
    percent: int = 0
    part_index: int = 0
    part_count: int = 1
    outcome: str | None = None


class _TaskRow(QWidget):
    def __init__(
        self,
        entry_id: int,
        *,
        on_cancel: Callable[[int], None],
        on_dismiss: Callable[[int], None],
    ) -> None:
        super().__init__()
        self.setObjectName("taskListRow")
        self._title = QLabel()
        self._title.setObjectName("taskListTitle")
        self._status = QLabel()
        self._status.setObjectName("taskListStatus")
        self._status.setWordWrap(False)

        self._percent = QLabel("0%")
        self._percent.setObjectName("taskRowPercent")
        self._percent.setProperty("entryId", entry_id)
        self._percent.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._percent.setMinimumWidth(40)

        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(0)
        text.addWidget(self._title)
        text.addWidget(self._status)

        self._cancel = QPushButton("Cancel")
        self._cancel.setObjectName("taskRowCancel")
        self._cancel.setProperty("entryId", entry_id)
        self._cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cancel.clicked.connect(lambda _checked=False: on_cancel(entry_id))

        self._dismiss = QPushButton("Dismiss")
        self._dismiss.setObjectName("taskRowDismiss")
        self._dismiss.setProperty("entryId", entry_id)
        self._dismiss.setToolTip("Dismiss this finished task")
        self._dismiss.setCursor(Qt.CursorShape.PointingHandCursor)
        self._dismiss.clicked.connect(lambda _checked=False: on_dismiss(entry_id))

        row = QHBoxLayout(self)
        row.setContentsMargins(8, 4, 8, 4)
        row.setSpacing(8)
        row.addLayout(text, stretch=1)
        row.addWidget(self._percent, alignment=Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self._cancel, alignment=Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self._dismiss, alignment=Qt.AlignmentFlag.AlignVCenter)

    def show_entry(self, title: str, status: str, *, running: bool, percent: int) -> None:
        self._title.setText(title)
        self._status.setText(status)
        self._title.setToolTip(title)
        self._status.setToolTip(status)
        self._percent.setText(f"{max(0, min(100, percent))}%")
        self._percent.setVisible(running)
        self._cancel.setVisible(running)
        self._dismiss.setVisible(not running)


class BackgroundTaskList(QWidget):
    """Status-bar item that opens the task list above the footer.

    The item itself sits in the status bar. The list is a popup anchored to
    that item, so the footer does not grow. Finished jobs stay until the user
    dismisses one row or clears the list. Clearing also drops jobs that are
    still running; it does not cancel them. A later run of the same job
    updates that row instead of adding another.
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("backgroundTaskList")
        self._expanded = False
        self._suppress_open_until = 0
        self._watched_window: QWidget | None = None
        self._next_id = 0
        self._entries: list[_Entry] = []
        self._by_id: dict[int, _Entry] = {}
        self._live: dict[int, int] = {}
        self._rows: dict[int, _TaskRow] = {}

        self._panel = QFrame(
            self,
            Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint,
        )
        self._panel.setObjectName("taskListPanel")
        panel_layout = QVBoxLayout(self._panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(0)

        header = QHBoxLayout()
        header.setContentsMargins(10, 6, 8, 6)
        heading = QLabel("Tasks")
        heading.setObjectName("taskListHeading")
        self._clear_all = QPushButton("Clear all")
        self._clear_all.setObjectName("taskListClearAll")
        self._clear_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._clear_all.setToolTip("Remove every task, including ones still running")
        self._clear_all.clicked.connect(self.clear_all)
        header.addWidget(heading)
        header.addStretch()
        header.addWidget(self._clear_all)
        panel_layout.addLayout(header)

        self._empty = QLabel("No tasks running")
        self._empty.setObjectName("taskListEmpty")
        self._empty.setContentsMargins(12, 8, 12, 12)
        panel_layout.addWidget(self._empty)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._rows_host = QWidget()
        self._rows_layout = QVBoxLayout(self._rows_host)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(0)
        self._rows_layout.addStretch()
        self._scroll.setWidget(self._rows_host)
        panel_layout.addWidget(self._scroll)

        self._toggle = QPushButton()
        self._toggle.setObjectName("taskListToggle")
        self._toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle.setToolTip("Show background tasks")
        self._toggle.setFlat(True)
        self._toggle.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Preferred)
        self._toggle.clicked.connect(self._toggle_expanded)
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Preferred)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._toggle)

        self.setStyleSheet(
            """
            QPushButton#taskListToggle {
                background: transparent;
                border: none;
                padding: 0 8px;
                text-align: left;
            }
            QPushButton#taskListToggle:hover { background: rgba(255, 255, 255, 0.08); }
            """
        )
        self._panel.setStyleSheet(
            """
            QFrame#taskListPanel {
                background: #2b2b2b;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 8px;
            }
            QLabel#taskListHeading { color: #e8e8e8; font-weight: 600; }
            QLabel#taskListTitle { color: #f2f2f2; }
            QLabel#taskListStatus, QLabel#taskListEmpty { color: #9a9a9a; }
            QPushButton#taskListClearAll, QPushButton#taskRowCancel, QPushButton#taskRowDismiss {
                color: #e8e8e8;
                background: transparent;
                border: 1px solid rgba(255, 255, 255, 0.2);
                border-radius: 6px;
                padding: 2px 8px;
            }
            QPushButton#taskListClearAll:hover,
            QPushButton#taskRowCancel:hover,
            QPushButton#taskRowDismiss:hover { background: rgba(255, 255, 255, 0.08); }
            """
        )
        self._panel.installEventFilter(self)
        self.hide()
        self._sync_chrome()

    def watch(self, runner: JobRunner) -> None:
        """Follow one job runner for the life of the window."""
        runner.job_started.connect(lambda label, bound=runner: self._on_started(bound, label))
        runner.job_progress.connect(
            lambda percent, message, bound=runner: self._on_progress(bound, percent, message)
        )
        runner.job_log.connect(lambda message, bound=runner: self._on_log(bound, message))
        runner.job_result.connect(
            lambda _result, bound=runner: self._on_outcome(bound, "Completed")
        )
        runner.job_finished.connect(
            lambda code, bound=runner: self._on_outcome(
                bound,
                "Completed" if int(code) == 0 else f"Failed (exit {int(code)})",
            )
        )
        runner.job_error.connect(
            lambda message, bound=runner: self._on_outcome(
                bound,
                "Failed: " + clip_job_detail(message, limit=96),
            )
        )
        runner.job_cancelled.connect(lambda bound=runner: self._on_outcome(bound, "Cancelled"))
        runner.busy_changed.connect(lambda busy, bound=runner: self._on_busy(bound, busy))

    def items(self) -> tuple[TaskListItem, ...]:
        return tuple(
            TaskListItem(entry.entry_id, entry.title, entry.status, entry.running, entry.percent)
            for entry in self._entries
        )

    @property
    def expanded(self) -> bool:
        return self._expanded

    def clear_all(self) -> None:
        """Drop every row. A running job keeps going, and its later result is not listed."""
        for entry in list(self._entries):
            self._forget_live(entry)
        self._entries.clear()
        self._by_id.clear()
        for row in self._rows.values():
            row.setParent(None)
            row.deleteLater()
        self._rows.clear()
        self._sync_chrome()

    def dismiss(self, entry_id: int) -> None:
        """Drop one row. A running job keeps going, and its later result is not listed."""
        entry = self._by_id.get(entry_id)
        if entry is None:
            return
        self._forget_live(entry)
        self._entries = [item for item in self._entries if item.entry_id != entry_id]
        self._by_id.pop(entry_id, None)
        row = self._rows.pop(entry_id, None)
        if row is not None:
            row.setParent(None)
            row.deleteLater()
        self._sync_chrome()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if watched is self._panel and event.type() == QEvent.Type.Hide:
            self._expanded = False
            self._suppress_open_until = QDateTime.currentMSecsSinceEpoch() + 150
            return False
        if (
            watched is self._watched_window
            and event.type() in {QEvent.Type.Move, QEvent.Type.Resize}
            and self._panel.isVisible()
        ):
            self._place_popup()
        return False

    def _toggle_expanded(self) -> None:
        if QDateTime.currentMSecsSinceEpoch() < self._suppress_open_until:
            return
        if self._panel.isVisible():
            self._expanded = False
            self._panel.hide()
            return
        self._expanded = True
        self._sync_chrome()

    def _on_started(self, runner: JobRunner, label: str) -> None:
        title, part_index, part_count = task_identity(label)
        percent = combined_percent(part_index, part_count, 0)
        existing = next((entry for entry in self._entries if entry.title == title), None)
        if existing is not None:
            existing.runner = runner
            existing.status = "Running"
            existing.running = True
            existing.percent = percent
            existing.part_index = part_index
            existing.part_count = part_count
            existing.outcome = None
            self._live[id(runner)] = existing.entry_id
            self._entries.remove(existing)
            self._entries.insert(0, existing)
            self._refresh_row(existing)
            row = self._rows.get(existing.entry_id)
            if row is not None:
                self._rows_layout.insertWidget(0, row)
            self._sync_chrome()
            return
        self._next_id += 1
        entry = _Entry(
            entry_id=self._next_id,
            runner=runner,
            title=title,
            status="Running",
            running=True,
            percent=percent,
            part_index=part_index,
            part_count=part_count,
        )
        self._entries.insert(0, entry)
        self._by_id[entry.entry_id] = entry
        self._live[id(runner)] = entry.entry_id
        row = _TaskRow(entry.entry_id, on_cancel=self._cancel, on_dismiss=self.dismiss)
        self._rows[entry.entry_id] = row
        self._refresh_row(entry)
        self._rows_layout.insertWidget(0, row)
        self._sync_chrome()

    def _on_progress(self, runner: JobRunner, percent: int, message: str) -> None:
        entry = self._live_entry(runner)
        if entry is None or entry.outcome is not None:
            return
        clamped = max(0, min(100, int(percent)))
        entry.percent = combined_percent(entry.part_index, entry.part_count, clamped)
        detail = message.strip()
        entry.status = clip_job_detail(detail, limit=96) if detail else "Running"
        self._refresh_row(entry)

    def _on_log(self, runner: JobRunner, message: str) -> None:
        entry = self._live_entry(runner)
        if entry is None or entry.outcome is not None or entry.status != "Running":
            return
        text = message.strip()
        if not text or text.startswith(("Starting:", "PROGRESS ", "RESULT ")):
            return
        entry.status = clip_job_detail(text, limit=96)
        self._refresh_row(entry)

    def _on_outcome(self, runner: JobRunner, status: str) -> None:
        entry = self._live_entry(runner)
        if entry is None:
            return
        entry.outcome = status
        entry.status = status
        if status == "Completed":
            entry.percent = 100
        self._refresh_row(entry)

    def _on_busy(self, runner: JobRunner, busy: bool) -> None:
        if busy:
            return
        entry = self._live_entry(runner)
        self._live.pop(id(runner), None)
        if entry is None:
            return
        entry.running = False
        if entry.outcome is None or entry.outcome == "Completed":
            entry.outcome = "Completed"
            entry.status = "Completed"
            entry.percent = 100
        elif entry.status == "Cancelling…":
            entry.outcome = "Cancelled"
            entry.status = "Cancelled"
        self._refresh_row(entry)
        self._sync_chrome()

    def _cancel(self, entry_id: int) -> None:
        entry = self._by_id.get(entry_id)
        if entry is None or not entry.running:
            return
        entry.outcome = "Cancelling…"
        entry.status = "Cancelling…"
        self._refresh_row(entry)
        entry.runner.cancel_active()

    def _live_entry(self, runner: JobRunner) -> _Entry | None:
        entry_id = self._live.get(id(runner))
        if entry_id is None:
            return None
        return self._by_id.get(entry_id)

    def _forget_live(self, entry: _Entry) -> None:
        if self._live.get(id(entry.runner)) == entry.entry_id:
            self._live.pop(id(entry.runner), None)

    def _refresh_row(self, entry: _Entry) -> None:
        row = self._rows.get(entry.entry_id)
        if row is not None:
            row.show_entry(
                entry.title,
                entry.status,
                running=entry.running,
                percent=entry.percent,
            )

    def _sync_chrome(self) -> None:
        count = len(self._entries)
        running = sum(1 for entry in self._entries if entry.running)
        if count == 0:
            self._toggle.setText("Tasks")
            self._empty.show()
            self._scroll.hide()
            self._clear_all.hide()
            self._reserve_footer_width()
            self.show()
            if self._expanded:
                self._show_popup()
            elif self._panel.isVisible():
                self._panel.hide()
            return
        if running == 0:
            label = "1 finished" if count == 1 else f"{count} finished"
        elif running == count:
            label = "1 running" if running == 1 else f"{running} running"
        else:
            done = count - running
            label = f"{running} running · {done} finished"
        arrow = "▾" if self._expanded else "▴"
        self._toggle.setText(f"{arrow}  {label}")
        self._empty.hide()
        self._scroll.show()
        self._clear_all.show()
        self._reserve_footer_width()
        self._scroll.setFixedHeight(min(count, _MAX_ROWS) * _ROW_HEIGHT)
        self.show()
        if self._expanded:
            self._show_popup()
        elif self._panel.isVisible():
            self._panel.hide()

    def sizeHint(self) -> QSize:  # noqa: N802
        return self._toggle.sizeHint()

    def _show_popup(self) -> None:
        self._watch_window()
        self._place_popup()
        self._panel.show()
        self._place_popup()

    def _watch_window(self) -> None:
        window = self.window()
        if window is None or window is self or self._watched_window is window:
            return
        window.installEventFilter(self)
        self._watched_window = window

    def _reserve_footer_width(self) -> None:
        """Give the status bar the label's real width before it is shown.

        An empty button is laid out at a few pixels. The first label then
        paints past that slot and over the neighboring footer text.
        """
        width = self._toggle.sizeHint().width()
        self._toggle.setMinimumWidth(width)
        self.setMinimumWidth(width)
        self.updateGeometry()
        parent = self.parentWidget()
        layout = parent.layout() if parent is not None else None
        if layout is not None:
            layout.invalidate()

    def _place_popup(self) -> None:
        self._panel.setFixedWidth(_WIDTH)
        self._panel.adjustSize()
        anchor = self._toggle.mapToGlobal(QPoint(0, 0))
        popup_h = max(self._panel.sizeHint().height(), self._panel.height())
        screen = self._toggle.screen()
        if screen is None:
            screen = QGuiApplication.screenAt(anchor)
        if screen is not None:
            bounds = screen.availableGeometry()
            x, y = popup_origin(
                anchor.x(),
                anchor.y(),
                _WIDTH,
                popup_h,
                screen_left=bounds.left(),
                screen_top=bounds.top(),
                screen_right=bounds.right(),
                screen_bottom=bounds.bottom(),
            )
            self._panel.winId()
            handle = self._panel.windowHandle()
            if handle is not None:
                handle.setScreen(screen)
        else:
            x = anchor.x()
            y = anchor.y() - popup_h - _POPUP_GAP
        self._panel.move(x, y)
