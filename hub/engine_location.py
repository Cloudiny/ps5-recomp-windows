# ps5-recomp-windows — "Build Engine Location..." dialog (move the WSL disk off C:\).
# SPDX-License-Identifier: GPL-3.0-or-later
"""Windows-only dialog to inspect and relocate the build engine's WSL2 disk (ext4.vhdx)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from hub import APP_NAME, DISTRO
from hub.wsl_runtime import (
    describe_drive,
    list_candidate_drives,
    move_wsl_distro,
    set_configured_wsl_storage_dir,
    wsl_disk_usage,
    wsl_distro_location,
    wsl_storage_dir,
)

ENGINE_FOLDER_NAME = "PS5RecompHub-Engine"
_PREINSTALL_MIN_FREE = 15 * 1024**3


def _fmt_bytes(n: int | None) -> str:
    if n is None:
        return "unknown"
    gib = n / 1024**3
    return f"{gib:.1f} GB" if gib >= 1 else f"{n / 1024**2:.0f} MB"


def suggest_engine_target(chosen: Path) -> Path:
    """Use the chosen folder when empty, else a dedicated sub-folder inside it."""
    try:
        if chosen.is_dir() and any(chosen.iterdir()):
            return chosen / ENGINE_FOLDER_NAME
    except OSError:
        return chosen / ENGINE_FOLDER_NAME
    return chosen


class MoveEngineWorker(QThread):
    """Runs :func:`move_wsl_distro` off the UI thread."""

    progress = pyqtSignal(int, str)
    finished_ok = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(
        self,
        target: Path,
        *,
        build_running: bool,
        move_fn: Callable[..., Path] = move_wsl_distro,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._target = target
        self._build_running = build_running
        self._move_fn = move_fn

    def run(self) -> None:
        try:
            new_loc = self._move_fn(
                self._target,
                lambda pct, msg: self.progress.emit(int(pct), str(msg)),
                build_running=self._build_running,
            )
            self.finished_ok.emit(str(new_loc))
        except Exception as exc:  # surfaced to the user verbatim
            self.failed.emit(str(exc))


class EngineLocationDialog(QDialog):
    """Show where the build engine lives and move it to another drive."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        is_build_running: Callable[[], bool] = lambda: False,
        location_fn: Callable[[], Path | None] = wsl_distro_location,
        size_fn: Callable[[], int | None] = wsl_disk_usage,
        drives_fn: Callable[[], list[dict[str, Any]]] = list_candidate_drives,
        drive_info_fn: Callable[[Path], dict[str, Any]] = describe_drive,
        move_fn: Callable[..., Path] = move_wsl_distro,
        storage_dir_fn: Callable[[], Path] = wsl_storage_dir,
        set_storage_dir_fn: Callable[[Path], Path | None] = set_configured_wsl_storage_dir,
    ) -> None:
        super().__init__(parent)
        self._is_build_running = is_build_running
        self._location_fn = location_fn
        self._size_fn = size_fn
        self._drives_fn = drives_fn
        self._drive_info_fn = drive_info_fn
        self._move_fn = move_fn
        self._storage_dir_fn = storage_dir_fn
        self._set_storage_dir_fn = set_storage_dir_fn
        self._installed: bool = True
        self._target: Path | None = None
        self._worker: MoveEngineWorker | None = None

        self.setWindowTitle("Build Engine Location")
        self.setMinimumWidth(520)
        self.setStyleSheet(
            """
            QDialog { background: #0b1120; color: #eaf0ff; }
            QLabel { color: #c8d6ee; font-size: 12px; }
            QGroupBox {
                color: #f5c542; font-size: 12px; font-weight: 700;
                border: 1px solid rgba(255, 255, 255, 36); border-radius: 10px;
                margin-top: 10px; padding: 12px 10px 8px 10px;
            }
            QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
            QLineEdit {
                background: rgba(18, 26, 44, 240); color: #f4f8ff;
                border: 1px solid rgba(255, 255, 255, 42); border-radius: 8px;
                padding: 6px 10px; font-size: 12px;
            }
            QPushButton {
                background: rgba(24, 34, 56, 225); color: #e4edff;
                border: 1px solid rgba(255, 255, 255, 42); border-radius: 9px;
                padding: 7px 14px; font-size: 12px; font-weight: 700;
            }
            QPushButton:hover { background: rgba(38, 54, 88, 240); border-color: #f5c542; }
            QPushButton:disabled { color: #6b7894; border-color: rgba(255, 255, 255, 20); }
            QProgressBar {
                background: rgba(18, 26, 44, 240); color: #f4f8ff;
                border: 1px solid rgba(255, 255, 255, 42); border-radius: 6px; text-align: center;
            }
            QProgressBar::chunk { background: #3b82f6; border-radius: 6px; }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        intro = QLabel(
            "The build engine is the Linux (WSL2) disk where ports are compiled. "
            "Move it to a fast SSD to keep it off your system drive.",
            self,
        )
        intro.setWordWrap(True)
        root.addWidget(intro)

        cur_box = QGroupBox("Current Location", self)
        cur_lay = QVBoxLayout(cur_box)
        self._cur_path = QLabel(cur_box)
        self._cur_path.setWordWrap(True)
        self._cur_size = QLabel(cur_box)
        self._cur_free = QLabel(cur_box)
        for w in (self._cur_path, self._cur_size, self._cur_free):
            cur_lay.addWidget(w)
        root.addWidget(cur_box)

        drv_box = QGroupBox("Available Drives", self)
        self._drives_lay = QVBoxLayout(drv_box)
        root.addWidget(drv_box)

        tgt_box = QGroupBox("New Location", self)
        tgt_lay = QVBoxLayout(tgt_box)
        row = QHBoxLayout()
        self._target_edit = QLineEdit(tgt_box)
        self._target_edit.setReadOnly(True)
        self._target_edit.setPlaceholderText("Choose a folder on a fast local drive...")
        self._choose_btn = QPushButton("Choose Folder...", tgt_box)
        self._choose_btn.clicked.connect(self._choose_folder)
        row.addWidget(self._target_edit, 1)
        row.addWidget(self._choose_btn)
        tgt_lay.addLayout(row)
        self._target_info = QLabel(tgt_box)
        self._target_info.setWordWrap(True)
        tgt_lay.addWidget(self._target_info)
        root.addWidget(tgt_box)

        self._status = QLabel(self)
        self._status.setWordWrap(True)
        root.addWidget(self._status)
        self._progress = QProgressBar(self)
        self._progress.setRange(0, 100)
        self._progress.setVisible(False)
        root.addWidget(self._progress)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self._move_btn = QPushButton("Move Engine", self)
        self._move_btn.setEnabled(False)
        self._move_btn.clicked.connect(self._start_move)
        self._close_btn = QPushButton("Close", self)
        self._close_btn.clicked.connect(self.reject)
        btns.addWidget(self._move_btn)
        btns.addWidget(self._close_btn)
        root.addLayout(btns)

        self.refresh()

    # ------------------------------------------------------------------ state
    def refresh(self) -> None:
        loc = self._location_fn()
        size = self._size_fn()
        self._installed = loc is not None
        if loc is not None:
            self._cur_path.setText(f"Folder: {loc}")
            self._cur_size.setText(f"Engine disk size: {_fmt_bytes(size)}")
            self._move_btn.setText("Move Engine")
            probe_path = loc
        else:
            planned = self._storage_dir_fn() / DISTRO
            self._cur_path.setText(f"Folder: not installed yet (will install to: {planned})")
            self._cur_size.setText("Engine disk size: not created yet (~3-4 GB initial, grows during builds)")
            self._move_btn.setText("Set Install Location")
            probe_path = planned
        try:
            info = self._drive_info_fn(probe_path)
            self._cur_free.setText(f"Free space on {info['root']}: {_fmt_bytes(info['free'])} ({info['type']})")
        except OSError:
            self._cur_free.setText("Free space: unknown")

        while self._drives_lay.count():
            item = self._drives_lay.takeAt(0)
            if item is not None and item.widget() is not None:
                item.widget().deleteLater()
        drives = self._drives_fn()
        if not drives:
            self._drives_lay.addWidget(QLabel("No other local drives found.", self))
        for d in drives:
            self._drives_lay.addWidget(
                QLabel(f"{d['root']}  ·  {d['type']}  ·  {_fmt_bytes(d['free'])} free of {_fmt_bytes(d['total'])}", self)
            )

    def selected_target(self) -> Path | None:
        return self._target

    def set_target(self, chosen: Path) -> None:
        target = suggest_engine_target(Path(chosen))
        self._target = target
        self._target_edit.setText(str(target))
        size = self._size_fn() or 0
        try:
            info = self._drive_info_fn(target)
        except OSError as exc:
            self._target_info.setText(f"Cannot read this drive: {exc}")
            self._move_btn.setEnabled(False)
            return
        needed = (size + 10 * 1024**3) if self._installed else _PREINSTALL_MIN_FREE
        fallback_needed = (2 * size + 10 * 1024**3) if self._installed else _PREINSTALL_MIN_FREE
        free = int(info["free"])
        enough = free >= needed
        if not enough:
            note = " — not enough free space"
        elif self._installed and free < fallback_needed:
            note = f" — older WSL versions need {_fmt_bytes(fallback_needed)} (run wsl --update first)"
        else:
            note = ""
        self._target_info.setText(
            f"{info['root']} · {info['type']} · {_fmt_bytes(free)} free (needs {_fmt_bytes(needed)}){note}"
        )
        self._move_btn.setEnabled(enough and self._worker is None)

    def _choose_folder(self) -> None:
        start = str(self._target.parent if self._target else Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Choose Build Engine Folder", start)
        if chosen:
            self.set_target(Path(chosen))

    # ------------------------------------------------------------------ move / configure
    def _start_move(self) -> None:
        if self._target is None or self._worker is not None:
            return
        if self._is_build_running():
            QMessageBox.warning(self, APP_NAME, "Wait for the current build to finish before changing the build engine location.")
            return
        if not self._installed:
            try:
                saved = self._set_storage_dir_fn(self._target)
            except OSError as exc:
                QMessageBox.warning(self, APP_NAME, f"Could not use {self._target}: {exc}")
                return
            dest = (saved or self._target) / DISTRO
            self._status.setText(
                f"Saved! The build engine will install to {dest} on your first build (keeping C:\\ untouched)."
            )
            self.refresh()
            return
        reply = QMessageBox.question(
            self,
            "Move Build Engine",
            f"Move the build engine to:\n{self._target}\n\n"
            "Builds are unavailable while moving. This can take several minutes. Continue?",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.start_move_worker()

    def start_move_worker(self) -> MoveEngineWorker | None:
        if self._target is None:
            return None
        worker = MoveEngineWorker(
            self._target, build_running=self._is_build_running(), move_fn=self._move_fn, parent=self
        )
        worker.progress.connect(self._on_progress)
        worker.finished_ok.connect(self._on_moved)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._on_worker_done)
        self._worker = worker
        self._set_busy(True)
        worker.start()
        return worker

    def _set_busy(self, busy: bool) -> None:
        self._progress.setVisible(busy or self._progress.value() > 0)
        self._move_btn.setEnabled(not busy and self._target is not None)
        self._choose_btn.setEnabled(not busy)
        self._close_btn.setEnabled(not busy)

    def _on_progress(self, pct: int, msg: str) -> None:
        self._progress.setValue(max(0, min(100, pct)))
        self._status.setText(msg)

    def _on_moved(self, new_loc: str) -> None:
        self._progress.setValue(100)
        self._status.setText(f"Build engine moved to {new_loc}.")
        self.refresh()

    def _on_failed(self, err: str) -> None:
        self._status.setText(f"Move failed: {err}")
        QMessageBox.warning(self, APP_NAME, err)

    def _on_worker_done(self) -> None:
        self._worker = None
        self._set_busy(False)

    def is_moving(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def reject(self) -> None:
        if self.is_moving():
            return
        super().reject()

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt override
        if self.is_moving():
            event.ignore()
            return
        super().closeEvent(event)
