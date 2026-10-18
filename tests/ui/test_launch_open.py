"""A startup path opens that project instead of the welcome screen."""

from __future__ import annotations

from pathlib import Path

from corrcut.config import AppPaths
from corrcut.ui.launcher import ApplicationShell


def test_main_forwards_project_path(monkeypatch, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    project = tmp_path / "clip.corrcut"
    seen: dict[str, object] = {}

    def fake_run(open_path: Path | None = None) -> int:
        seen["path"] = open_path
        return 0

    monkeypatch.setattr("corrcut.app.run_app", fake_run)
    from corrcut.__main__ import main

    assert main([str(project)]) == 0
    assert seen["path"] == project


def test_main_without_path_starts_on_welcome(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    seen: dict[str, object] = {}

    def fake_run(open_path: Path | None = None) -> int:
        seen["path"] = open_path
        return 7

    monkeypatch.setattr("corrcut.app.run_app", fake_run)
    from corrcut.__main__ import main

    assert main([]) == 7
    assert seen["path"] is None


def test_probe_does_not_open_the_gui(monkeypatch, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    media = tmp_path / "clip.mkv"
    media.write_bytes(b"x")
    called = False

    def fake_run(open_path: Path | None = None) -> int:
        del open_path
        nonlocal called
        called = True
        return 0

    class _Probe:
        def summary_lines(self) -> list[str]:
            return ["ok"]

    monkeypatch.setattr("corrcut.app.run_app", fake_run)
    monkeypatch.setattr("corrcut.engine.probe.probe_media", lambda _path: _Probe())
    from corrcut.__main__ import main

    assert main(["--probe", str(media)]) == 0
    assert called is False


def test_startup_path_opens_project_and_skips_welcome(qtbot, tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    project = tmp_path / "Night.corrcut"
    opened: dict[str, Path] = {}

    class FakeEditor:
        def __init__(self, _paths: AppPaths) -> None:
            pass

        def showMaximized(self) -> None:
            pass

        def raise_(self) -> None:
            pass

        def activateWindow(self) -> None:
            pass

        def load_project_file(self, path: Path) -> bool:
            opened["path"] = path
            return True

    monkeypatch.setattr("corrcut.ui.launcher.EditorWindow", FakeEditor)
    paths = AppPaths(
        app_data=tmp_path,
        cache_dir=tmp_path / "cache",
        log_dir=tmp_path / "logs",
        temp_dir=tmp_path / "temp",
    )
    shell = ApplicationShell(paths)
    qtbot.addWidget(shell._welcome)
    shell.show(project)
    assert opened["path"] == project
    assert not shell._welcome.isVisible()


def test_startup_without_path_shows_welcome(qtbot, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    paths = AppPaths(
        app_data=tmp_path,
        cache_dir=tmp_path / "cache",
        log_dir=tmp_path / "logs",
        temp_dir=tmp_path / "temp",
    )
    shell = ApplicationShell(paths)
    qtbot.addWidget(shell._welcome)
    shell.show()
    assert shell._welcome.isVisible()
