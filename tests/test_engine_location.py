# ps5-recomp-windows — Tests for the Windows-only "Build Engine Location..." UI.
# SPDX-License-Identifier: GPL-3.0-or-later
"""UI tests for hub/engine_location.py and its entry in the main window "⋮" menu."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication, QGroupBox, QPushButton  # noqa: E402

GIB = 1024**3
_SINGLE_AMP = re.compile(r"(?<!&)&(?!&)")


_APP: list[QApplication] = []


def _app() -> QApplication:
    app = QApplication.instance() or QApplication(["ps5-recomp-hub-test"])
    if not _APP:
        _APP.append(app)  # type: ignore[arg-type]
    return app  # type: ignore[return-value]


def _dialog(tmp_path: Path, moves: list[Any], *, free: int = 500 * GIB, running: bool = False):
    from hub.engine_location import EngineLocationDialog

    def fake_move(target: Path, progress_cb: Any, *, build_running: bool) -> Path:
        moves.append((target, build_running))
        progress_cb(50, "Moving the build engine...")
        return target

    return EngineLocationDialog(
        is_build_running=lambda: running,
        location_fn=lambda: Path("C:/Users/u/AppData/Local/PS5RecompHub/wsl/PS5RecompHub-v2"),
        size_fn=lambda: 12 * GIB,
        drives_fn=lambda: [{"root": "F:\\", "type": "Fixed", "free": 264 * GIB, "total": 500 * GIB}],
        drive_info_fn=lambda p: {"root": "X:\\", "type": "Fixed", "free": free, "total": 1000 * GIB},
        move_fn=fake_move,
    )


def test_engine_location_dialog_shows_state_and_moves_in_background(tmp_path: Path) -> None:
    app = _app()
    moves: list[Any] = []
    dlg = _dialog(tmp_path, moves)
    try:
        assert "PS5RecompHub-v2" in dlg._cur_path.text()
        assert "12.0 GB" in dlg._cur_size.text()
        assert not dlg._move_btn.isEnabled()

        empty = tmp_path / "ssd"
        empty.mkdir()
        dlg.set_target(empty)
        assert dlg.selected_target() == empty
        assert dlg._move_btn.isEnabled()

        busy = tmp_path / "busy"
        busy.mkdir()
        (busy / "file.txt").write_text("x")
        dlg.set_target(busy)
        assert dlg.selected_target() == busy / "PS5RecompHub-Engine"

        worker = dlg.start_move_worker()
        assert worker is not None
        while worker.isRunning():
            app.processEvents()
            worker.wait(20)
        app.processEvents()
        app.processEvents()
        assert moves == [(busy / "PS5RecompHub-Engine", False)]
        assert "moved" in dlg._status.text().lower()
        assert dlg._close_btn.isEnabled()

        for btn in dlg.findChildren(QPushButton):
            assert not _SINGLE_AMP.search(btn.text()), btn.text()
        for box in dlg.findChildren(QGroupBox):
            assert not _SINGLE_AMP.search(box.title()), box.title()
    finally:
        dlg.close()


def test_engine_location_dialog_blocks_insufficient_space(tmp_path: Path) -> None:
    _app()
    dlg = _dialog(tmp_path, [], free=5 * GIB)
    try:
        target = tmp_path / "small"
        target.mkdir()
        dlg.set_target(target)
        assert not dlg._move_btn.isEnabled()
        assert "not enough free space" in dlg._target_info.text()
    finally:
        dlg.close()


def test_main_window_engine_location_menu_windows_only(monkeypatch: pytest.MonkeyPatch) -> None:
    _app()
    import hub.gui as gui

    assert gui.engine_location_supported() is (sys.platform == "win32")
    monkeypatch.setattr(gui, "engine_location_supported", lambda: False)
    win = gui.PS5RecompHubWindow(offline_preview=True)
    try:
        assert win._menu_btn.isHidden()  # hidden on Linux
    finally:
        win.close()

    monkeypatch.setattr(gui, "engine_location_supported", lambda: True)
    win2 = gui.PS5RecompHubWindow(offline_preview=True)
    try:
        assert not win2._menu_btn.isHidden()
        texts = [a.text() for a in win2._overflow_menu.actions()]
        assert "Build Engine Location..." in texts
    finally:
        win2.close()


def test_run_wsl_move_with_progress_emits_live_percentage_and_speed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    import time
    from hub import wsl_runtime as wrt

    def slow_wsl(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        time.sleep(0.18)
        return subprocess.CompletedProcess(args=["wsl"], returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(wrt, "_wsl", slow_wsl)
    updates: list[tuple[int, str]] = []
    res = wrt._run_wsl_move_with_progress(
        "PS5RecompHub-v2",
        Path("G:/PS5RecompHub-Engine"),
        10 * GIB,
        lambda pct, msg: updates.append((pct, msg)),
        "timeout",
        poll_interval=0.05,
        sample_write_bps=lambda _drive: 2 * GIB,
    )
    assert res.returncode == 0
    assert len(updates) >= 2
    assert any(pct > 10 for pct, _ in updates)
    assert any("MB/s" in msg for _, msg in updates)


def test_preinstall_wsl_storage_dir_preference_and_dialog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app()
    from hub import wsl_runtime as wrt
    from hub.engine_location import EngineLocationDialog

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("PS5_RECOMP_HUB_WSL_HOME", raising=False)

    # Default falls back to data_home() / "wsl"
    assert wrt.wsl_storage_dir() == tmp_path / "data" / "PS5RecompHub" / "wsl"

    chosen_dir = tmp_path / "D_drive" / "PS5RecompHub-Engine"
    moves: list[Any] = []
    dlg = EngineLocationDialog(
        location_fn=lambda: None,
        size_fn=lambda: None,
        drives_fn=lambda: [{"root": "D:\\", "type": "Fixed", "free": 200 * GIB, "total": 500 * GIB}],
        drive_info_fn=lambda _p: {"root": "D:\\", "type": "Fixed", "free": 200 * GIB, "total": 500 * GIB},
        move_fn=lambda *a, **kw: moves.append(a),
        storage_dir_fn=wrt.wsl_storage_dir,
        set_storage_dir_fn=wrt.set_configured_wsl_storage_dir,
    )
    try:
        assert "not installed yet" in dlg._cur_path.text()
        assert dlg._move_btn.text() == "Set Install Location"
        assert not dlg._move_btn.isEnabled()

        dlg.set_target(chosen_dir)
        assert dlg._move_btn.isEnabled()
        dlg._start_move()

        # Must save preference without calling move_fn and update wsl_storage_dir()
        assert moves == []
        assert wrt.wsl_storage_dir() == chosen_dir
        assert str(chosen_dir) in dlg._cur_path.text()
        assert "Saved!" in dlg._status.text()

        # Environment variable still overrides saved preference if explicitly set
        env_override = tmp_path / "env_wsl"
        monkeypatch.setenv("PS5_RECOMP_HUB_WSL_HOME", str(env_override))
        assert wrt.wsl_storage_dir() == env_override
    finally:
        dlg.close()


def test_workspace_change_engine_drive_button_emits_signal() -> None:
    _app()
    from hub.game_workspace import GameWorkspaceWidget

    ws = GameWorkspaceWidget(offline_preview=True)
    try:
        fired: list[bool] = []
        ws.engine_location_requested.connect(lambda: fired.append(True))
        ws._change_engine_drive_btn.click()
        assert fired == [True]
    finally:
        ws.close()
