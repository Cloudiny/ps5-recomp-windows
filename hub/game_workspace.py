# ps5-recomp-windows — Per-game 5-tab PS5 Console Workspace widget.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unified 5-tab console workspace: Build & Deploy, conditional Mods, Saves & Logs, 1-Image Artwork, Settings."""

from __future__ import annotations

import ftplib
import math
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Callable

from PyQt6.QtCore import QPointF, Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QKeyEvent, QPainter, QPixmap, QRadialGradient
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from hub import (
    CODEBERG_PROFILE_URL,
    GITHUB_PROFILE_URL,
    GITHUB_REPO,
    SUPPORT_URL,
    active_profile_url,
    data_home,
    default_output_root,
    get_fallback_mirror,
    hub_root,
    is_ephemeral_mount_path,
)
from hub.artwork import (
    CoverFrameOptions,
    apply_port_cover,
    clear_port_cover,
    ensure_port_dds_artwork,
    fetch_cover_from_url,
    render_preview_pixmap,
    source_cover_path,
    staged_artwork_dir,
)
from hub.bug_report import BugReportResult, _probe_memory_gib, create_bug_report_bundle
from hub.diagnostics import (
    EtaTracker,
    estimate_build_minutes,
    format_eta,
    save_build_log_history,
    suggest_build_workers,
)
from hub.i18n import t as i18n_t
from hub.save_backups import (
    DetectedEmulatorSave,
    backups_dir,
    create_save_backup,
    detect_local_emulator_saves,
    list_save_backups,
    restore_save_backup,
)
from hub.ps5_ftp import storage_bar_color, write_ps5_installed_version
from hub.updater import extract_tag_from_appimage_name
from hub.catalog import (
    SUPPORTED_HUD_POSITIONS,
    PortEntry,
    format_resolution_summary,
    get_custom_cover,
    get_port_paths,
    get_ps5_prefs,
    normalize_ps5_storage,
    port_supports_fps_hud,
    port_supports_framegen,
    port_supports_hud_position,
    resolve_default_fps_cap,
    resolve_default_fps_hud,
    resolve_default_framegen,
    resolve_default_hud_pos,
    resolve_default_render_res,
    resolve_default_resolution,
    resolve_default_upscaler,
    set_port_paths,
)
from hub.console_ui import (
    ConsoleTabBar,
    PS5ConnectionDialog,
    SixStageProgressBar,
)
from hub.engine_runner import BuildRequest, EngineBuildWorker, estimate_build_disk_space
from hub.game_input import (
    FOLDER_LAYOUTS,
    GAME_INPUT_SWITCH,
    find_game_root,
    game_input_problem,
    resolve_game_input,
)
from hub.mods import (
    GameBananaMod,
    StagedMod,
    download_and_stage_mod,
    list_staged_mods,
    port_supports_mods,
    resolve_gamebanana_game_id,
    stage_local_mod,
)
from hub.mods_browser import ModsBrowserWidget
from hub.ps5_ftp import (
    DEFAULT_STORAGE_ROOT,
    PS5ConnectionConfig,
    RemoteLogFile,
    STORAGE_ROOT_LABELS,
    UninstallSummary,
    delete_remote_mod,
    deploy_appmeta,
    deploy_ffpkg,
    deploy_title,
    detect_installed_title,
    uninstall_title,
    export_saves,
    import_emulator_saves,
    import_saves,
    inspect_emulator_save_target,
    list_remote_mods,
    list_save_profiles,
    load_ps5_config,
    probe_ps5_connection,
    probe_ps5_usernames,
    pull_ps5_logs,
    resolve_data_slug,
    save_ps5_config,
    upload_mod_folder,
)
from hub.wsl_runtime import RuntimeStatus, probe_runtime_status

_DETACHED_WORKSPACE_WORKERS: set[QThread] = set()
SWITCH_DUMP_PLACEHOLDER = "Decrypted game dump folder (exefs/ + romfs/) or decrypted .nup / .nx file..."


def _qcolor(hex_str: str, fallback: str = "#1a75ff") -> QColor:
    c = QColor(hex_str)
    return c if c.isValid() else QColor(fallback)


class _DumpSizeThread(QThread):
    """Background folder-size walker so huge unpacked dumps never freeze the Qt main thread."""

    sized = pyqtSignal(int, object, int)

    def __init__(self, target: Path, run_seq: int, key: tuple[str, int], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._target = target
        self._seq = run_seq
        self._key = key

    def run(self) -> None:
        total = 0
        try:
            stack = [self._target]
            while stack:
                if self.isInterruptionRequested():
                    return
                cur = stack.pop()
                try:
                    with os.scandir(cur) as it:
                        for entry in it:
                            if self.isInterruptionRequested():
                                return
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    stack.append(Path(entry.path))
                                elif entry.is_file(follow_symlinks=False):
                                    total += entry.stat(follow_symlinks=False).st_size
                            except OSError:
                                continue
                except OSError:
                    continue
        except Exception:
            pass
        self.sized.emit(self._seq, self._key, total)


class _TaskWorker(QThread):
    """Generic background QThread executing a callable without blocking the UI thread."""

    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)
    progress_msg = pyqtSignal(str)

    def __init__(self, fn: Callable[[Callable[[str], None]], Any], parent: Any = None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            res = self._fn(lambda msg: self.progress_msg.emit(str(msg)))
            if not self.isInterruptionRequested():
                self.succeeded.emit(res)
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.failed.emit(str(exc))


class GameWorkspaceWidget(QWidget):
    """Console-styled 5-tab per-game workspace hosted inside PS5RecompHubWindow."""

    back_requested = pyqtSignal()
    classic_builder_requested = pyqtSignal(object)
    cover_updated = pyqtSignal(str)
    fullscreen_toggle_requested = pyqtSignal()
    minimize_requested = pyqtSignal()
    close_requested = pyqtSignal()
    ps5_config_changed = pyqtSignal(object)
    ps5_version_deployed = pyqtSignal(str, str, str)
    operation_started = pyqtSignal()
    operation_completed = pyqtSignal()
    popup_opened = pyqtSignal()
    tab_switched = pyqtSignal()
    hints_changed = pyqtSignal(list)
    engine_location_requested = pyqtSignal()

    def __init__(
        self,
        *,
        offline_preview: bool = False,
        probe_fn: Callable[[PS5ConnectionConfig], list[str]] | None = None,
        ftp_factory: Callable[[], ftplib.FTP] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._offline_preview = bool(offline_preview)
        self._probe_fn = probe_fn or probe_ps5_connection
        self._ftp_factory = ftp_factory

        self._port: PortEntry | None = None
        self._port_config: dict[str, Any] = {}
        self._ps5_cfg: PS5ConnectionConfig = load_ps5_config()
        self._ps5_connected: bool = False
        self._ps5_installed_version: str | None = None
        self._ps5_install_mode: str | None = None
        self._dump_size_cache: dict[tuple[str, int], int] = {}
        self._preflight_worker: QThread | None = None
        self._preflight_seq: int = 0
        self._build_eta: EtaTracker | None = None
        self._loading_port = False
        self._active_tab_key: str = "build"
        self._port_session_id: int = 0
        self._mods_loaded_session_id: int = -1

        self._workers: list[QThread] = []
        self._write_workers: set[QThread] = set()
        self._worker_labels: dict[QThread, str] = {}
        self._build_worker: EngineBuildWorker | None = None
        self._gb_mods_cache: list[GameBananaMod] = []
        self._pulled_logs: list[RemoteLogFile] = []
        self._issue_screenshots: list[Path] = []

        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._apply_base_stylesheet()

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(10)

        root.addWidget(self._build_top_bar())

        self._busy_banner_box = QFrame(self)
        self._busy_banner_box.setObjectName("workspaceBusyBannerBox")
        self._busy_banner_box.setVisible(False)
        self._busy_banner_box.setStyleSheet(
            "QFrame#workspaceBusyBannerBox {"
            "  background: rgba(245, 158, 11, 38);"
            "  border: 1px solid rgba(251, 191, 36, 170); border-radius: 10px;"
            "}"
        )
        bb_lay = QHBoxLayout(self._busy_banner_box)
        bb_lay.setContentsMargins(12, 6, 10, 6)
        bb_lay.setSpacing(10)
        self._busy_banner = QLabel("", self._busy_banner_box)
        self._busy_banner.setObjectName("workspaceBusyBanner")
        self._busy_banner.setWordWrap(True)
        self._busy_banner.setStyleSheet("background: transparent; border: none; color: #fde68a; font-size: 12px; font-weight: 700;")
        bb_lay.addWidget(self._busy_banner, 1)
        self._busy_cancel_btn = QPushButton("Cancel", self._busy_banner_box)
        self._busy_cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._busy_cancel_btn.setStyleSheet(
            "QPushButton { background: rgba(185, 28, 28, 190); color: #fff; border: 1px solid rgba(252,165,165,180); "
            "border-radius: 7px; padding: 4px 12px; font-size: 11.5px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(220, 38, 38, 230); }"
        )
        self._busy_cancel_btn.clicked.connect(self.request_cancel_all)
        bb_lay.addWidget(self._busy_cancel_btn)
        root.addWidget(self._busy_banner_box)

        self._tab_stack = QStackedWidget(self)
        self._tab_pages: dict[str, QWidget] = {}
        self._build_all_tabs()
        root.addWidget(self._tab_stack, 1)

        footer_row = QHBoxLayout()
        footer_row.setContentsMargins(2, 0, 2, 0)
        footer_row.setSpacing(10)
        self._ws_mirror_btn = QPushButton("", self)
        self._ws_mirror_btn.setObjectName("workspaceFallbackMirrorBadge")
        self._ws_mirror_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ws_mirror_btn.setStyleSheet(
            "QPushButton {"
            "  background: rgba(245, 158, 11, 34); color: #fde68a;"
            "  border: 1px solid rgba(251, 191, 36, 170); border-radius: 10px;"
            "  padding: 2px 10px; font-size: 11px; font-weight: 700;"
            "}"
            "QPushButton:hover {"
            "  background: rgba(245, 158, 11, 64); color: #ffffff; border-color: #fbbf24;"
            "}"
        )
        self._ws_mirror_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(CODEBERG_PROFILE_URL)))
        self._ws_mirror_btn.setVisible(False)
        footer_row.addWidget(self._ws_mirror_btn)
        footer_row.addStretch(1)
        self._ws_credit_lbl = QLabel("Developed by Cloudiny", self)
        self._ws_credit_lbl.setStyleSheet("color: #889ab8; font-size: 11.5px; font-weight: 600;")
        footer_row.addWidget(self._ws_credit_lbl)
        self._ws_github_btn = QPushButton("GitHub ↗", self)
        self._ws_github_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ws_github_btn.setToolTip(GITHUB_PROFILE_URL)
        self._ws_github_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #f5c542; border: none; font-size: 11.5px; font-weight: 700; padding: 0; }"
            "QPushButton:hover { color: #ffe082; text-decoration: underline; }"
        )
        self._ws_github_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(active_profile_url())))
        footer_row.addWidget(self._ws_github_btn)
        self._ws_coffee_btn = QPushButton("Buy Me a Coffee ↗", self)
        self._ws_coffee_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ws_coffee_btn.setToolTip(SUPPORT_URL)
        self._ws_coffee_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #ffdd00; border: none; font-size: 11.5px; font-weight: 700; padding: 0; }"
            "QPushButton:hover { color: #fff176; text-decoration: underline; }"
        )
        self._ws_coffee_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(SUPPORT_URL)))
        footer_row.addWidget(self._ws_coffee_btn)
        root.addLayout(footer_row)

        self._cta_pulse_phase: float = 0.0
        self._cta_pulse_target: str | None = None
        self._cta_last_css: str = ""
        self._cta_pulse_timer = QTimer(self)
        self._cta_pulse_timer.setInterval(220)
        self._cta_pulse_timer.timeout.connect(self._on_cta_pulse_tick)

        self._tab_bar.tab_changed.connect(self._on_tab_changed)
        self._sync_settings_from_prefs()

    def _apply_base_stylesheet(self) -> None:
        self.setStyleSheet(
            """
            QWidget {
                color: #eaf0ff;
                font-family: "DejaVu Sans", "Segoe UI", sans-serif;
            }
            QGroupBox {
                background: rgba(11, 17, 30, 198);
                border: 1px solid rgba(255, 255, 255, 28);
                border-radius: 14px;
                margin-top: 10px;
                padding: 12px 12px 10px 12px;
                font-size: 12px;
                font-weight: 700;
                color: #dbe8ff;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 14px;
                padding: 0 6px;
                color: #9cb3d9;
            }
            QLineEdit, QSpinBox, QComboBox, QPlainTextEdit {
                background: rgba(15, 23, 40, 230);
                color: #f2f6ff;
                border: 1px solid rgba(255, 255, 255, 36);
                border-radius: 9px;
                padding: 6px 10px;
                font-size: 12px;
            }
            QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {
                border-color: rgba(124, 184, 255, 200);
            }
            QListWidget, QTableWidget {
                background: rgba(12, 18, 32, 225);
                color: #e6efff;
                border: 1px solid rgba(255, 255, 255, 28);
                border-radius: 10px;
                padding: 4px;
                font-size: 12px;
            }
            QHeaderView::section {
                background: rgba(20, 30, 52, 240);
                color: #a9bee0;
                border: none;
                border-bottom: 1px solid rgba(255, 255, 255, 26);
                padding: 6px 8px;
                font-size: 11.5px;
                font-weight: 700;
            }
            QPushButton {
                background: rgba(20, 30, 50, 225);
                color: #e4edff;
                border: 1px solid rgba(255, 255, 255, 38);
                border-radius: 10px;
                padding: 7px 13px;
                font-size: 12px;
                font-weight: 700;
            }
            QPushButton:hover {
                background: rgba(34, 48, 78, 240);
                border-color: rgba(245, 197, 66, 155);
                color: #ffffff;
            }
            QPushButton:disabled {
                background: rgba(16, 22, 36, 150);
                color: #637594;
                border-color: rgba(255, 255, 255, 18);
            }
            QCheckBox, QRadioButton {
                color: #d8e5fb;
                font-size: 12px;
                font-weight: 600;
                spacing: 6px;
            }
            """
        )

    def paintEvent(self, event: Any) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#070b14"))
        accent = _qcolor(self._port.accent if self._port else "#1a75ff", "#1a75ff")
        accent2 = _qcolor(self._port.accent2 if self._port else "#f5c542", "#f5c542")
        w = max(1.0, float(self.width()))
        h = max(1.0, float(self.height()))

        g1 = QRadialGradient(QPointF(w * 0.22, h * 0.14), w * 0.58)
        c1 = QColor(accent)
        c1.setAlpha(72)
        g1.setColorAt(0.0, c1)
        g1.setColorAt(1.0, QColor(7, 11, 20, 0))
        p.fillRect(self.rect(), g1)

        g2 = QRadialGradient(QPointF(w * 0.84, h * 0.85), w * 0.46)
        c2 = QColor(accent2)
        c2.setAlpha(48)
        g2.setColorAt(0.0, c2)
        g2.setColorAt(1.0, QColor(7, 11, 20, 0))
        p.fillRect(self.rect(), g2)
        p.end()
        super().paintEvent(event)

    def _build_top_bar(self) -> QWidget:
        bar = QFrame(self)
        bar.setObjectName("workspaceTopBar")
        bar.setStyleSheet(
            """
            QFrame#workspaceTopBar {
                background: rgba(10, 16, 28, 220);
                border: 1px solid rgba(255, 255, 255, 28);
                border-radius: 14px;
            }
            """
        )
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(10)

        self._back_btn = QPushButton("← Home", bar)
        self._back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._back_btn.clicked.connect(self.back_requested.emit)
        lay.addWidget(self._back_btn)

        self._title_badge = QLabel("PPSA00000", bar)
        self._title_badge.setStyleSheet(
            "background: rgba(26, 117, 255, 45); color: #dbeafe;"
            "border: 1px solid rgba(26, 117, 255, 140); border-radius: 9px;"
            "padding: 4px 10px; font-size: 11px; font-weight: 800;"
        )
        lay.addWidget(self._title_badge)

        self._game_title_lbl = QLabel("Select a Port", bar)
        self._game_title_lbl.setStyleSheet("color: #ffffff; font-size: 14px; font-weight: 800; background: transparent;")
        self._game_title_lbl.setMinimumWidth(140)
        lay.addWidget(self._game_title_lbl)

        self._version_chip_lbl = QLabel("", bar)
        self._version_chip_lbl.setStyleSheet(
            "background: rgba(15, 23, 42, 220); color: #93c5fd; "
            "border: 1px solid rgba(56, 189, 248, 110); border-radius: 8px; "
            "padding: 3px 9px; font-size: 11px; font-weight: 700;"
        )
        self._version_chip_lbl.setVisible(False)
        lay.addWidget(self._version_chip_lbl)

        self._origin_chip_lbl = QLabel("", bar)
        self._origin_chip_lbl.setObjectName("workspaceOriginChip")
        self._origin_chip_lbl.setVisible(False)
        lay.addWidget(self._origin_chip_lbl)

        self._tab_bar = ConsoleTabBar(parent=bar)
        lay.addWidget(self._tab_bar, 1)

        self._classic_btn = QPushButton("Classic Builder ↗", bar)
        self._classic_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._classic_btn.setToolTip("Launch the original per-port desktop builder window")
        self._classic_btn.clicked.connect(self._on_classic_clicked)
        lay.addWidget(self._classic_btn)

        self._minimize_btn = QPushButton("─", bar)
        self._minimize_btn.setFixedSize(34, 32)
        self._minimize_btn.setToolTip("Minimize")
        self._minimize_btn.clicked.connect(self.minimize_requested.emit)
        lay.addWidget(self._minimize_btn)

        self._fullscreen_btn = QPushButton("⛶", bar)
        self._fullscreen_btn.setFixedSize(34, 32)
        self._fullscreen_btn.setToolTip("Toggle Fullscreen (F11)")
        self._fullscreen_btn.clicked.connect(self.fullscreen_toggle_requested.emit)
        lay.addWidget(self._fullscreen_btn)

        self._close_btn = QPushButton("✕", bar)
        self._close_btn.setFixedSize(34, 32)
        self._close_btn.setToolTip("Close Window")
        self._close_btn.clicked.connect(self.close_requested.emit)
        lay.addWidget(self._close_btn)
        return bar

    def _wrap_scroll(self, inner: QWidget) -> QScrollArea:
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; } QScrollArea > QWidget > QWidget { background: transparent; }")
        scroll.setWidget(inner)
        return scroll

    def _build_all_tabs(self) -> None:
        builders: list[tuple[str, Callable[[], QWidget]]] = [
            ("build", self._create_build_tab),
            ("mods", self._create_mods_tab),
            ("saves", self._create_saves_tab),
            ("artwork", self._create_artwork_tab),
        ]
        for key, fn in builders:
            page = fn()
            self._tab_pages[key] = page
            self._tab_stack.addWidget(self._wrap_scroll(page))

    # ── Tab 1: Build & Deploy ────────────────────────────────────────────────

    def _create_build_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(10)

        # Port Update Banner (hidden until GitHub probe detects a newer release)
        self._port_update_info: dict[str, str] | None = None
        self._update_banner = QFrame(page)
        self._update_banner.setVisible(False)
        self._update_banner.setStyleSheet(
            "QFrame { background: rgba(146, 64, 14, 195); border: 1px solid rgba(251, 191, 36, 190); border-radius: 10px; }"
            "QLabel { color: #fef3c7; font-size: 12px; font-weight: 700; border: none; background: transparent; }"
        )
        ub_lay = QHBoxLayout(self._update_banner)
        ub_lay.setContentsMargins(12, 8, 12, 8)
        ub_lay.setSpacing(10)
        self._update_banner_lbl = QLabel("", self._update_banner)
        self._update_banner_lbl.setWordWrap(True)
        ub_lay.addWidget(self._update_banner_lbl, 1)
        self._whats_new_btn = QPushButton("What's New", self._update_banner)
        self._whats_new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._whats_new_btn.setStyleSheet(
            "QPushButton { background: rgba(251, 191, 36, 220); color: #1f1300; border: none; border-radius: 7px; padding: 5px 12px; font-size: 11.5px; font-weight: 800; }"
            "QPushButton:hover { background: #fde68a; }"
        )
        self._whats_new_btn.clicked.connect(self._show_whats_new_dialog)
        ub_lay.addWidget(self._whats_new_btn)
        lay.addWidget(self._update_banner)

        paths_box = QGroupBox("Decrypted Game Dump && Output Folder", page)
        p_grid = QGridLayout(paths_box)
        p_grid.setSpacing(8)

        p_grid.addWidget(QLabel("Decrypted Dump:", paths_box), 0, 0)
        self._dump_edit = QLineEdit(paths_box)
        self._dump_edit.setPlaceholderText(SWITCH_DUMP_PLACEHOLDER)
        self._dump_edit.textChanged.connect(self._persist_port_paths)
        p_grid.addWidget(self._dump_edit, 0, 1)
        self._dump_dir_btn = QPushButton("Folder...", paths_box)
        self._dump_dir_btn.clicked.connect(self._browse_dump_dir)
        self._dump_nup_btn = QPushButton(".nup / .nx File...", paths_box)
        self._dump_nup_btn.clicked.connect(self._browse_nup_file)
        p_grid.addWidget(self._dump_dir_btn, 0, 2)
        p_grid.addWidget(self._dump_nup_btn, 0, 3)

        p_grid.addWidget(QLabel("Output Folder:", paths_box), 1, 0)
        self._out_edit = QLineEdit(paths_box)
        self._out_edit.setPlaceholderText(str(default_output_root()))
        self._out_edit.setToolTip("Destination folder for compiled PS5 loose files.")
        self._out_edit.textChanged.connect(self._persist_port_paths)
        p_grid.addWidget(self._out_edit, 1, 1)
        self._out_btn = QPushButton("Browse Folder...", paths_box)
        self._out_btn.clicked.connect(self._browse_out_dir)
        p_grid.addWidget(self._out_btn, 1, 2, 1, 2)

        self._out_disk_hint_lbl = QLabel(
            "Tip: Output drive speed directly impacts build time — use an internal SSD / NVMe (avoid slow HDDs or USB drives).",
            paths_box,
        )
        self._out_disk_hint_lbl.setStyleSheet("color: #93c5fd; font-size: 11px; font-weight: 600;")
        p_grid.addWidget(self._out_disk_hint_lbl, 2, 0, 1, 4)

        lay.addWidget(paths_box)

        opts_box = QGroupBox("PS5 Build && Deployment Options", page)
        o_lay = QVBoxLayout(opts_box)
        o_lay.setSpacing(8)

        # Contract-driven hidden controls (Option A: values come from each port's
        # port_config.json defaults; users tune graphics/HUD live in the PS5 in-game menu).
        self._res_lbl = QLabel("Resolution:", opts_box)
        self._res_lbl.setVisible(False)
        self._res_combo = QComboBox(opts_box)
        self._res_combo.addItems(["2560x1440", "3840x2160", "1920x1080", "1280x720"])
        self._res_combo.setVisible(False)

        self._fps_lbl = QLabel("Target Hz:", opts_box)
        self._fps_lbl.setVisible(False)
        self._fps_combo = QComboBox(opts_box)
        self._fps_combo.addItems(["60", "120", "30"])
        self._fps_combo.setVisible(False)

        self._fg_lbl = QLabel("FrameGen:", opts_box)
        self._fg_lbl.setVisible(False)
        self._fg_combo = QComboBox(opts_box)
        self._fg_combo.addItems(["off", "fsr3"])
        self._fg_combo.setVisible(False)

        hud_group = QWidget(opts_box)
        hud_row = QHBoxLayout(hud_group)
        hud_row.setContentsMargins(0, 0, 0, 0)
        hud_row.setSpacing(8)
        self._hud_check = QCheckBox("FPS HUD", hud_group)
        self._hud_check.setChecked(True)
        hud_row.addWidget(self._hud_check)
        self._hud_pos_lbl = QLabel("Position:", hud_group)
        self._hud_pos_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        hud_row.addWidget(self._hud_pos_lbl)
        self._hud_pos_combo = QComboBox(hud_group)
        for key, label in SUPPORTED_HUD_POSITIONS:
            self._hud_pos_combo.addItem(label, key)
        hud_row.addWidget(self._hud_pos_combo, 1)
        self._hud_check.toggled.connect(self._hud_pos_combo.setEnabled)
        hud_group.setVisible(False)
        self._hud_group = hud_group

        self._contract_defaults_lbl = QLabel("", opts_box)
        self._contract_defaults_lbl.setWordWrap(True)
        self._contract_defaults_lbl.setStyleSheet(
            "background: rgba(15, 23, 42, 185); color: #bae6fd;"
            "border: 1px solid rgba(56, 189, 248, 85); border-radius: 8px;"
            "padding: 6px 10px; font-size: 11.5px; font-weight: 600;"
        )
        o_lay.addWidget(self._contract_defaults_lbl)

        self._prompts_check = QCheckBox("PlayStation Prompts", opts_box)
        self._prompts_check.setChecked(True)
        # Single-file .ffpkg build option removed: loose files only (next major version runs natively on PS5 without .ffpkg).
        self._ffpkg_check = QCheckBox("Pack .ffpkg (Removed)", opts_box)
        self._ffpkg_check.setChecked(False)
        self._ffpkg_check.setEnabled(False)
        self._ffpkg_check.setVisible(False)
        self._dump_edit.textChanged.connect(lambda _t: self._refresh_preflight_estimate())
        self._out_edit.textChanged.connect(lambda _t: self._refresh_preflight_estimate())
        self._ffpkg_hint_lbl = QLabel(
            "Output format: Loose Files only (fast eboot.bin updates). Single-file .ffpkg has been removed — "
            "the next major version will run natively on PS5, where .ffpkg will not be supported.",
            opts_box,
        )
        self._ffpkg_hint_lbl.setWordWrap(True)
        self._ffpkg_hint_lbl.setStyleSheet("color: #f5c542; font-size: 11px; font-weight: 600;")
        self._auto_deploy_check = QCheckBox("Auto-Deploy to PS5 after Build", opts_box)
        self._auto_deploy_check.setToolTip("Automatically upload the completed build to your configured PS5 over FTP.")
        self._auto_deploy_check.clicked.connect(self._on_auto_deploy_clicked)
        self._auto_deploy_hint_lbl = QLabel(
            "Tip: Keep Auto-Deploy checked to install directly on your PS5. Only uncheck if you want to transfer files manually.",
            opts_box,
        )
        self._auto_deploy_hint_lbl.setWordWrap(True)
        self._auto_deploy_hint_lbl.setStyleSheet("color: #fb923c; font-size: 11px; font-weight: 600;")

        checks_grid = QGridLayout()
        checks_grid.setSpacing(8)
        checks_grid.setColumnStretch(0, 1)
        checks_grid.setColumnStretch(1, 1)
        checks_grid.addWidget(self._prompts_check, 0, 0)
        checks_grid.addWidget(self._auto_deploy_check, 0, 1)
        self._checks_grid = checks_grid
        o_lay.addLayout(checks_grid)
        o_lay.addWidget(self._ffpkg_hint_lbl)
        o_lay.addWidget(self._auto_deploy_hint_lbl)

        self._preflight_wrap = QFrame(opts_box)
        self._preflight_wrap.setVisible(False)
        self._preflight_wrap.setStyleSheet(
            "QFrame { background: rgba(15, 23, 42, 220); border: 1px solid rgba(56, 189, 248, 95); border-radius: 8px; }"
            "QLabel { border: none; background: transparent; color: #bae6fd; font-size: 11.5px; font-weight: 600; }"
        )
        pf_lay = QVBoxLayout(self._preflight_wrap)
        pf_lay.setContentsMargins(10, 7, 10, 7)
        pf_lay.setSpacing(5)
        self._preflight_lbl = QLabel("", self._preflight_wrap)
        self._preflight_lbl.setWordWrap(True)
        pf_lay.addWidget(self._preflight_lbl)

        self._disk_bars_row = QHBoxLayout()
        self._disk_bars_row.setSpacing(14)
        self._out_disk_bar_lbl = QLabel("", self._preflight_wrap)
        self._out_disk_bar = QProgressBar(self._preflight_wrap)
        self._out_disk_bar.setRange(0, 100)
        self._out_disk_bar.setTextVisible(False)
        self._out_disk_bar.setFixedHeight(8)
        self._out_disk_bar.setMinimumWidth(110)
        self._eng_disk_bar_lbl = QLabel("", self._preflight_wrap)
        self._eng_disk_bar = QProgressBar(self._preflight_wrap)
        self._eng_disk_bar.setRange(0, 100)
        self._eng_disk_bar.setTextVisible(False)
        self._eng_disk_bar.setFixedHeight(8)
        self._eng_disk_bar.setMinimumWidth(110)
        self._disk_bars_row.addWidget(self._out_disk_bar_lbl)
        self._disk_bars_row.addWidget(self._out_disk_bar, 1)
        self._disk_bars_row.addWidget(self._eng_disk_bar_lbl)
        self._disk_bars_row.addWidget(self._eng_disk_bar, 1)
        self._change_engine_drive_btn = QPushButton(i18n_t("change_engine_drive_btn"), self._preflight_wrap)
        self._change_engine_drive_btn.setObjectName("changeEngineDriveBtn")
        self._change_engine_drive_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._change_engine_drive_btn.setToolTip(i18n_t("change_engine_drive_tip"))
        self._change_engine_drive_btn.setStyleSheet(
            "QPushButton { background: rgba(30, 41, 59, 220); color: #fde68a; "
            "border: 1px solid rgba(245, 197, 66, 120); border-radius: 7px; "
            "padding: 2px 9px; font-size: 10.5px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(51, 65, 85, 240); color: #ffffff; border-color: #f5c542; }"
        )
        self._change_engine_drive_btn.setVisible(sys.platform == "win32")
        self._change_engine_drive_btn.clicked.connect(self.engine_location_requested.emit)
        self._disk_bars_row.addWidget(self._change_engine_drive_btn)
        pf_lay.addLayout(self._disk_bars_row)
        self._hw_workers_note_lbl = QLabel(i18n_t("hw_workers_note"), self._preflight_wrap)
        self._hw_workers_note_lbl.setObjectName("hwWorkersNoteLabel")
        self._hw_workers_note_lbl.setWordWrap(True)
        self._hw_workers_note_lbl.setStyleSheet(
            "color: #94a3b8; font-size: 10.5px; font-weight: 500; border: none; background: transparent;"
        )
        pf_lay.addWidget(self._hw_workers_note_lbl)
        o_lay.addWidget(self._preflight_wrap)

        lay.addWidget(opts_box)

        ps5_row = QHBoxLayout()
        ps5_row.setSpacing(8)
        self._ps5_status_badge = QLabel("PS5 Target: Not configured · Internal SSD (/data)", page)
        self._ps5_status_badge.setStyleSheet(
            "background: rgba(16, 24, 42, 220); color: #a9bee0;"
            "border: 1px solid rgba(255, 255, 255, 26); border-radius: 10px; padding: 6px 12px;"
        )
        ps5_row.addWidget(self._ps5_status_badge, 1)
        self._ps5_setup_btn = QPushButton("PS5 Setup...", page)
        self._ps5_setup_btn.setToolTip("Configure PS5 IP, FTP port, and target SSD (Internal SSD or M.2 SSD).")
        self._ps5_setup_btn.clicked.connect(self._open_ps5_dialog)
        ps5_row.addWidget(self._ps5_setup_btn)
        self._detect_ps5_btn = QPushButton("Detect on PS5", page)
        self._detect_ps5_btn.clicked.connect(self._detect_ps5_title)
        self._detect_ps5_btn.setVisible(False)
        ps5_row.addWidget(self._detect_ps5_btn)
        self._uninstall_ps5_btn = QPushButton("Uninstall from PS5...", page)
        self._uninstall_ps5_btn.setToolTip(
            "Cleanly remove this game's files or .ffpkg from PS5 over FTP without touching your save games."
        )
        self._uninstall_ps5_btn.setStyleSheet(
            "QPushButton { background: rgba(127, 29, 29, 150); color: #fecaca; "
            "border: 1px solid rgba(248, 113, 113, 130); border-radius: 8px; padding: 6px 12px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(185, 28, 28, 200); border-color: rgba(252, 165, 165, 200); }"
            "QPushButton:disabled { background: rgba(40, 44, 58, 120); color: #64748b; border-color: rgba(255,255,255,20); }"
        )
        self._uninstall_ps5_btn.clicked.connect(self._confirm_and_uninstall_ps5_title)
        ps5_row.addWidget(self._uninstall_ps5_btn)
        lay.addLayout(ps5_row)

        self._progress_bar = SixStageProgressBar(page)
        self._progress_bar.cancel_requested.connect(self.request_cancel_all)
        lay.addWidget(self._progress_bar)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self._build_btn = QPushButton("Build PS5", page)
        self._build_btn.setToolTip("Build the PS5 port from your decrypted game dump.")
        self._build_btn.clicked.connect(lambda: self._start_build("build"))
        self._deploy_btn = QPushButton("Deploy to PS5 (FTP)", page)
        self._deploy_btn.setToolTip(
            "Upload the built loose files to your PS5 over FTP."
        )
        self._deploy_btn.clicked.connect(self._start_smart_deploy)
        self._fast_update_btn = QPushButton("Send eboot.bin (Fast Update)", page)
        self._fast_update_btn.setToolTip(
            "Upload only eboot.bin to an existing PS5 install (skips RomFS and keeps your saves intact)."
        )
        self._fast_update_btn.clicked.connect(lambda: self._start_deploy_title(fast_update=True))
        actions.addWidget(self._build_btn, 1)
        actions.addWidget(self._deploy_btn, 1)
        actions.addWidget(self._fast_update_btn, 1)
        lay.addLayout(actions)

        log_hdr = QHBoxLayout()
        self._log_toggle_btn = QPushButton("Hide Build Log", page)
        self._log_toggle_btn.setCheckable(True)
        self._log_toggle_btn.setChecked(True)
        self._log_toggle_btn.clicked.connect(self._toggle_build_log)
        log_hdr.addWidget(self._log_toggle_btn)
        log_hdr.addStretch(1)
        self._report_fail_btn = QPushButton("Report Error on GitHub...", page)
        self._report_fail_btn.setVisible(False)
        self._report_fail_btn.setToolTip(
            "Bundle this build/FTP log (sanitized) + PS5 logs into a diagnostic .zip and open a pre-filled GitHub Issue."
        )
        self._report_fail_btn.setStyleSheet(
            "QPushButton { background: rgba(180, 83, 9, 150); color: #fef3c7; "
            "border: 1px solid rgba(251, 191, 36, 160); border-radius: 8px; padding: 4px 12px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(217, 119, 6, 200); border-color: #fde68a; }"
        )
        self._report_fail_btn.clicked.connect(self._open_report_from_failure)
        log_hdr.addWidget(self._report_fail_btn)
        lay.addLayout(log_hdr)

        self._build_log = QPlainTextEdit(page)
        self._build_log.setReadOnly(True)
        self._build_log.setMaximumBlockCount(2000)
        self._build_log.setMinimumHeight(130)
        self._build_log.setPlaceholderText("Headless build & FTP transfer logs appear here...")
        lay.addWidget(self._build_log, 1)

        return page

    # ── Tab 2: Conditional Mods ──────────────────────────────────────────────

    def _create_mods_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self._mods_browser = ModsBrowserWidget(offline_preview=self._offline_preview, parent=page)
        self._mods_browser.install_mod_requested.connect(self._install_gb_mod)
        self._mods_browser.stage_folder_requested.connect(self._stage_mod_folder)
        self._mods_browser.stage_archive_requested.connect(self._stage_mod_archive)
        self._mods_browser.upload_staged_requested.connect(self._upload_staged_mod)
        self._mods_browser.push_queue_requested.connect(self._push_all_staged_mods)
        self._mods_browser.remove_staged_requested.connect(self._remove_staged_mod)
        self._mods_browser.refresh_remote_requested.connect(self._refresh_remote_mods)
        self._mods_browser.delete_remote_requested.connect(self._delete_remote_mod_by_name)
        lay.addWidget(self._mods_browser, 1)
        return page

    # ── Tab 3: Saves & Logs ──────────────────────────────────────────────────

    def _create_saves_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(10)

        saves_box = QGroupBox("PS5 Save Game Manager (Auto-Backup && Emulator Import)", page)
        s_lay = QVBoxLayout(saves_box)

        top_row = QHBoxLayout()
        self._refresh_saves_btn = QPushButton("Refresh Save Profiles", saves_box)
        self._refresh_saves_btn.clicked.connect(self._refresh_save_profiles)
        top_row.addWidget(self._refresh_saves_btn)
        top_row.addWidget(QLabel("PS5 User / Profile:", saves_box))
        self._save_profile_combo = QComboBox(saves_box)
        self._save_profile_combo.setMinimumWidth(210)
        self._save_profile_combo.addItem("default", "default")
        self._save_profile_combo.currentIndexChanged.connect(self._on_save_profile_combo_changed)
        top_row.addWidget(self._save_profile_combo)
        self._save_profile_edit = QLineEdit("default", saves_box)
        self._save_profile_edit.setVisible(False)
        top_row.addStretch(1)
        self._open_backups_dir_btn = QPushButton(i18n_t("backup_open_btn"), saves_box)
        self._open_backups_dir_btn.clicked.connect(self._open_save_backups_folder)
        top_row.addWidget(self._open_backups_dir_btn)
        s_lay.addLayout(top_row)

        self._saves_table = QTableWidget(0, 4, saves_box)
        self._saves_table.setHorizontalHeaderLabels(["Profile", "Storage", "Files", "Size (Bytes)"])
        self._saves_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._saves_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._saves_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._saves_table.setMaximumHeight(140)
        self._saves_table.cellClicked.connect(self._on_saves_table_row_clicked)
        s_lay.addWidget(self._saves_table)

        # Auto-detected local PC Switch emulator saves (Eden / Ryujinx / Citron / Sudachi / Suyu / Torzu / Yuzu)
        emu_row = QHBoxLayout()
        emu_row.setSpacing(8)
        self._emu_detect_lbl = QLabel(i18n_t("emu_detect_label"), saves_box)
        self._emu_detect_lbl.setStyleSheet("color: #cbd5e1; font-size: 11.5px; font-weight: 700;")
        emu_row.addWidget(self._emu_detect_lbl)
        self._emu_saves_combo = QComboBox(saves_box)
        self._emu_saves_combo.setMinimumWidth(260)
        emu_row.addWidget(self._emu_saves_combo, 1)
        self._emu_rescan_btn = QPushButton(i18n_t("emu_rescan_btn"), saves_box)
        self._emu_rescan_btn.clicked.connect(self._refresh_detected_emulator_saves)
        emu_row.addWidget(self._emu_rescan_btn)
        self._emu_send_btn = QPushButton(i18n_t("emu_send_btn"), saves_box)
        self._emu_send_btn.setEnabled(False)
        self._emu_send_btn.clicked.connect(self._import_detected_emulator_save)
        emu_row.addWidget(self._emu_send_btn)
        s_lay.addLayout(emu_row)

        s_btns = QHBoxLayout()
        self._export_save_zip_btn = QPushButton("Export Save (.zip)", saves_box)
        self._export_save_zip_btn.clicked.connect(lambda: self._export_saves(as_zip=True))
        self._export_save_dir_btn = QPushButton("Export Save Folder", saves_box)
        self._export_save_dir_btn.clicked.connect(lambda: self._export_saves(as_zip=False))
        self._import_emu_folder_btn = QPushButton(i18n_t("import_emu_folder_btn"), saves_box)
        self._import_emu_folder_btn.clicked.connect(lambda: self._import_saves(as_folder=True))
        self._import_save_btn = QPushButton(i18n_t("import_save_zip_btn"), saves_box)
        self._import_save_btn.clicked.connect(lambda: self._import_saves(as_folder=False))
        s_btns.addWidget(self._export_save_zip_btn)
        s_btns.addWidget(self._export_save_dir_btn)
        s_btns.addWidget(self._import_emu_folder_btn)
        s_btns.addWidget(self._import_save_btn)
        s_lay.addLayout(s_btns)

        self._import_emu_hint_lbl = QLabel(i18n_t("import_emu_hint"), saves_box)
        self._import_emu_hint_lbl.setWordWrap(True)
        self._import_emu_hint_lbl.setStyleSheet("color: #93c5fd; font-size: 11px; font-weight: 600;")
        s_lay.addWidget(self._import_emu_hint_lbl)
        lay.addWidget(saves_box)

        logs_box = QGroupBox("PS5 Crash && Runtime Logs", page)
        lg_lay = QVBoxLayout(logs_box)
        lg_btns = QHBoxLayout()
        self._pull_logs_btn = QPushButton("Pull PS5 Logs", logs_box)
        self._pull_logs_btn.clicked.connect(self._pull_ps5_logs)
        self._open_logs_btn = QPushButton("Open Logs Folder", logs_box)
        self._open_logs_btn.clicked.connect(self._open_logs_folder)
        self._logs_status_lbl = QLabel("Ready.", logs_box)
        self._logs_status_lbl.setStyleSheet("color: #9bb0cf; font-size: 11.5px;")
        lg_btns.addWidget(self._pull_logs_btn)
        lg_btns.addWidget(self._open_logs_btn)
        lg_btns.addWidget(self._logs_status_lbl, 1)
        lg_lay.addLayout(lg_btns)

        split = QHBoxLayout()
        self._logs_list = QListWidget(logs_box)
        self._logs_list.setMaximumWidth(270)
        self._logs_list.currentRowChanged.connect(self._on_log_selected)
        self._log_viewer = QPlainTextEdit(logs_box)
        self._log_viewer.setReadOnly(True)
        self._log_viewer.setPlaceholderText("Select a pulled PS5 log file to inspect UTF-8 output...")
        split.addWidget(self._logs_list)
        split.addWidget(self._log_viewer, 1)
        lg_lay.addLayout(split, 1)

        lay.addWidget(logs_box, 1)

        issue_box = QGroupBox("Report Issue && Extract PS5 Logs (GitHub)", page)
        ib_lay = QVBoxLayout(issue_box)
        ib_lay.setSpacing(8)
        ib_hint = QLabel(
            "Pulls PS5 runtime logs via FTP (100% read-only, saves excluded), sanitizes local IP/usernames, "
            "bundles a diagnostic .zip + optional screenshots, and opens a pre-filled GitHub Issue.",
            issue_box,
        )
        ib_hint.setWordWrap(True)
        ib_hint.setStyleSheet("color: #9bb0cf; font-size: 11.5px;")
        ib_lay.addWidget(ib_hint)

        target_row = QHBoxLayout()
        target_row.setSpacing(8)
        self._issue_target_lbl = QLabel(i18n_t("issue_target_label"), issue_box)
        self._issue_target_combo = QComboBox(issue_box)
        self._issue_target_combo.setObjectName("issueTargetCombo")
        self._issue_target_combo.addItem(i18n_t("issue_target_port", repo="(port repo)"), "port")
        self._issue_target_combo.addItem(i18n_t("issue_target_hub", repo=GITHUB_REPO), "hub")
        target_row.addWidget(self._issue_target_lbl)
        target_row.addWidget(self._issue_target_combo, 1)
        ib_lay.addLayout(target_row)

        ib_lay.addWidget(QLabel("Issue Title", issue_box))
        self._issue_title_edit = QLineEdit(issue_box)
        self._issue_title_edit.setPlaceholderText("e.g. Black screen after intro cutscene in Chapter 1")
        ib_lay.addWidget(self._issue_title_edit)

        ib_lay.addWidget(QLabel("Description / Steps to Reproduce", issue_box))
        self._issue_desc_edit = QPlainTextEdit(issue_box)
        self._issue_desc_edit.setPlaceholderText(
            "Describe what happened, what resolution/mode (.ffpkg or loose) you used, and how to reproduce it..."
        )
        self._issue_desc_edit.setMaximumHeight(92)
        ib_lay.addWidget(self._issue_desc_edit)

        shot_row = QHBoxLayout()
        shot_row.setSpacing(8)
        self._attach_shots_btn = QPushButton("Attach Screenshots...", issue_box)
        self._attach_shots_btn.clicked.connect(self._attach_issue_screenshots)
        self._clear_shots_btn = QPushButton("Clear", issue_box)
        self._clear_shots_btn.clicked.connect(self._clear_issue_screenshots)
        self._issue_shots_lbl = QLabel("No screenshots attached (optional)", issue_box)
        self._issue_shots_lbl.setStyleSheet("color: #8ea6cb; font-size: 11.5px;")
        shot_row.addWidget(self._attach_shots_btn)
        shot_row.addWidget(self._clear_shots_btn)
        shot_row.addWidget(self._issue_shots_lbl, 1)
        ib_lay.addLayout(shot_row)

        ib_btns = QHBoxLayout()
        ib_btns.setSpacing(8)
        self._extract_zip_btn = QPushButton("Extract Logs (.zip)", issue_box)
        self._extract_zip_btn.clicked.connect(lambda: self._run_bug_report(open_github=False))
        self._open_issue_btn = QPushButton("Extract Logs && Open GitHub Issue", issue_box)
        self._open_issue_btn.setStyleSheet(
            "QPushButton { background: rgba(245, 197, 66, 36); color: #fef3c7;"
            "  border: 1px solid #f5c542; border-radius: 9px; padding: 7px 14px; font-weight: 800; }"
            "QPushButton:hover { background: rgba(245, 197, 66, 80); color: #ffffff; }"
        )
        self._open_issue_btn.clicked.connect(lambda: self._run_bug_report(open_github=True))
        self._issue_status_lbl = QLabel("", issue_box)
        self._issue_status_lbl.setStyleSheet("color: #34d399; font-size: 11.5px; font-weight: 700;")
        ib_btns.addWidget(self._extract_zip_btn)
        ib_btns.addWidget(self._open_issue_btn)
        ib_btns.addWidget(self._issue_status_lbl, 1)
        ib_lay.addLayout(ib_btns)

        lay.addWidget(issue_box)
        return page

    # ── Tab 4: Artwork (Strictly 1 Unified Cover Image) ──────────────────────

    def _create_artwork_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(10)

        src_box = QGroupBox("Unified Single Cover Image (24-bit RGB PS5 Output)", page)
        s_lay = QVBoxLayout(src_box)

        pick_row = QHBoxLayout()
        pick_row.addWidget(QLabel("Cover Image:", src_box))
        self._cover_path_edit = QLineEdit(src_box)
        self._cover_path_edit.setPlaceholderText("Local PNG / JPG / WEBP path or paste https:// image URL and click Fetch URL...")
        self._cover_path_edit.textChanged.connect(self.refresh_artwork_preview)
        self._cover_path_edit.returnPressed.connect(self._on_cover_edit_return)
        pick_row.addWidget(self._cover_path_edit, 1)
        self._fetch_cover_btn = QPushButton("Fetch URL", src_box)
        self._fetch_cover_btn.setToolTip("Download the image from the pasted http(s):// URL and load live previews.")
        self._fetch_cover_btn.clicked.connect(lambda _chk=False: self._fetch_artwork_url())
        self._pick_cover_btn = QPushButton("Choose File...", src_box)
        self._pick_cover_btn.clicked.connect(self._browse_cover_image)
        self._reset_artwork_btn = QPushButton("Reset to Default", src_box)
        self._reset_artwork_btn.clicked.connect(self._reset_artwork_cover)
        pick_row.addWidget(self._fetch_cover_btn)
        pick_row.addWidget(self._pick_cover_btn)
        pick_row.addWidget(self._reset_artwork_btn)
        s_lay.addLayout(pick_row)

        opts_row = QHBoxLayout()
        opts_row.setSpacing(14)

        opts_row.addWidget(QLabel("Zoom:", src_box))
        self._zoom_slider = QSlider(Qt.Orientation.Horizontal, src_box)
        self._zoom_slider.setRange(100, 300)
        self._zoom_slider.setValue(100)
        self._zoom_slider.valueChanged.connect(self.refresh_artwork_preview)
        opts_row.addWidget(self._zoom_slider, 1)

        opts_row.addWidget(QLabel("Offset X:", src_box))
        self._offset_x_slider = QSlider(Qt.Orientation.Horizontal, src_box)
        self._offset_x_slider.setRange(-100, 100)
        self._offset_x_slider.setValue(0)
        self._offset_x_slider.valueChanged.connect(self.refresh_artwork_preview)
        opts_row.addWidget(self._offset_x_slider, 1)

        opts_row.addWidget(QLabel("Offset Y:", src_box))
        self._offset_y_slider = QSlider(Qt.Orientation.Horizontal, src_box)
        self._offset_y_slider.setRange(-100, 100)
        self._offset_y_slider.setValue(0)
        self._offset_y_slider.valueChanged.connect(self.refresh_artwork_preview)
        opts_row.addWidget(self._offset_y_slider, 1)

        s_lay.addLayout(opts_row)
        mode_note = QLabel(
            "Hub 2:3 Card automatically uses Contain (Blurred Backdrop) · PS5 Icon & Home Hero use Cover (Fill Crop).",
            src_box,
        )
        mode_note.setStyleSheet("color: #93c5fd; font-size: 11px; font-weight: 600;")
        s_lay.addWidget(mode_note)
        lay.addWidget(src_box)

        prev_box = QGroupBox("Live Previews (Hub 2:3 Card · PS5 512×512 Icon · PS5 4K BC7 Home Hero)", page)
        pv_lay = QHBoxLayout(prev_box)
        pv_lay.setSpacing(14)

        self._preview_card_lbl = self._make_preview_slot(prev_box, "2:3 Hub Card", (160, 240))
        self._preview_icon_lbl = self._make_preview_slot(prev_box, "icon0.png (512×512)", (200, 200))
        self._preview_hero_lbl = self._make_preview_slot(prev_box, "pic0.dds / pic1.dds (4K BC7)", (356, 200))

        for title, lbl in (
            ("2:3 Hub Card", self._preview_card_lbl),
            ("PS5 icon0.png (512×512)", self._preview_icon_lbl),
            ("PS5 pic0.dds / pic1.dds (4K BC7)", self._preview_hero_lbl),
        ):
            col = QVBoxLayout()
            col.setSpacing(8)
            col.addStretch(1)
            cap = QLabel(title, prev_box)
            cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cap.setStyleSheet("color: #9eb3d2; font-size: 11px; font-weight: 700;")
            col.addWidget(cap, 0, Qt.AlignmentFlag.AlignHCenter)
            col.addWidget(lbl, 0, Qt.AlignmentFlag.AlignHCenter)
            col.addStretch(1)
            pv_lay.addLayout(col)

        lay.addWidget(prev_box, 1)

        self._artwork_banner = QLabel("", page)
        self._artwork_banner.setVisible(False)
        self._artwork_banner.setStyleSheet(
            "background: rgba(16, 185, 129, 44); color: #a7f3d0;"
            "border: 1px solid rgba(52, 211, 153, 185); border-radius: 10px;"
            "padding: 8px 14px; font-size: 12.5px; font-weight: 800;"
        )
        lay.addWidget(self._artwork_banner)

        art_btns = QHBoxLayout()
        self._apply_artwork_btn = QPushButton("Generate && Apply to Hub", page)
        self._apply_artwork_btn.clicked.connect(self._apply_artwork_cover)
        self._deploy_artwork_btn = QPushButton("Deploy Artwork to PS5", page)
        self._deploy_artwork_btn.clicked.connect(self._deploy_artwork_to_ps5)
        self._artwork_status_lbl = QLabel("Select 1 cover image to generate PS5 icon0.png (512×512) + 4K BC7 pic0.dds / pic1.dds.", page)
        self._artwork_status_lbl.setStyleSheet("color: #9eb3d2; font-size: 11.5px;")
        art_btns.addWidget(self._apply_artwork_btn)
        art_btns.addWidget(self._deploy_artwork_btn)
        art_btns.addWidget(self._artwork_status_lbl, 1)
        lay.addLayout(art_btns)

        return page

    @staticmethod
    def _make_preview_slot(parent: QWidget, placeholder: str, size: tuple[int, int]) -> QLabel:
        lbl = QLabel(placeholder, parent)
        lbl.setFixedSize(size[0], size[1])
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet(
            "background: rgba(8, 13, 24, 240); color: #6f84a6;"
            "border: 1px solid rgba(255, 255, 255, 32); border-radius: 10px; font-size: 11px;"
        )
        return lbl

    # ── Public API & State Sync ──────────────────────────────────────────────

    def current_port(self) -> PortEntry | None:
        return self._port

    def ps5_config(self) -> PS5ConnectionConfig:
        return self._ps5_cfg

    def _storage_label(self) -> str:
        root = normalize_ps5_storage(self._ps5_cfg.storage_root)
        return STORAGE_ROOT_LABELS.get(root, root)

    def _refresh_ps5_target_badge(self) -> None:
        storage_txt = self._storage_label()
        if self._ps5_cfg.host:
            host_txt = f"{self._ps5_cfg.host}:{self._ps5_cfg.port}"
        else:
            host_txt = "Not configured (click PS5 Setup...)"
        tid = f" · {self._port.title_id}" if self._port is not None else ""
        self._ps5_status_badge.setText(f"PS5 Target: {host_txt} · {storage_txt}{tid}")

    def set_ps5_config(self, cfg: PS5ConnectionConfig) -> None:
        self._ps5_cfg = PS5ConnectionConfig(
            host=cfg.host.strip(),
            port=int(cfg.port) if 1 <= int(cfg.port) <= 65535 else 2121,
            storage_root=normalize_ps5_storage(cfg.storage_root),
            timeout=cfg.timeout,
            username=cfg.username,
            password=cfg.password,
        )
        self._refresh_ps5_target_badge()
        self._mods_browser.set_has_ps5(bool(self._ps5_cfg.host))
        if self._port is not None:
            slug = resolve_data_slug(self._port, self._port_config)
            self._mods_browser.set_remote_mods_path_label(f"{self._ps5_cfg.storage_root}/{slug}/mods/")

    def is_mods_tab_visible(self) -> bool:
        return self._tab_bar.is_tab_visible("mods")

    def current_tab_key(self) -> str:
        return self._tab_bar.current_key()

    def set_current_tab(self, key: str) -> bool:
        ok = self._tab_bar.set_current_tab(key, emit=True)
        if ok:
            self._on_tab_changed(key)
        return ok

    def _on_tab_changed(self, key: str) -> None:
        prev_key = self._active_tab_key
        self._active_tab_key = key
        if self.isVisible() and not self._loading_port and prev_key != key:
            self.tab_switched.emit()
        page = self._tab_pages.get(key)
        if page is not None:
            idx = list(self._tab_pages.keys()).index(key)
            self._tab_stack.setCurrentIndex(idx)
        if (
            key == "mods"
            and self._port is not None
            and not self._offline_preview
            and self._mods_loaded_session_id != self._port_session_id
        ):
            self._mods_loaded_session_id = self._port_session_id
            if resolve_gamebanana_game_id(self._port, self._port_config) > 0:
                self._mods_browser.trigger_search()
            if self._ps5_cfg.host:
                self._refresh_remote_mods()
        if (
            key == "saves"
            and self._port is not None
            and not self._offline_preview
            and self._ps5_cfg.host
            and getattr(self, "_saves_loaded_session_id", -1) != self._port_session_id
        ):
            self._saves_loaded_session_id = self._port_session_id
            self._refresh_save_profiles()

    def set_port(self, port: PortEntry, port_config: dict[str, Any] | None = None) -> None:
        prev_port = self._port
        if prev_port is not None and prev_port.id != port.id and hasattr(self, "_build_log"):
            prev_log = self._build_log.toPlainText().strip()
            if prev_log:
                save_build_log_history(prev_port.id, prev_log)
            self._build_log.clear()
        self._port_session_id += 1
        self._mods_loaded_session_id = -1
        self._saves_loaded_session_id = -1
        self._port = port
        self._port_config = dict(port_config) if port_config else {}
        self.clear_busy_notice()
        self._refresh_dump_input()

        self._title_badge.setText(port.title_id)
        self._game_title_lbl.setText(port.name)
        self._refresh_origin_chip()
        self._refresh_issue_target_options()
        self._apply_port_theme(port)

        supports_mods = port_supports_mods(port, self._port_config)
        self._tab_bar.set_tab_visible("mods", supports_mods)

        # Populate hidden internal controls from the port's mandatory contract defaults (Option A)
        def_res = resolve_default_resolution(port, self._port_config)
        idx_res = self._res_combo.findText(def_res)
        self._res_combo.setCurrentIndex(idx_res if idx_res >= 0 else 0)

        def_hz = resolve_default_fps_cap(port, self._port_config)
        idx_hz = self._fps_combo.findText(str(def_hz))
        self._fps_combo.setCurrentIndex(idx_hz if idx_hz >= 0 else 0)

        fg_def = resolve_default_framegen(port, self._port_config)
        idx_fg = self._fg_combo.findText(fg_def)
        self._fg_combo.setCurrentIndex(idx_fg if idx_fg >= 0 else 0)

        def_hud_on = resolve_default_fps_hud(port, self._port_config)
        self._hud_check.setChecked(def_hud_on)
        def_pos = resolve_default_hud_pos(port, self._port_config)
        idx_pos = self._hud_pos_combo.findData(def_pos)
        if idx_pos >= 0:
            self._hud_pos_combo.setCurrentIndex(idx_pos)
        self._hud_pos_combo.setEnabled(def_hud_on)

        # Keep graphics/HUD selectors hidden — users adjust them live from the PS5 in-game menu
        self._res_lbl.setVisible(False)
        self._res_combo.setVisible(False)
        self._fps_lbl.setVisible(False)
        self._fps_combo.setVisible(False)
        self._fg_lbl.setVisible(False)
        self._fg_combo.setVisible(False)
        self._hud_group.setVisible(False)
        self._hud_check.setVisible(False)
        self._hud_pos_lbl.setVisible(False)
        self._hud_pos_combo.setVisible(False)
        self._refresh_contract_defaults_label()
        gb_id = resolve_gamebanana_game_id(port, self._port_config)
        self._mods_browser.configure_port(
            game_id=gb_id,
            port_name=port.name,
            accent=port.accent,
            has_ps5=bool(self._ps5_cfg.host),
        )
        slug = resolve_data_slug(port, self._port_config)
        self._mods_browser.set_remote_mods_path_label(f"{self._ps5_cfg.storage_root}/{slug}/mods/")
        self._mods_browser.set_remote_mods([])
        self._artwork_banner.setVisible(False)
        self._issue_screenshots.clear()
        self._issue_shots_lbl.setText("No screenshots attached (optional)")
        self._issue_status_lbl.clear()

        self._loading_port = True
        try:
            saved = get_port_paths(port.id)
            self._dump_edit.setText(saved["dump_path"])
            saved_out = saved["out_root"].strip()
            if saved_out and is_ephemeral_mount_path(saved_out):
                saved_out = ""
            self._out_edit.setPlaceholderText(str(default_output_root() / port.id))
            self._out_edit.setText(saved_out)

            custom_cover = source_cover_path(port.id) or get_custom_cover(port.id)
            self._cover_path_edit.setText(str(custom_cover) if custom_cover else "")
        finally:
            self._loading_port = False

        self._refresh_staged_mods_list()
        self.refresh_artwork_preview()
        self._progress_bar.reset()
        self._report_fail_btn.setVisible(False)
        self._refresh_ps5_target_badge()
        self._classic_btn.setVisible(False)
        self._ffpkg_check.blockSignals(True)
        self._ffpkg_check.setChecked(False)
        self._ffpkg_check.blockSignals(False)
        if self._ps5_connected and self._ps5_cfg.host:
            self._auto_deploy_check.setChecked(True)
        self._refresh_deploy_buttons_state()
        self._refresh_preflight_estimate()
        self._refresh_local_backups_list()
        self._refresh_version_chip()
        self.apply_language()
        self._mods_browser.set_has_ps5(bool(self._ps5_cfg.host))
        if self._port is not None:
            slug = resolve_data_slug(self._port, self._port_config)
            self._mods_browser.set_remote_mods_path_label(f"{self._ps5_cfg.storage_root}/{slug}/mods/")
        self.set_current_tab("build")
        self.update()

    def _apply_port_theme(self, port: PortEntry) -> None:
        self._tab_bar.set_accent(port.accent, port.accent2)
        self._progress_bar.set_accent(port.accent, port.accent2)
        a = _qcolor(port.accent)
        a2 = _qcolor(port.accent2, "#f5c542")
        self._title_badge.setStyleSheet(
            f"background: rgba({a.red()}, {a.green()}, {a.blue()}, 48); color: #eef5ff;"
            f"border: 1px solid rgba({a2.red()}, {a2.green()}, {a2.blue()}, 170); border-radius: 9px;"
            "padding: 4px 10px; font-size: 11px; font-weight: 800;"
        )
        self._build_btn.setStyleSheet(
            f"QPushButton {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {a.name()}, stop:1 {a2.name()});"
            "  color: #080d18; border: 1px solid rgba(255,255,255,80); border-radius: 10px; padding: 7px 16px; font-weight: 800; }"
            "QPushButton:hover { border-color: #ffffff; }"
        )

    def _sync_settings_from_prefs(self) -> None:
        self._loading_port = True
        try:
            prefs = get_ps5_prefs()
            cfg = PS5ConnectionConfig(
                host=str(prefs.get("ps5_ip", "")),
                port=int(prefs.get("ps5_port", 2121)),
                storage_root=normalize_ps5_storage(prefs.get("ps5_storage")),
            )
            self.set_ps5_config(cfg)
            self._out_edit.setPlaceholderText(str(default_output_root()))
        finally:
            self._loading_port = False

    def set_runtime_status(self, status: RuntimeStatus) -> None:
        """Accept asynchronous runtime probe updates from the parent Hub window."""
        self._last_runtime_status = status

    def show_busy_notice(self, message: str) -> None:
        """Display a prominent inline notice inside the workspace while an operation is active."""
        self._busy_banner.setText(message)
        self._busy_banner.setVisible(True)
        self._busy_banner_box.setVisible(True)

    def clear_busy_notice(self) -> None:
        self._busy_banner.clear()
        self._busy_banner.setVisible(False)
        self._busy_banner_box.setVisible(False)

    # ── Worker Tracking & Lifecycle ──────────────────────────────────────────

    def _track_worker(self, worker: QThread, *, write: bool = False, label: str = "") -> None:
        if worker not in self._workers:
            self._workers.append(worker)
        if write:
            self._write_workers.add(worker)
        if label:
            self._worker_labels[worker] = label
        worker.finished.connect(lambda w=worker: self._on_worker_finished(w))

    def _on_worker_finished(self, worker: QThread) -> None:
        if worker in self._workers:
            self._workers.remove(worker)
        self._write_workers.discard(worker)
        self._worker_labels.pop(worker, None)
        if worker is self._build_worker:
            self._build_worker = None
        if not worker.isRunning():
            worker.setParent(None)
        if not self.is_write_busy():
            self.clear_busy_notice()
        self._refresh_deploy_buttons_state()

    def active_write_summary(self) -> str:
        """Human-readable name of the active build/transfer blocking new write actions."""
        labels: list[str] = []
        if self._build_worker is not None and self._build_worker.isRunning():
            labels.append(self._worker_labels.get(self._build_worker, "Build PS5"))
        for w in list(self._write_workers):
            if w.isRunning():
                labels.append(self._worker_labels.get(w, "PS5 transfer"))
        return ", ".join(dict.fromkeys(labels)) if labels else "build or transfer"

    def is_busy(self) -> bool:
        if self._build_worker is not None and self._build_worker.isRunning():
            return True
        if self._mods_browser.is_busy():
            return True
        if bool(self._write_workers):
            return True
        return any(w.isRunning() for w in self._workers)

    def is_write_busy(self) -> bool:
        """Return True if a build or mutating transfer/write worker is actively running.

        Read-only background queries (such as GameBanana mod search / thumbnail fetches in
        ``ModsBrowserWidget``) must NEVER block ``Build PS5``, FTP actions, or ``← Home``.
        """
        if self._build_worker is not None and self._build_worker.isRunning():
            return True
        if bool(self._write_workers):
            return True
        # Preserve test hooks that monkeypatch ``ws.is_busy`` without real threads running.
        if (
            not self._mods_browser.is_busy()
            and not any(w.isRunning() for w in self._workers)
            and self.is_busy()
        ):
            return True
        return False

    def request_cancel_all(self) -> None:
        if self._build_worker is not None and self._build_worker.isRunning():
            self._build_worker.request_cancel("keep")
        for w in list(self._workers):
            if w.isRunning():
                w.requestInterruption()
        # Detach any non-build write workers so a stuck network call can never trap the user.
        for w in list(self._write_workers):
            if w is not self._build_worker:
                self._write_workers.discard(w)
                self._worker_labels.pop(w, None)
        if not self.is_write_busy():
            self.clear_busy_notice()
            self._refresh_deploy_buttons_state()

    def shutdown_workers(self, timeout_ms: int = 500) -> None:
        self._mods_browser.shutdown_workers()
        self.request_cancel_all()
        all_threads: list[QThread] = []
        seen: set[int] = set()
        for w in ([self._build_worker] if self._build_worker else []) + list(self._workers):
            if isinstance(w, QThread) and id(w) not in seen:
                seen.add(id(w))
                all_threads.append(w)
        for w in all_threads:
            if not w.isRunning():
                continue
            w.requestInterruption()
            if not w.wait(timeout_ms):
                for sig_name in ("succeeded", "failed", "progress_msg", "finished_ok", "cancelled", "stage_changed", "progress", "log_line", "finished"):
                    sig = getattr(w, sig_name, None)
                    if sig is not None:
                        try:
                            sig.disconnect()
                        except TypeError:
                            pass
                w.setParent(None)
                _DETACHED_WORKSPACE_WORKERS.add(w)
                w.finished.connect(lambda t=w: _DETACHED_WORKSPACE_WORKERS.discard(t))
        self._workers.clear()
        self._write_workers.clear()
        self._build_worker = None

    def _run_task(
        self,
        fn: Callable[[Callable[[str], None]], Any],
        on_ok: Callable[[Any], None],
        on_err: Callable[[str], None],
        on_msg: Callable[[str], None] | None = None,
        *,
        write: bool = False,
        label: str = "",
    ) -> _TaskWorker:
        sid = self._port_session_id
        worker = _TaskWorker(fn, self)
        self._track_worker(worker, write=write, label=label)

        def _guard_ok(res: Any) -> None:
            if sid == self._port_session_id:
                on_ok(res)

        def _guard_err(err: str) -> None:
            if sid == self._port_session_id:
                on_err(err)

        worker.succeeded.connect(_guard_ok)
        worker.failed.connect(_guard_err)
        if on_msg is not None:

            def _guard_msg(msg: str) -> None:
                if sid == self._port_session_id:
                    on_msg(msg)

            worker.progress_msg.connect(_guard_msg)
        worker.start()
        return worker

    # ── Build & Deploy Handlers ──────────────────────────────────────────────

    def _persist_port_paths(self) -> None:
        if self._loading_port or self._port is None:
            return
        raw_out = self._out_edit.text().strip()
        if raw_out and is_ephemeral_mount_path(raw_out):
            raw_out = ""
        set_port_paths(
            self._port.id,
            dump_path=self._dump_edit.text().strip(),
            out_root=raw_out,
        )
        self._refresh_deploy_buttons_state()

    @staticmethod
    def _default_out_for_dump(dump_path: str) -> str:
        """Derive sibling ``out`` folder one level above the selected dump (``F:/Game/Dump`` -> ``F:/Game/out``)."""
        p = Path(dump_path)
        base = p.parent if p.suffix.lower() in (".nup", ".nx") else p
        parent = base.parent if base.parent != base else base
        return str(parent / "out")

    def _game_input(self) -> str:
        return resolve_game_input(self._port, self._port_config) if self._port is not None else GAME_INPUT_SWITCH

    def _refresh_dump_input(self) -> None:
        """Match the dump row to the console the port's game comes from."""
        layout = FOLDER_LAYOUTS.get(self._game_input())
        self._dump_edit.setPlaceholderText(
            f"Decrypted {layout.label} game folder ({layout.example})..." if layout else SWITCH_DUMP_PLACEHOLDER
        )
        self._dump_nup_btn.setVisible(layout is None)

    def _browse_dump_dir(self) -> None:
        self.popup_opened.emit()
        layout = FOLDER_LAYOUTS.get(self._game_input())
        chosen = QFileDialog.getExistingDirectory(
            self,
            f"Select Decrypted {layout.label} Game Folder ({layout.example})"
            if layout
            else "Select Decrypted Game Dump Folder (exefs/ + romfs/)",
            self._dump_edit.text() or str(Path.home()),
        )
        if chosen:
            self._dump_edit.setText(chosen)
            self._out_edit.setText(self._default_out_for_dump(chosen))

    def _browse_nup_file(self) -> None:
        self.popup_opened.emit()
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Select Decrypted .nup / .nx Archive",
            self._dump_edit.text() or str(Path.home()),
            "Decrypted .nup / .nx Archives (*.nup *.nx);;All Files (*)",
        )
        if chosen:
            self._dump_edit.setText(chosen)
            self._out_edit.setText(self._default_out_for_dump(chosen))

    def _browse_out_dir(self) -> None:
        self.popup_opened.emit()
        start_dir = self._out_edit.text().strip()
        if not start_dir or is_ephemeral_mount_path(start_dir):
            start_dir = str(default_output_root())
        chosen = QFileDialog.getExistingDirectory(self, "Select Output Folder", start_dir)
        if chosen:
            self._out_edit.setText(chosen)

    def _toggle_build_log(self, checked: bool) -> None:
        self._build_log.setVisible(checked)
        self._log_toggle_btn.setText("Hide Build Log" if checked else "Show Build Log")

    def _resolved_out_root(self) -> Path:
        raw = self._out_edit.text().strip()
        if raw and is_ephemeral_mount_path(raw):
            raw = ""
        if raw:
            base = Path(raw)
            try:
                if self._port is not None and base.resolve() == default_output_root().resolve():
                    return base / self._port.id
            except OSError:
                pass
            return base
        base = default_output_root()
        if self._port is not None:
            return base / self._port.id
        return base

    def _resolved_title_dir(self) -> Path:
        assert self._port is not None
        out_root = self._resolved_out_root()
        candidates = [
            out_root / f"{self._port.title_id}-vulkan",
            out_root / self._port.title_id,
            # Legacy fallback when output was nested under <out>/<port_id>/
            out_root / self._port.id / f"{self._port.title_id}-vulkan",
            out_root / self._port.id / self._port.title_id,
        ]
        for c in candidates:
            if c.is_dir():
                return c
        return candidates[0]

    def _resolved_ffpkg_path(self) -> Path:
        assert self._port is not None
        out_root = self._resolved_out_root()
        for cand in (
            out_root / f"{self._port.title_id}.ffpkg",
            out_root / self._port.id / f"{self._port.title_id}.ffpkg",
        ):
            if cand.is_file():
                return cand
        return out_root / f"{self._port.title_id}.ffpkg"

    def _has_built_eboot(self) -> bool:
        if self._port is None:
            return False
        return (self._resolved_title_dir() / "eboot.bin").is_file()

    def _has_built_output(self) -> bool:
        """Poka-yoke check: True only when a built eboot.bin or .ffpkg exists in Output Folder."""
        if self._port is None:
            return False
        if self._resolved_ffpkg_path().is_file():
            return True
        return self._has_built_eboot()

    def _has_dump_selected(self) -> bool:
        raw = self._dump_edit.text().strip()
        return bool(raw) and Path(raw).exists()

    def _refresh_deploy_buttons_state(self) -> None:
        busy = self.is_write_busy()
        has_build = self._has_built_output()
        has_eboot = self._has_built_eboot()
        has_dump = self._has_dump_selected()

        self._deploy_btn.setEnabled(has_build and not busy)
        self._fast_update_btn.setEnabled((has_eboot or has_dump) and not busy and self._ps5_install_mode != "ffpkg")

        if not has_build:
            self._deploy_btn.setToolTip("Run Build PS5 first — no built output found in Output Folder yet.")
        else:
            self._deploy_btn.setToolTip(
                "Upload the built game to your PS5 over FTP (automatically sends .ffpkg when Pack .ffpkg is enabled)."
            )

        if self._ps5_install_mode == "ffpkg":
            self._fast_update_btn.setToolTip(
                "Installed on PS5 as .ffpkg — Fast eboot.bin updates require Loose Files "
                "(run Build PS5 to rebuild or switch to Loose Files)."
            )
        elif has_eboot:
            self._fast_update_btn.setToolTip(
                "Fast Update: upload only the new eboot.bin + .ini + sce_sys to an already-installed loose game on PS5."
            )
        elif has_dump:
            self._fast_update_btn.setToolTip(
                "Fast Update: build ONLY eboot.bin (skipping RomFS/shaders) and upload it directly to your PS5."
            )
        else:
            self._fast_update_btn.setToolTip("Select your Decrypted Dump or run Build PS5 first.")
        self._refresh_cta_highlight()

    def _recommended_cta_target(self) -> str | None:
        """Return 'fast_update', 'build', or None depending on update type, PS5 install state, and local readiness."""
        if self._port is None or self.is_write_busy():
            return None
        info = self._port_update_info or {}
        if info.get("is_newer") != "1":
            return None
        mode = str(info.get("mode", "unknown") or "unknown").lower()
        ps5_installed = bool(self._ps5_installed_version)
        ffpkg_mode = bool(self._ps5_install_mode == "ffpkg")
        has_ready_for_fast = self._has_built_eboot() or self._has_dump_selected()

        if mode == "fast" and ps5_installed and not ffpkg_mode:
            return "fast_update" if has_ready_for_fast else None
        if mode == "full" or not ps5_installed or ffpkg_mode:
            return "build"
        return None

    def _apply_normal_cta_styles(self) -> None:
        if self._port is not None:
            a = _qcolor(self._port.accent)
            a2 = _qcolor(self._port.accent2, "#f5c542")
            self._build_btn.setStyleSheet(
                f"QPushButton {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {a.name()}, stop:1 {a2.name()});"
                "  color: #080d18; border: 1px solid rgba(255,255,255,80); border-radius: 10px; padding: 7px 16px; font-weight: 800; }"
                "QPushButton:hover { border-color: #ffffff; }"
            )
        self._fast_update_btn.setStyleSheet("")
        self._fast_update_btn.setText(i18n_t("fast_update_btn"))
        self._build_btn.setText(i18n_t("build_ps5"))
        self._cta_last_css = ""

    def _refresh_cta_highlight(self) -> None:
        if not hasattr(self, "_cta_pulse_timer") or not hasattr(self, "_fast_update_btn"):
            return
        target = self._recommended_cta_target()
        self._cta_pulse_target = target
        if target is None or not self.isVisible():
            if self._cta_pulse_timer.isActive():
                self._cta_pulse_timer.stop()
            self._apply_normal_cta_styles()
            return
        if target == "fast_update":
            self._fast_update_btn.setText(f"⚡ {i18n_t('fast_update_btn')}")
            self._build_btn.setText(i18n_t("build_ps5"))
            # Soften Build PS5 while Fast Update is the recommended action so users notice the right button
            self._build_btn.setStyleSheet(
                "QPushButton { background: rgba(20, 30, 50, 225); color: #cbd5e1;"
                "  border: 1px solid rgba(255, 255, 255, 38); border-radius: 10px; padding: 7px 16px; font-weight: 700; }"
                "QPushButton:hover { background: rgba(34, 48, 78, 240); border-color: rgba(245, 197, 66, 155); color: #ffffff; }"
            )
        else:
            self._fast_update_btn.setStyleSheet("")
            self._fast_update_btn.setText(i18n_t("fast_update_btn"))
            self._build_btn.setText(f"▲ {i18n_t('build_ps5')}")
        self._apply_cta_pulse_frame()
        if not self._cta_pulse_timer.isActive():
            self._cta_pulse_timer.start()

    def _apply_cta_pulse_frame(self) -> None:
        if self._cta_pulse_target is None or self._port is None:
            return
        wave = 0.5 + 0.5 * math.sin(self._cta_pulse_phase)
        if self._cta_pulse_target == "fast_update":
            border_a = int(135 + 120 * wave)
            glow_top = f"rgba(245, 158, 11, {int(205 + 50 * wave)})"
            glow_bot = f"rgba(251, 191, 36, {int(215 + 40 * wave)})"
            css = (
                f"QPushButton {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {glow_top}, stop:1 {glow_bot});"
                f"  color: #1c1000; border: 2px solid rgba(254, 249, 195, {border_a});"
                "  border-radius: 10px; padding: 6px 15px; font-weight: 900; }"
                "QPushButton:hover { background: #fde68a; border-color: #ffffff; color: #0f0900; }"
            )
            if css != self._cta_last_css:
                self._cta_last_css = css
                self._fast_update_btn.setStyleSheet(css)
        elif self._cta_pulse_target == "build":
            a = _qcolor(self._port.accent)
            a2 = _qcolor(self._port.accent2, "#f5c542")
            border_a = int(110 + 145 * wave)
            css = (
                f"QPushButton {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {a.name()}, stop:1 {a2.name()});"
                f"  color: #080d18; border: 2px solid rgba(255, 255, 255, {border_a});"
                "  border-radius: 10px; padding: 6px 15px; font-weight: 900; }"
                "QPushButton:hover { border-color: #ffffff; }"
            )
            if css != self._cta_last_css:
                self._cta_last_css = css
                self._build_btn.setStyleSheet(css)

    def _on_cta_pulse_tick(self) -> None:
        if not self.isVisible() or self._cta_pulse_target is None or self.is_write_busy():
            self._cta_pulse_timer.stop()
            return
        self._cta_pulse_phase = (self._cta_pulse_phase + 0.62) % (2.0 * math.pi)
        self._apply_cta_pulse_frame()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        self._refresh_cta_highlight()

    def hideEvent(self, event: Any) -> None:
        if hasattr(self, "_cta_pulse_timer") and self._cta_pulse_timer.isActive():
            self._cta_pulse_timer.stop()
        super().hideEvent(event)

    def set_ps5_connected(self, connected: bool) -> None:
        self._ps5_connected = bool(connected)
        if self._ps5_connected and self._ps5_cfg.host and hasattr(self, "_auto_deploy_check"):
            self._auto_deploy_check.setChecked(True)

    def _check_ps5_reachable_quick(self) -> bool:
        if not self._ps5_cfg.host.strip():
            return False
        import socket as _socket

        try:
            with _socket.create_connection((self._ps5_cfg.host.strip(), int(self._ps5_cfg.port)), timeout=1.5):
                return True
        except Exception:
            return False

    def _start_build(
        self,
        action: str = "build",
        *,
        eboot_only: bool = False,
        fast_update_deploy: bool = False,
    ) -> None:
        if self._port is None:
            return
        if self.is_write_busy():
            self.show_busy_notice(
                f"Operation in progress ({self.active_write_summary()}) — please wait or click Cancel."
            )
            return
        dump_raw = self._dump_edit.text().strip()
        game_input = self._game_input()
        if (
            game_input in FOLDER_LAYOUTS
            and action in ("build", "ffpkg")
            and not self._offline_preview
            and (dump_raw or not eboot_only)
            and (not dump_raw or find_game_root(Path(dump_raw), game_input) is None)
        ):
            QMessageBox.warning(self, "Decrypted Dump Required", game_input_problem(Path(dump_raw), game_input))
            return
        if (
            action in ("build", "ffpkg")
            and not eboot_only
            and not self._offline_preview
            and not os.environ.get("PYTEST_CURRENT_TEST")
            and (not dump_raw or not Path(dump_raw).exists())
        ):
            QMessageBox.warning(
                self,
                "Decrypted Dump Required",
                "Please select your Decrypted Game Dump folder (exefs/ + romfs/) or .nup file before starting Build PS5.",
            )
            return
        if dump_raw and Path(dump_raw).suffix.lower() in (".nsp", ".xci", ".nsz", ".xcz"):
            QMessageBox.warning(
                self,
                "Decrypted Dump Required",
                "Encrypted package files (.nsp / .xci / .nsz / .xcz) are not supported.\n"
                "Select your already-decrypted game dump folder (exefs/ + romfs/).",
            )
            return
        out_root = self._resolved_out_root()
        if action == "ffpkg":
            action = "build"
        pack_ffpkg = False
        auto_deploy_wanted = True if fast_update_deploy else self._auto_deploy_check.isChecked()
        if (
            auto_deploy_wanted
            and not fast_update_deploy
            and not self._offline_preview
            and not os.environ.get("PYTEST_CURRENT_TEST")
        ):
            if not self._ps5_cfg.host.strip() or not self._check_ps5_reachable_quick():
                target_txt = (
                    f"{self._ps5_cfg.host}:{self._ps5_cfg.port}"
                    if self._ps5_cfg.host.strip()
                    else "not configured"
                )
                ans = QMessageBox.question(
                    self,
                    "PS5 Not Connected",
                    f"Could not reach your PS5 ({target_txt}).\n\n"
                    "Do you want to continue with an offline local build?\n"
                    "(Auto-Deploy to PS5 will be unchecked.)",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return
                self._auto_deploy_check.setChecked(False)
                self._ps5_connected = False
        disk_note = ""
        if action in ("build", "ffpkg") and not eboot_only and dump_raw and Path(dump_raw).exists():
            est = estimate_build_disk_space(Path(dump_raw), out_root, pack_ffpkg=pack_ffpkg)
            gib = 1024**3
            mode_lbl = "Single-file .ffpkg" if pack_ffpkg else "Loose files"
            if not est.enough:
                ffpkg_hint = ""
                if pack_ffpkg and est.available_bytes >= est.loose_required_bytes:
                    ffpkg_hint = (
                        f"\n\nTip: Unchecking 'Pack .ffpkg' only needs ~{est.loose_required_bytes / gib:.1f} GiB "
                        "and fits on this drive."
                    )
                QMessageBox.warning(
                    self,
                    "Not Enough Disk Space",
                    f"There is not enough free space on {est.target_path} to run this build:\n\n"
                    f"• Decrypted dump size: {est.dump_bytes / gib:.2f} GiB\n"
                    f"• Build mode: {mode_lbl}\n"
                    f"• Estimated space required: {est.required_bytes / gib:.1f} GiB\n"
                    f"• Available free space: {est.available_bytes / gib:.1f} GiB"
                    f"{ffpkg_hint}\n\n"
                    "Free up disk space or choose another Output Folder before building.",
                )
                return
            disk_note = (
                f"[disk] Dump: {est.dump_bytes / gib:.2f} GiB · Mode: {mode_lbl} · "
                f"Est. required: {est.required_bytes / gib:.1f} GiB · "
                f"Available: {est.available_bytes / gib:.1f} GiB"
            )
        def_res = resolve_default_resolution(self._port, self._port_config)
        def_hz = resolve_default_fps_cap(self._port, self._port_config)
        def_fg = resolve_default_framegen(self._port, self._port_config)
        def_hud = resolve_default_fps_hud(self._port, self._port_config)
        def_hud_pos = resolve_default_hud_pos(self._port, self._port_config)
        req = BuildRequest(
            port=self._port,
            action=action,
            game_path=Path(dump_raw) if dump_raw else None,
            out_root=out_root,
            res=def_res,
            hz=def_hz,
            frame_gen=def_fg,
            fps_hud=def_hud,
            fps_hud_pos=def_hud_pos,
            include_prompts=self._prompts_check.isChecked(),
            include_shaders=not eboot_only,
            storage_root=normalize_ps5_storage(self._ps5_cfg.storage_root),
            pack_ffpkg=pack_ffpkg,
            eboot_only=eboot_only,
            fast_update=fast_update_deploy,
            use_contract_defaults=True,
            auto_deploy=True if fast_update_deploy else self._auto_deploy_check.isChecked(),
            ps5_config=self._ps5_cfg,
        )
        # Save previous build log into persistent history before clearing for the new run.
        prev_log = self._build_log.toPlainText().strip()
        saved_log_note = ""
        if prev_log and self._port is not None:
            saved_path = save_build_log_history(self._port.id, prev_log)
            if saved_path is not None:
                saved_log_note = f"[history] Previous log saved to {saved_path.name}"
        self._build_log.clear()
        self._report_fail_btn.setVisible(False)
        if saved_log_note:
            self._build_log.appendPlainText(saved_log_note)
        if disk_note:
            self._build_log.appendPlainText(disk_note)
        tot_ram, avail_ram = _probe_memory_gib()
        workers = suggest_build_workers(avail_ram or tot_ram)
        if avail_ram is not None or tot_ram is not None:
            ram_val = f"{avail_ram:.1f}" if avail_ram is not None else f"{tot_ram:.1f}"
            self._build_log.appendPlainText(
                f"[preflight] RAM available: {ram_val} GiB · suggested workers: {workers}"
            )
        self._progress_bar.set_stage(0, f"Starting {self._port.name} build...", active=True)
        self.operation_started.emit()
        self._build_eta = EtaTracker(total=100.0)
        worker = EngineBuildWorker(req, self)
        self._build_worker = worker
        self._track_worker(worker, label=f"Build PS5 ({self._port.name})")
        worker.stage_changed.connect(lambda idx, name: self._progress_bar.set_stage(idx, name, active=True))
        worker.progress.connect(self._on_build_progress)
        worker.log_line.connect(self._on_build_log_line)
        worker.finished_ok.connect(self._on_build_ok)
        worker.failed.connect(self._on_build_failed)
        worker.cancelled.connect(self._on_build_cancelled)
        worker.start()

    def _apply_disk_bar(
        self,
        bar: QProgressBar,
        lbl: QLabel,
        name: str,
        free_b: int,
        total_b: int,
        *,
        required_b: int = 0,
        extra: str = "",
    ) -> None:
        gib = float(1024**3)
        free_gib = free_b / gib
        req_gib = max(0.0, required_b / gib)
        suffix = f" · {extra}" if extra else ""
        if total_b > 0:
            proj_free = max(0, free_b - max(0, required_b))
            proj_free_pct = max(0.0, min(100.0, (proj_free / float(total_b)) * 100.0))
            if required_b > free_b:
                proj_free_pct = 0.0
            used_pct = int(round(100.0 - proj_free_pct))
            col = storage_bar_color(proj_free_pct)
            bar.setValue(used_pct)
            if req_gib > 0.05:
                lbl.setText(
                    f"{name}: {free_gib:.0f} − {req_gib:.1f} → {proj_free / gib:.0f} GiB free ({proj_free_pct:.0f}%){suffix}"
                )
            else:
                lbl.setText(f"{name}: {free_gib:.0f} GiB free ({proj_free_pct:.0f}%){suffix}")
        else:
            col = "#38bdf8"
            bar.setValue(0)
            lbl.setText(f"{name}: {free_gib:.0f} GiB free{suffix}")
        bar.setStyleSheet(
            "QProgressBar { background: rgba(255,255,255,0.12); border-radius: 4px; border: none; }"
            f"QProgressBar::chunk {{ background: {col}; border-radius: 4px; }}"
        )

    def _refresh_preflight_estimate(self) -> None:
        """Always show projected Output + Engine color disk bars without blocking the UI thread."""
        if not hasattr(self, "_preflight_wrap") or not hasattr(self, "_build_btn"):
            return
        if getattr(self, "_loading_port", False):
            return
        try:
            dump_raw = self._dump_edit.text().strip()
            has_dump = bool(dump_raw and Path(dump_raw).exists())
            if not has_dump:
                self._render_preflight_with_dump_bytes(None)
                return
            p = Path(dump_raw)
            try:
                mtime_ns = p.stat().st_mtime_ns
            except OSError:
                mtime_ns = 0
            cache_key = (str(p), mtime_ns)
            if p.is_file():
                try:
                    size_b = int(p.stat().st_size)
                except OSError:
                    size_b = 0
                self._dump_size_cache[cache_key] = size_b
                self._render_preflight_with_dump_bytes(size_b)
                return
            if cache_key in self._dump_size_cache:
                self._render_preflight_with_dump_bytes(self._dump_size_cache[cache_key])
                return

            # Unpacked folder: compute total size in background so huge dumps never freeze Qt!
            self._render_preflight_with_dump_bytes(None, scanning=True)
            self._preflight_seq += 1
            seq = self._preflight_seq

            if self._preflight_worker is not None and self._preflight_worker.isRunning():
                self._preflight_worker.requestInterruption()
            thr = _DumpSizeThread(p, seq, cache_key, self)
            self._preflight_worker = thr
            self._track_worker(thr, write=False)

            def _on_sized(done_seq: int, key: object, total_b: int) -> None:
                if isinstance(key, tuple) and int(total_b) > 0:
                    self._dump_size_cache[key] = int(total_b)
                if done_seq == self._preflight_seq:
                    self._render_preflight_with_dump_bytes(int(total_b) if int(total_b) > 0 else None)

            thr.sized.connect(_on_sized)
            thr.start()
        except Exception:
            self._preflight_wrap.setVisible(False)
            self._build_btn.setEnabled(True)

    def _render_preflight_with_dump_bytes(self, dump_bytes: int | None, *, scanning: bool = False) -> None:
        """Render Output + Engine projected disk bars from an already-known *dump_bytes* (instant)."""
        try:
            import shutil as _shutil
            from hub import data_home

            gib = float(1024**3)
            out_root = self._resolved_out_root()
            out_probe = out_root
            while not out_probe.exists() and out_probe.parent != out_probe:
                out_probe = out_probe.parent
            out_usage = _shutil.disk_usage(out_probe)
            out_label = out_probe.drive or out_probe.anchor or "Output"

            tot_ram, avail_ram = _probe_memory_gib()
            workers = suggest_build_workers(avail_ram or tot_ram)

            pack_ffpkg = False
            if dump_bytes is not None and dump_bytes >= 0:
                loose_req = int(dump_bytes * 1.15 + 2.0 * gib)
                ffpkg_req = int(dump_bytes * 2.25 + 3.0 * gib)
                out_req_b = ffpkg_req if pack_ffpkg else loose_req
                eng_req_b = int(dump_bytes * 1.15 + 4.0 * gib)
            else:
                out_req_b = 0
                eng_req_b = 0

            self._apply_disk_bar(
                self._out_disk_bar,
                self._out_disk_bar_lbl,
                f"Out ({out_label})",
                out_usage.free,
                out_usage.total,
                required_b=out_req_b,
            )

            # Engine disk bar: Windows shows WSL2 ext4.vhdx size + drive; Linux shows cache/data drive.
            eng_shown = False
            eng_enough = True
            try:
                from hub.wsl_runtime import wsl_disk_usage, wsl_distro_location

                eng_path = wsl_distro_location()
                if eng_path is not None and eng_path.exists():
                    eng_usage = _shutil.disk_usage(eng_path)
                    vhdx_b = wsl_disk_usage()
                    extra = f"VHDX {vhdx_b / gib:.1f} GiB" if vhdx_b else ""
                    eng_drive = eng_path.drive or "Engine"
                    eng_enough = eng_usage.free >= eng_req_b
                    self._apply_disk_bar(
                        self._eng_disk_bar,
                        self._eng_disk_bar_lbl,
                        f"Engine ({eng_drive})",
                        eng_usage.free,
                        eng_usage.total,
                        required_b=eng_req_b,
                        extra=extra,
                    )
                    eng_shown = True
            except Exception:
                eng_shown = False

            if not eng_shown:
                cache_probe = data_home()
                while not cache_probe.exists() and cache_probe.parent != cache_probe:
                    cache_probe = cache_probe.parent
                c_usage = _shutil.disk_usage(cache_probe)
                c_label = cache_probe.drive or cache_probe.anchor or "Engine"
                eng_enough = c_usage.free >= eng_req_b
                self._apply_disk_bar(
                    self._eng_disk_bar,
                    self._eng_disk_bar_lbl,
                    f"Engine ({c_label})",
                    c_usage.free,
                    c_usage.total,
                    required_b=eng_req_b,
                )
                eng_shown = True
            self._eng_disk_bar.setVisible(eng_shown)
            self._eng_disk_bar_lbl.setVisible(eng_shown)

            if dump_bytes is None:
                self._preflight_wrap.setStyleSheet(
                    "QFrame { background: rgba(15, 23, 42, 220); border: 1px solid rgba(56, 189, 248, 95); border-radius: 8px; }"
                    "QLabel { border: none; background: transparent; color: #bae6fd; font-size: 11.5px; font-weight: 600; }"
                )
                msg = (
                    f"Calculating dump size... · {workers} workers (RAM)"
                    if scanning
                    else f"Select a Decrypted Dump to estimate required space & time · {workers} workers (RAM)"
                )
                self._preflight_lbl.setText(msg)
                self._build_btn.setEnabled(True)
                self._preflight_wrap.setVisible(True)
                return

            dump_gib = dump_bytes / gib
            req_gib = out_req_b / gib
            avail_gib = out_usage.free / gib
            lo_m, hi_m = estimate_build_minutes(dump_gib, workers, pack_ffpkg=pack_ffpkg)
            mode_lbl = "FFPKG" if pack_ffpkg else "Loose Files"
            out_enough = out_usage.free >= out_req_b

            if out_enough and eng_enough:
                self._preflight_wrap.setStyleSheet(
                    "QFrame { background: rgba(15, 23, 42, 220); border: 1px solid rgba(56, 189, 248, 110); border-radius: 8px; }"
                    "QLabel { border: none; background: transparent; color: #bae6fd; font-size: 11.5px; font-weight: 600; }"
                )
                self._preflight_lbl.setText(
                    f"Mode: {mode_lbl} · Need ~{req_gib:.1f} GiB / {avail_gib:.1f} GiB free · "
                    f"{workers} workers (RAM) · Est. ~{lo_m}–{hi_m} min"
                )
                self._build_btn.setEnabled(True)
            else:
                self._preflight_wrap.setStyleSheet(
                    "QFrame { background: rgba(127, 29, 29, 210); border: 1px solid rgba(248, 113, 113, 210); border-radius: 8px; }"
                    "QLabel { border: none; background: transparent; color: #fecaca; font-size: 11.5px; font-weight: 700; }"
                )
                self._preflight_lbl.setText(
                    f"Insufficient disk space ({mode_lbl}): need ~{req_gib:.1f} GiB on Output / ~{eng_req_b / gib:.1f} GiB on Engine. "
                    "Free up space, change Output Folder, or uncheck Pack .ffpkg."
                )
                self._build_btn.setEnabled(False)
            self._preflight_wrap.setVisible(True)
        except Exception:
            self._preflight_wrap.setVisible(False)
            self._build_btn.setEnabled(True)

    def set_ps5_installed_version(self, ver: str | None, *, install_mode: str | None = None) -> None:
        self._ps5_installed_version = ver
        self._ps5_install_mode = (install_mode or None) if ver else None
        self._refresh_version_chip()
        self._refresh_update_banner()
        self._refresh_deploy_buttons_state()
        self._refresh_cta_highlight()

    @staticmethod
    def _format_install_mode_label(mode: str | None) -> str:
        m = (mode or "").strip().lower()
        if m == "loose":
            return "Loose Files"
        if m == "ffpkg":
            return ".ffpkg"
        if m == "both":
            return "Loose + .ffpkg"
        return ""

    def _refresh_version_chip(self) -> None:
        if not hasattr(self, "_version_chip_lbl") or self._port is None:
            return
        from hub.catalog import cached_appimage_for
        from hub.updater import is_newer_version

        cached = cached_appimage_for(self._port.id)
        local_ver = (
            (extract_tag_from_appimage_name(cached[0]) if cached else None)
            or (cached[0] if cached else None)
        )
        latest_ver = (self._port_update_info or {}).get("tag") or ""
        target_ver = latest_ver or local_ver or ""
        ps5_ver = self._ps5_installed_version
        mode_lbl = self._format_install_mode_label(self._ps5_install_mode)
        mode_suffix = f" · {mode_lbl}" if mode_lbl else ""
        mode_paren = f" ({mode_lbl})" if mode_lbl else ""

        if ps5_ver and ps5_ver != "installed" and target_ver and not is_newer_version(target_ver, ps5_ver):
            txt = f"✓ PS5 {ps5_ver} · Up to date{mode_suffix}"
            css = (
                "background: rgba(20, 83, 45, 220); color: #bbf7d0; "
                "border: 1px solid rgba(74, 222, 128, 160); border-radius: 8px; "
                "padding: 3px 9px; font-size: 11px; font-weight: 700;"
            )
        elif ps5_ver and target_ver:
            cur_lbl = ps5_ver if ps5_ver != "installed" else (local_ver or "Installed")
            txt = f"PS5: {cur_lbl}{mode_paren}  →  Build: {target_ver}"
            css = (
                "background: rgba(120, 53, 15, 220); color: #fde68a; "
                "border: 1px solid rgba(251, 191, 36, 175); border-radius: 8px; "
                "padding: 3px 9px; font-size: 11px; font-weight: 700;"
            )
        elif ps5_ver:
            cur_lbl = ps5_ver if ps5_ver != "installed" else "Installed"
            txt = f"PS5: {cur_lbl}{mode_suffix}"
            css = (
                "background: rgba(30, 41, 59, 220); color: #e2e8f0; "
                "border: 1px solid rgba(148, 163, 184, 150); border-radius: 8px; "
                "padding: 3px 9px; font-size: 11px; font-weight: 700;"
            )
        elif target_ver:
            txt = f"Build: {target_ver}"
            css = (
                "background: rgba(15, 23, 42, 220); color: #93c5fd; "
                "border: 1px solid rgba(56, 189, 248, 120); border-radius: 8px; "
                "padding: 3px 9px; font-size: 11px; font-weight: 700;"
            )
        else:
            self._version_chip_lbl.setVisible(False)
            return

        self._version_chip_lbl.setText(txt)
        self._version_chip_lbl.setStyleSheet(css)
        self._version_chip_lbl.setVisible(True)

    def _refresh_update_banner(self) -> None:
        if not hasattr(self, "_update_banner"):
            return
        info = self._port_update_info
        if not info or info.get("is_newer") != "1":
            self._update_banner.setVisible(False)
            return
        tag = info.get("tag", "")
        mode = info.get("mode", "unknown")
        if mode == "fast" and self._ps5_install_mode == "ffpkg":
            mode_txt = "Installed as .ffpkg — Fast Update does not apply · Full Rebuild Required"
        elif mode == "fast":
            mode_txt = "Fast Update (Send eboot.bin)"
        elif mode == "full":
            mode_txt = "Full Rebuild Required"
        else:
            mode_txt = "New Release Available"
        self._update_banner_lbl.setText(f"▲ Update available: {tag}  ·  {mode_txt}")
        self._update_banner.setVisible(True)

    def set_port_update_info(self, info: dict[str, str] | None) -> None:
        """Show or hide the in-workspace update banner with Fast Update / Full Rebuild type."""
        self._port_update_info = info
        self._refresh_version_chip()
        self._refresh_update_banner()
        self._refresh_cta_highlight()

    def _show_whats_new_dialog(self) -> None:
        from PyQt6.QtWidgets import QDialog, QTextBrowser

        info = self._port_update_info or {}
        tag = info.get("tag", "Update")
        name = self._port.name if self._port is not None else "Port"
        mode = info.get("mode", "unknown")
        mode_lbl = (
            "Installed as .ffpkg — Full Rebuild Required"
            if (mode == "fast" and self._ps5_install_mode == "ffpkg")
            else (
                "Fast Update (use Send eboot.bin)"
                if mode == "fast"
                else ("Full Rebuild Required" if mode == "full" else "Update")
            )
        )
        notes = (info.get("notes") or "No release notes available.").strip()
        self.popup_opened.emit()

        dlg = QDialog(self)
        dlg.setWindowTitle(f"What's New — {name} {tag}")
        dlg.resize(600, 440)
        dlg.setStyleSheet(
            "QDialog { background: #0b101b; color: #e2e8f0; }"
            "QLabel { color: #fde68a; font-size: 13px; font-weight: 700; }"
            "QTextBrowser { background: #101827; color: #e2e8f0; border: 1px solid rgba(255,255,255,0.12); border-radius: 10px; padding: 12px; font-size: 12.5px; }"
            "QPushButton { background: #1e293b; color: #f8fafc; border: 1px solid rgba(255,255,255,0.18); border-radius: 8px; padding: 6px 14px; font-weight: 700; }"
            "QPushButton:hover { background: #334155; }"
        )
        lay = QVBoxLayout(dlg)
        hdr = QLabel(f"{name} {tag}  ·  {mode_lbl}")
        lay.addWidget(hdr)
        browser = QTextBrowser(dlg)
        browser.setMarkdown(notes)
        lay.addWidget(browser, 1)
        btns = QHBoxLayout()
        btns.addStretch(1)
        close_btn = QPushButton("Close", dlg)
        close_btn.clicked.connect(dlg.accept)
        btns.addWidget(close_btn)
        lay.addLayout(btns)
        dlg.exec()

    def _on_build_progress(self, pct: int, msg: str) -> None:
        # SixStageProgressBar already renders live Elapsed + Est. on the right pill;
        # avoid appending a second stale ETA to the left label.
        self._progress_bar.set_progress(pct, str(msg or ""))

    def _on_build_log_line(self, line: str) -> None:
        self._build_log.appendPlainText(line)
        import re as _re

        # Live chunk progress for "[cc] 161/1041 (...)" or "[161/1832] CC ..."
        m = _re.match(r"^\s*(?:\[cc\]\s+|\[)(\d+)/(\d+)(?:\]\s+CC|\s+\()", line)
        if m:
            done, total = int(m.group(1)), int(m.group(2))
            if total > 0 and 0 <= done <= total:
                # Map chunk compile smoothly across 34% -> 74% of overall build progress.
                pct = 34 + int(round((done / float(total)) * 40.0))
                self._progress_bar.set_progress(pct, f"Compiling C chunks ({done}/{total})...")

    def _refresh_contract_defaults_label(self) -> None:
        if not hasattr(self, "_contract_defaults_lbl") or self._port is None:
            return
        res = resolve_default_resolution(self._port, self._port_config)
        up = resolve_default_upscaler(self._port, self._port_config)
        rres = resolve_default_render_res(self._port, self._port_config)
        hz = resolve_default_fps_cap(self._port, self._port_config)
        fg = resolve_default_framegen(self._port, self._port_config)
        parts = [format_resolution_summary(res, up, rres), f"{hz} Hz"]
        if fg != "off":
            parts.append(f"FrameGen: {fg.upper()}")
        if resolve_default_fps_hud(self._port, self._port_config):
            pos_key = resolve_default_hud_pos(self._port, self._port_config)
            pos_lbl = dict(SUPPORTED_HUD_POSITIONS).get(pos_key, pos_key)
            parts.append(f"FPS HUD: {pos_lbl}")
        self._contract_defaults_lbl.setText(
            i18n_t("contract_defaults_note", summary=" · ".join(parts))
        )

    def _refresh_origin_chip(self) -> None:
        if not hasattr(self, "_origin_chip_lbl"):
            return
        port = self._port
        if port is None:
            self._origin_chip_lbl.setVisible(False)
            return
        if port.is_community:
            self._origin_chip_lbl.setText(f"◆ {i18n_t('origin_community', author=port.author)}")
            self._origin_chip_lbl.setStyleSheet(
                "background: rgba(20, 184, 166, 38); color: #5eead4; "
                "border: 1px solid rgba(45, 212, 191, 165); border-radius: 8px; "
                "padding: 3px 9px; font-size: 11px; font-weight: 700;"
            )
        else:
            self._origin_chip_lbl.setText(f"★ {i18n_t('origin_official')}")
            self._origin_chip_lbl.setStyleSheet(
                "background: rgba(245, 197, 66, 22); color: #fde68a; "
                "border: 1px solid rgba(245, 197, 66, 115); border-radius: 8px; "
                "padding: 3px 9px; font-size: 11px; font-weight: 700;"
            )
        self._origin_chip_lbl.setVisible(True)

    def refresh_mirror_badge(self) -> None:
        """Show or hide the workspace Codeberg fallback indicator and update profile link."""
        mirror = get_fallback_mirror()
        if hasattr(self, "_ws_mirror_btn"):
            if mirror:
                self._ws_mirror_btn.setText(i18n_t("fallback_mirror_badge", mirror=mirror))
                self._ws_mirror_btn.setToolTip(i18n_t("fallback_mirror_tip", mirror=mirror))
                self._ws_mirror_btn.setVisible(True)
            else:
                self._ws_mirror_btn.setVisible(False)
        if hasattr(self, "_ws_github_btn"):
            if mirror:
                self._ws_github_btn.setText(f"{mirror} ↗")
                self._ws_github_btn.setToolTip(CODEBERG_PROFILE_URL)
            else:
                self._ws_github_btn.setText("GitHub ↗")
                self._ws_github_btn.setToolTip(GITHUB_PROFILE_URL)

    def _refresh_issue_target_options(self) -> None:
        if not hasattr(self, "_issue_target_combo"):
            return
        cur_data = self._issue_target_combo.currentData()
        port_repo = (self._port.repo if self._port and self._port.repo else GITHUB_REPO)
        if hasattr(self, "_issue_target_lbl"):
            self._issue_target_lbl.setText(i18n_t("issue_target_label"))
        self._issue_target_combo.setItemText(0, i18n_t("issue_target_port", repo=port_repo))
        self._issue_target_combo.setItemText(1, i18n_t("issue_target_hub", repo=GITHUB_REPO))
        self._issue_target_combo.setCurrentIndex(1 if cur_data == "hub" else 0)

    def _selected_issue_target_repo(self) -> str | None:
        if hasattr(self, "_issue_target_combo") and self._issue_target_combo.currentData() == "hub":
            return GITHUB_REPO
        return None

    def apply_language(self) -> None:
        """Apply active EN/ES language labels to primary workspace controls."""
        self._refresh_contract_defaults_label()
        self._refresh_origin_chip()
        self._refresh_issue_target_options()
        self.refresh_mirror_badge()
        if hasattr(self, "_build_btn"):
            self._build_btn.setText(i18n_t("build_ps5"))
        if hasattr(self, "_deploy_btn"):
            self._deploy_btn.setText(i18n_t("deploy_ps5"))
        if hasattr(self, "_fast_update_btn"):
            self._fast_update_btn.setText(i18n_t("fast_update_btn"))
        if hasattr(self, "_ps5_setup_btn"):
            self._ps5_setup_btn.setText(i18n_t("ps5_setup_btn"))
        if hasattr(self, "_uninstall_ps5_btn"):
            self._uninstall_ps5_btn.setText(i18n_t("uninstall_ps5_btn"))
        if hasattr(self, "_auto_deploy_check"):
            self._auto_deploy_check.setText(i18n_t("auto_deploy_chk"))
        if hasattr(self, "_auto_deploy_hint_lbl"):
            self._auto_deploy_hint_lbl.setText(i18n_t("auto_deploy_hint"))
        if hasattr(self, "_ffpkg_check"):
            self._ffpkg_check.setText(i18n_t("ffpkg_chk"))
        if hasattr(self, "_ffpkg_hint_lbl"):
            self._ffpkg_hint_lbl.setText(i18n_t("ffpkg_hint"))
        if hasattr(self, "_prompts_check"):
            self._prompts_check.setText(i18n_t("prompts_chk"))
        if hasattr(self, "_whats_new_btn"):
            self._whats_new_btn.setText(i18n_t("whats_new_btn"))
        if hasattr(self, "_open_backups_dir_btn"):
            self._open_backups_dir_btn.setText(i18n_t("backup_open_btn"))
        if hasattr(self, "_change_engine_drive_btn"):
            self._change_engine_drive_btn.setText(i18n_t("change_engine_drive_btn"))
            self._change_engine_drive_btn.setToolTip(i18n_t("change_engine_drive_tip"))
        if hasattr(self, "_hw_workers_note_lbl"):
            self._hw_workers_note_lbl.setText(i18n_t("hw_workers_note"))
        if hasattr(self, "_emu_detect_lbl"):
            self._emu_detect_lbl.setText(i18n_t("emu_detect_label"))
            self._emu_rescan_btn.setText(i18n_t("emu_rescan_btn"))
            self._emu_send_btn.setText(i18n_t("emu_send_btn"))
        if hasattr(self, "_import_emu_folder_btn"):
            self._import_emu_folder_btn.setText(i18n_t("import_emu_folder_btn"))
        if hasattr(self, "_import_save_btn"):
            self._import_save_btn.setText(i18n_t("import_save_zip_btn"))
        if hasattr(self, "_import_emu_hint_lbl"):
            self._import_emu_hint_lbl.setText(i18n_t("import_emu_hint"))
        if hasattr(self, "_minimize_btn"):
            self._minimize_btn.setToolTip(i18n_t("minimize_tip"))
        self._refresh_cta_highlight()

    def _refresh_local_backups_list(self) -> None:
        self._refresh_detected_emulator_saves()

    def _refresh_detected_emulator_saves(self) -> None:
        if not hasattr(self, "_emu_saves_combo") or self._port is None:
            return
        self._emu_saves_combo.clear()
        found = detect_local_emulator_saves(self._port.id)
        if not found:
            self._emu_saves_combo.addItem(i18n_t("emu_detect_none"), None)
            self._emu_send_btn.setEnabled(False)
            return
        for item in found:
            kb = max(1, item.total_bytes // 1024)
            ts_part = f" · {item.modified_utc}" if item.modified_utc else ""
            label = f"{item.emulator} — {item.file_count} files ({kb} KiB{ts_part})"
            self._emu_saves_combo.addItem(label, str(item.path))
        self._emu_send_btn.setEnabled(True)

    def _import_detected_emulator_save(self) -> None:
        if not hasattr(self, "_emu_saves_combo"):
            return
        raw_path = self._emu_saves_combo.currentData()
        if not raw_path:
            return
        self._start_save_import_from_path(Path(str(raw_path)))

    def _create_local_save_backup(self) -> None:
        if self._port is None:
            return
        self.popup_opened.emit()
        folder = QFileDialog.getExistingDirectory(
            self,
            f"Select Local Save Folder to Backup ({self._port.name})",
            str(data_home() / "saves"),
        )
        if not folder:
            return
        try:
            entry = create_save_backup(self._port.id, Path(folder), reason="manual")
            self._refresh_local_backups_list()
            QMessageBox.information(
                self,
                self._port.name,
                i18n_t("backup_saved", name=entry.zip_path.name),
            )
        except Exception as exc:
            QMessageBox.warning(self, "Backup Failed", str(exc))

    def _restore_selected_save_backup(self) -> None:
        if self._port is None or not hasattr(self, "_local_backups_list"):
            return
        cur = self._local_backups_list.currentItem()
        if cur is None:
            return
        zip_str = cur.data(Qt.ItemDataRole.UserRole)
        if not zip_str:
            return
        self.popup_opened.emit()
        dest = QFileDialog.getExistingDirectory(
            self,
            f"Choose Destination Folder to Restore Save Backup ({self._port.name})",
            str(data_home() / "saves"),
        )
        if not dest:
            return
        try:
            count = restore_save_backup(Path(zip_str), Path(dest))
            QMessageBox.information(
                self,
                "Save Backup Restored",
                f"Restored {count} file(s) safely to:\n{dest}",
            )
        except Exception as exc:
            QMessageBox.warning(self, "Restore Failed", str(exc))

    def _open_save_backups_folder(self) -> None:
        if self._port is None:
            return
        slug = resolve_data_slug(self._port, self._port_config)
        d = data_home() / "save_backups" / slug
        d.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def _on_build_ok(self, result: dict[str, Any]) -> None:
        self._report_fail_btn.setVisible(False)
        if result.get("deploy_summary"):
            self._progress_bar.set_complete("Build & Deploy complete")
            dep_ver = str(result.get("deployed_version") or "").strip()
            dep_mode = str(result.get("deployed_mode") or "").strip()
            if dep_ver and self._port is not None:
                self.ps5_version_deployed.emit(self._port.title_id, dep_ver, dep_mode)
        else:
            self._progress_bar.set_complete(
                "Build complete (local only) — click 'Deploy to PS5 (FTP)' to install on PS5.",
                through_stage=4,
            )
        self._build_log.appendPlainText(f"[OK] Title output: {result.get('title_dir', '')}")
        self._refresh_deploy_buttons_state()
        self.operation_completed.emit()

    def _on_build_failed(self, err: str) -> None:
        first_line = err.splitlines()[0] if err else "Build failed"
        self._progress_bar.set_failed(first_line)
        self._build_log.appendPlainText(f"[ERROR] {err}")
        self._report_fail_btn.setVisible(True)
        if self._port is not None and not self._issue_title_edit.text().strip():
            self._issue_title_edit.setText(f"[{self._port.title_id}] {first_line[:90]}")

    def _open_report_from_failure(self) -> None:
        self.set_current_tab("saves")
        self._issue_title_edit.setFocus()

    def _on_build_cancelled(self, msg: str) -> None:
        self._progress_bar.set_cancelled(msg)
        self._build_log.appendPlainText(f"[CANCELLED] {msg}")

    def _detect_ps5_title(self) -> None:
        if self._port is None or not self._ps5_cfg.host:
            self._ps5_status_badge.setText("PS5 Status: Configure PS5 IP via PS5 Setup... first.")
            return
        port = self._port
        slug = resolve_data_slug(port, self._port_config)
        self._ps5_status_badge.setText(f"PS5 Status: Checking {self._ps5_cfg.host}...")
        self._run_task(
            lambda _cb: detect_installed_title(
                self._ps5_cfg, port.title_id, slug, ftp_factory=self._ftp_factory
            ),
            on_ok=self._on_ps5_title_detected,
            on_err=lambda e: self._ps5_status_badge.setText(f"PS5 Status Error: {e}"),
        )

    def _confirm_disable_auto_deploy(self) -> bool:
        """Ask confirmation when a user unchecks Auto-Deploy, explaining the all-in-one flow.

        Returns True to keep Auto-Deploy disabled, False to re-enable it.
        """
        self.popup_opened.emit()
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("Disable Auto-Deploy to PS5?")
        box.setText("<b>PS5RecompHub is designed as an all-in-one experience</b>")
        box.setInformativeText(
            "With Auto-Deploy enabled, the Hub handles everything automatically — building, verifying, "
            "and installing straight onto your PS5 as soon as the build completes.\n\n"
            "If you uncheck this option, once the build finishes you will need to either:\n"
            "  • Click 'Deploy to PS5 (FTP)' at the bottom of this workspace, or\n"
            "  • Transfer the files manually with a third-party FTP tool (not recommended).\n\n"
            "Do you still want to disable Auto-Deploy?"
        )
        keep_btn = box.addButton("Keep Auto-Deploy Enabled", QMessageBox.ButtonRole.RejectRole)
        disable_btn = box.addButton("Disable Auto-Deploy", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(keep_btn)
        box.exec()
        return box.clickedButton() == disable_btn

    def _on_auto_deploy_clicked(self, checked: bool) -> None:
        if checked:
            return
        if not self._confirm_disable_auto_deploy():
            self._auto_deploy_check.blockSignals(True)
            self._auto_deploy_check.setChecked(True)
            self._auto_deploy_check.blockSignals(False)

    def _on_ffpkg_clicked(self, checked: bool) -> None:
        if not checked:
            self._refresh_preflight_estimate()
            return
        self.popup_opened.emit()
        port = self._port
        port_name = port.name if port is not None else "this port"
        ver = (
            str(self._port_config.get("version") or "").strip()
            or str(getattr(port, "version", "") or "").strip()
            or "0.x.x"
        )
        if not ver.lower().startswith("v"):
            ver = f"v{ver}"
        choice = QMessageBox.warning(
            self,
            "Single-File .ffpkg Warning",
            f"{port_name} is still in active development ({ver}) and may continue receiving "
            "fixes, performance improvements, and shader updates.\n\n"
            "Loose files (unchecked) are strongly recommended so you can send fast eboot.bin "
            "or shader updates in seconds without rebuilding or re-uploading the entire image.\n\n"
            "Do you still want to pack a single .ffpkg file?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if choice != QMessageBox.StandardButton.Yes:
            self._ffpkg_check.blockSignals(True)
            self._ffpkg_check.setChecked(False)
            self._ffpkg_check.blockSignals(False)
        self._refresh_preflight_estimate()

    def _on_ps5_title_detected(self, st: Any) -> None:
        if st is None:
            self._ps5_status_badge.setText("PS5 Status: Not installed yet")
            return
        if getattr(st, "mode", "none") == "none":
            saves_note = f" (existing saves found on {st.storage_root})" if st.has_saves else ""
            self._ps5_status_badge.setText(f"PS5 Status: Not installed yet{saves_note}")
            return
        self._ps5_status_badge.setText(
            f"PS5 Status: Installed ({st.mode}) on {st.storage_root} · saves={'yes' if st.has_saves else 'no'}"
        )

    def _confirm_and_uninstall_ps5_title(self) -> None:
        if self._port is None or self.is_write_busy():
            return
        if not self._ps5_cfg.host:
            self._ps5_status_badge.setText("PS5 Status: Configure PS5 IP via PS5 Setup... first.")
            return
        port = self._port
        slug = resolve_data_slug(port, self._port_config)
        storage = self._ps5_cfg.storage_root or DEFAULT_STORAGE_ROOT

        # Confirmation 1: explain exact scope + guarantee save safety
        first = QMessageBox.question(
            self,
            f"Uninstall {port.name} from PS5",
            f"This will remove {port.name} ({port.title_id}) from your PS5 ({self._ps5_cfg.host}) "
            f"on {storage}:\n\n"
            f"• {storage}/homebrew/{port.title_id}/ (loose files)\n"
            f"• {storage}/homebrew/{port.title_id}.ffpkg (if installed)\n"
            f"• Game data & caches inside {storage}/{slug}/\n\n"
            "Your save games (saves/ and PS5 profile savedata) will NOT be touched.\n\n"
            "Useful if you want to switch cleanly between .ffpkg and loose files.\n"
            "Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if first != QMessageBox.StandardButton.Yes:
            return

        # Auto-backup any locally cached saves before uninstalling from PS5.
        local_saves = data_home() / "saves" / port.id
        if local_saves.is_dir() and any(local_saves.rglob("*")):
            try:
                ent = create_save_backup(port.id, local_saves, reason="auto-pre-uninstall")
                self._build_log.appendPlainText(f"[backup] Auto-backed up local saves -> {ent.zip_path.name}")
                self._refresh_local_backups_list()
            except Exception:
                pass

        # Confirmation 2: explicit final warning with No as default
        second = QMessageBox.warning(
            self,
            "Confirm PS5 Uninstall",
            f"Final confirmation: permanently delete {port.name} ({port.title_id}) game files "
            f"from {storage} on {self._ps5_cfg.host}?\n\n"
            "Save games will remain untouched.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if second != QMessageBox.StandardButton.Yes:
            return

        self._ps5_status_badge.setText(f"PS5 Status: Uninstalling {port.title_id} from {storage}...")
        self._build_log.appendPlainText(f"[ps5] Uninstalling {port.title_id} ({slug}) from {storage} (save-safe)...")

        def _on_done(summary: UninstallSummary) -> None:
            saves_msg = " · saves preserved" if summary.preserved_paths else " · saves untouched"
            self._ps5_status_badge.setText(
                f"PS5 Status: Uninstalled {summary.title_id} ({summary.deleted_files} files removed{saves_msg})"
            )
            self._build_log.appendPlainText(
                f"[ps5] Uninstall complete: {summary.deleted_files} files, {summary.deleted_dirs} dirs removed"
                + (f"; preserved: {', '.join(summary.preserved_paths)}" if summary.preserved_paths else "")
            )

        self._run_task(
            lambda cb: uninstall_title(
                self._ps5_cfg,
                port.title_id,
                slug,
                progress_cb=cb,
                ftp_factory=self._ftp_factory,
            ),
            on_ok=_on_done,
            on_err=lambda e: self._ps5_status_badge.setText(f"PS5 Uninstall Error: {e}"),
        )

    def _start_smart_deploy(self) -> None:
        if self._port is None or self.is_write_busy():
            return
        if not self._has_built_output():
            QMessageBox.information(
                self,
                "Build Required First",
                f"No built PS5 output was found in:\n{self._resolved_out_root()}\n\n"
                "Please run 'Build PS5' first before deploying to your PS5.",
            )
            self._refresh_deploy_buttons_state()
            return
        self._start_deploy_title(fast_update=False)

    def _start_deploy_title(self, *, fast_update: bool) -> None:
        if self._port is None or self.is_write_busy():
            return
        if not self._ps5_cfg.host:
            self._ps5_status_badge.setText("PS5 Status: Configure PS5 IP via PS5 Setup... first.")
            return
        from hub.catalog import cached_appimage_for
        from hub.updater import is_newer_version

        cached_info = cached_appimage_for(self._port.id)
        local_tag = (
            (extract_tag_from_appimage_name(cached_info[0]) if cached_info else None)
            or (cached_info[0] if cached_info else None)
        )
        latest_tag = (self._port_update_info or {}).get("tag") or ""
        local_stale = bool(latest_tag and (not local_tag or is_newer_version(latest_tag, local_tag)))
        update_pending = bool(
            fast_update
            and ((self._port_update_info or {}).get("is_newer") == "1" or local_stale)
            and not self._offline_preview
            and not os.environ.get("PYTEST_CURRENT_TEST")
        )
        if fast_update and (update_pending or not self._has_built_eboot()):
            if self._has_dump_selected():
                self._build_log.appendPlainText(
                    f"[update] Rebuilding eboot.bin for {self._port.name} "
                    f"(local={local_tag or 'none'} -> target={latest_tag or 'latest'})..."
                )
                self._start_build("build", eboot_only=True, fast_update_deploy=True)
                return
            QMessageBox.information(
                self,
                "Decrypted Dump Required",
                "An update is available (or no local eboot.bin was found in Output Folder).\n\n"
                "Select your Decrypted Dump folder so the Hub can download the latest release, "
                "quickly rebuild eboot.bin only (without repacking RomFS or shaders), and send it to your PS5.",
            )
            self._refresh_deploy_buttons_state()
            return
        if not fast_update and not self._has_built_output():
            QMessageBox.information(
                self,
                "Build Required First",
                f"No built PS5 output was found in:\n{self._resolved_out_root()}\n\n"
                "Please run 'Build PS5' first before deploying to your PS5.",
            )
            self._refresh_deploy_buttons_state()
            return
        port = self._port
        title_dir = self._resolved_title_dir()
        slug = resolve_data_slug(port, self._port_config)
        self._progress_bar.set_stage(5, "Deploying to PS5 via FTP...", active=True)
        self._build_log.appendPlainText(
            f"[version] Sending {self._port.name} ({'Fast Update eboot.bin' if fast_update else 'Full Deploy'}) "
            f"· local engine={local_tag or 'unknown'} · latest={latest_tag or 'unknown'}"
        )
        self.operation_started.emit()

        def _do_deploy(cb):
            summary = deploy_title(
                self._ps5_cfg,
                port.title_id,
                slug,
                title_dir,
                fast_update=fast_update,
                progress_cb=cb,
                ftp_factory=self._ftp_factory,
            )
            # Stamp the ACTUAL local cached engine version (never claim an unbuilt remote tag!).
            from hub.catalog import cached_appimage_for

            cached = cached_appimage_for(port.id)
            tag = (
                (extract_tag_from_appimage_name(cached[0]) if cached else None)
                or (cached[0] if cached else None)
            )
            dep_mode = "ffpkg" if getattr(summary, "mode", "") == "ffpkg" else "loose"
            if tag and not self._offline_preview:
                if write_ps5_installed_version(
                    self._ps5_cfg,
                    port.title_id,
                    tag,
                    install_mode=dep_mode,
                    ftp_factory=self._ftp_factory,
                ):
                    self.ps5_version_deployed.emit(port.title_id, tag, dep_mode)
            return summary

        self._run_task(
            _do_deploy,
            on_ok=lambda s: (
                self._progress_bar.set_complete(f"Deployed {len(s.uploaded)} files to {s.storage_root}"),
                self._build_log.appendPlainText(f"[FTP] Deployed {len(s.uploaded)} files ({s.mode})."),
                self.operation_completed.emit(),
            ),
            on_err=self._on_build_failed,
            on_msg=self._build_log.appendPlainText,
            write=True,
        )

    def _start_deploy_ffpkg(self) -> None:
        if self._port is None or self.is_write_busy():
            return
        if not self._ps5_cfg.host:
            self._ps5_status_badge.setText("PS5 Status: Configure PS5 IP via PS5 Setup... first.")
            return
        port = self._port
        ffpkg = self._resolved_ffpkg_path()
        self._progress_bar.set_stage(5, f"Deploying {ffpkg.name} to PS5...", active=True)
        self.operation_started.emit()
        self._run_task(
            lambda cb: deploy_ffpkg(
                self._ps5_cfg, port.title_id, ffpkg, progress_cb=cb, ftp_factory=self._ftp_factory
            ),
            on_ok=lambda s: (
                self._progress_bar.set_complete(f"Uploaded {port.title_id}.ffpkg to {s.storage_root}"),
                self.operation_completed.emit(),
            ),
            on_err=self._on_build_failed,
            on_msg=self._build_log.appendPlainText,
            write=True,
        )

    # ── Mods Handlers ────────────────────────────────────────────────────────

    def _refresh_staged_mods_list(self) -> None:
        if self._port is None:
            self._mods_browser.set_staged_mods([])
            return
        self._mods_browser.set_staged_mods(list_staged_mods(self._port.id))

    def _stage_mod_folder(self) -> None:
        if self._port is None:
            return
        self.popup_opened.emit()
        folder = QFileDialog.getExistingDirectory(self, "Select RomFS Mod Folder", str(Path.home()))
        if not folder:
            return
        try:
            staged = stage_local_mod(Path(folder), self._port.id)
            self._mods_browser.set_status_text(f"Staged mod '{staged.name}' ({staged.file_count} files).")
            self._refresh_staged_mods_list()
        except Exception as exc:
            QMessageBox.warning(self, "Incompatible or Invalid Mod", str(exc))

    def _stage_mod_archive(self) -> None:
        if self._port is None:
            return
        self.popup_opened.emit()
        arc, _ = QFileDialog.getOpenFileName(
            self, "Select Mod Archive", str(Path.home()), "Mod Archives (*.zip *.7z);;All Files (*)"
        )
        if not arc:
            return
        try:
            staged = stage_local_mod(Path(arc), self._port.id)
            self._mods_browser.set_status_text(f"Staged mod '{staged.name}' ({staged.file_count} files).")
            self._refresh_staged_mods_list()
        except Exception as exc:
            QMessageBox.warning(self, "Incompatible or Invalid Mod", str(exc))

    def _upload_staged_mod(self, mod: StagedMod) -> None:
        if self._port is None or not self._ps5_cfg.host:
            self._mods_browser.set_status_text("Configure PS5 IP via PS5 Setup... first.")
            return
        slug = resolve_data_slug(self._port, self._port_config)
        self._mods_browser.set_status_text(f"Uploading '{mod.name}' to PS5 ({self._storage_label()})...")
        self._run_task(
            lambda cb: upload_mod_folder(
                self._ps5_cfg, slug, mod.path, mod.name, progress_cb=cb, ftp_factory=self._ftp_factory
            ),
            on_ok=lambda files: (
                self._mods_browser.set_status_text(f"Uploaded '{mod.name}' ({len(files)} files) to PS5."),
                self._refresh_remote_mods(),
            ),
            on_err=lambda e: self._mods_browser.set_status_text(f"Upload failed: {e}"),
            write=True,
        )

    def _push_all_staged_mods(self) -> None:
        if self._port is None:
            return
        if not self._ps5_cfg.host:
            self._mods_browser.set_status_text("Configure PS5 IP via PS5 Setup... first.")
            return
        staged_list = list_staged_mods(self._port.id)
        if not staged_list:
            self._mods_browser.set_status_text("No local mods queued to push.")
            return
        slug = resolve_data_slug(self._port, self._port_config)
        self._mods_browser.set_status_text(f"Pushing {len(staged_list)} queued mod(s) to PS5...")

        def _do_push(cb: Callable[[str], None]) -> int:
            total_files = 0
            for m in staged_list:
                cb(f"Uploading '{m.name}' to PS5 ({self._ps5_cfg.storage_root})...")
                uploaded = upload_mod_folder(
                    self._ps5_cfg, slug, m.path, m.name, progress_cb=cb, ftp_factory=self._ftp_factory
                )
                total_files += len(uploaded)
            return total_files

        self._run_task(
            _do_push,
            on_ok=lambda total: (
                self._mods_browser.set_status_text(f"Pushed {len(staged_list)} mod(s) ({total} files) to PS5."),
                self._refresh_remote_mods(),
            ),
            on_err=lambda e: self._mods_browser.set_status_text(f"Push queue failed: {e}"),
            on_msg=self._mods_browser.set_status_text,
            write=True,
        )

    def _remove_staged_mod(self, mod: StagedMod) -> None:
        if self._port is None:
            return
        if mod.path.exists():
            shutil.rmtree(mod.path, ignore_errors=True)
        self._mods_browser.set_status_text(f"Removed '{mod.name}' from local queue.")
        self._refresh_staged_mods_list()

    def _refresh_remote_mods(self) -> None:
        if self._port is None or not self._ps5_cfg.host:
            self._mods_browser.set_remote_mods([])
            return
        slug = resolve_data_slug(self._port, self._port_config)
        self._run_task(
            lambda _cb: list_remote_mods(self._ps5_cfg, slug, ftp_factory=self._ftp_factory),
            on_ok=self._mods_browser.set_remote_mods,
            on_err=lambda e: self._mods_browser.set_status_text(f"PS5 mod list failed: {e}"),
        )

    def _delete_remote_mod_by_name(self, mod_name: str) -> None:
        if self._port is None or not mod_name:
            return
        if not self._ps5_cfg.host:
            self._mods_browser.set_status_text("Configure PS5 IP via PS5 Setup... first.")
            return
        slug = resolve_data_slug(self._port, self._port_config)
        self._run_task(
            lambda _cb: delete_remote_mod(self._ps5_cfg, slug, mod_name, ftp_factory=self._ftp_factory),
            on_ok=lambda n: (
                self._mods_browser.set_status_text(f"Removed '{mod_name}' ({n} entries deleted)."),
                self._refresh_remote_mods(),
            ),
            on_err=lambda e: self._mods_browser.set_status_text(f"Delete failed: {e}"),
            write=True,
            label=f"Delete PS5 mod ({mod_name})",
        )

    def _install_gb_mod(self, mod: GameBananaMod, file_index: int = 0) -> None:
        if self._port is None:
            return
        port_id = self._port.id
        slug = resolve_data_slug(self._port, self._port_config)
        upload_to_ps5 = bool(self._ps5_cfg.host)
        self._mods_browser.set_status_text(f"Downloading & validating '{mod.name}'...")

        def _do_install(cb: Callable[[str], None]) -> tuple[StagedMod, list[str]]:
            staged = download_and_stage_mod(
                port_id, mod, file_index=file_index, progress_cb=lambda _p, m: cb(m)
            )
            uploaded: list[str] = []
            if upload_to_ps5:
                cb(f"Uploading '{staged.name}' to PS5 ({self._ps5_cfg.storage_root})...")
                uploaded = upload_mod_folder(
                    self._ps5_cfg, slug, staged.path, staged.name, progress_cb=cb, ftp_factory=self._ftp_factory
                )
            return staged, uploaded

        def _on_installed(res: tuple[StagedMod, list[str]]) -> None:
            staged, uploaded = res
            self._refresh_staged_mods_list()
            if uploaded:
                self._mods_browser.set_status_text(
                    f"Installed '{staged.name}' to PS5 ({len(uploaded)} files)."
                )
                self._refresh_remote_mods()
            else:
                self._mods_browser.set_status_text(
                    f"Staged '{staged.name}' locally (configure PS5 IP to upload)."
                )

        self._run_task(
            _do_install,
            on_ok=_on_installed,
            on_err=lambda e: self._mods_browser.set_status_text(f"Mod install failed: {e}"),
            on_msg=self._mods_browser.set_status_text,
            write=True,
        )

    # ── Saves & Logs Handlers ────────────────────────────────────────────────

    def _on_save_profile_combo_changed(self, _index: int) -> None:
        if not hasattr(self, "_save_profile_combo"):
            return
        prof = str(self._save_profile_combo.currentData() or "").strip() or "default"
        self._save_profile_edit.setText(prof)

    def _on_saves_table_row_clicked(self, row: int, _col: int) -> None:
        item = self._saves_table.item(row, 0)
        if item is None:
            return
        raw_name = str(item.data(Qt.ItemDataRole.UserRole) or item.text()).strip()
        if not raw_name or raw_name == "(root)":
            return
        self._select_save_profile_key(raw_name)

    def _select_save_profile_key(self, key: str) -> None:
        clean = (key or "").strip() or "default"
        self._save_profile_edit.setText(clean)
        if hasattr(self, "_save_profile_combo"):
            idx = self._save_profile_combo.findData(clean)
            if idx >= 0:
                self._save_profile_combo.setCurrentIndex(idx)

    def _refresh_save_profiles(self) -> None:
        if self._port is None:
            return
        if not self._ps5_cfg.host:
            self._logs_status_lbl.setText("Configure PS5 IP via PS5 Setup... first.")
            return
        slug = resolve_data_slug(self._port, self._port_config)

        def _scan(_cb: Any) -> tuple[list[Any], dict[str, str]]:
            profs = list_save_profiles(self._ps5_cfg, slug, ftp_factory=self._ftp_factory)
            users = probe_ps5_usernames(self._ps5_cfg, ftp_factory=self._ftp_factory)
            return profs, users

        self._run_task(
            _scan,
            on_ok=self._populate_saves_table,
            on_err=lambda e: self._logs_status_lbl.setText(f"Save scan failed: {e}"),
        )

    def _populate_saves_table(self, payload: Any) -> None:
        if isinstance(payload, tuple) and len(payload) == 2:
            profiles, usernames = payload
        else:
            profiles, usernames = list(payload or []), {}
        self._saves_table.setRowCount(len(profiles))
        for r, prof in enumerate(profiles):
            disp = str(getattr(prof, "display_name", "") or usernames.get(str(prof.name).lower(), "")).strip()
            label = f"{disp} ({prof.name})" if disp else str(prof.name)
            it = QTableWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, str(prof.name))
            self._saves_table.setItem(r, 0, it)
            self._saves_table.setItem(r, 1, QTableWidgetItem(str(prof.storage_root)))
            self._saves_table.setItem(r, 2, QTableWidgetItem(str(prof.file_count)))
            self._saves_table.setItem(r, 3, QTableWidgetItem(str(prof.total_bytes)))

        # Populate Target PS5 User dropdown with real PS5 usernames first, then discovered save profiles
        if hasattr(self, "_save_profile_combo"):
            prev = self._save_profile_edit.text().strip()
            self._save_profile_combo.blockSignals(True)
            self._save_profile_combo.clear()
            seen: set[str] = set()
            for uid_key, uname in sorted(usernames.items(), key=lambda kv: kv[0]):
                if uid_key not in seen:
                    self._save_profile_combo.addItem(f"{uname} ({uid_key})", uid_key)
                    seen.add(uid_key)
            for prof in profiles:
                pname = str(prof.name)
                if pname == "(root)" or pname in seen:
                    continue
                disp = str(getattr(prof, "display_name", "") or usernames.get(pname.lower(), "")).strip()
                lbl = f"{disp} ({pname})" if disp else pname
                self._save_profile_combo.addItem(lbl, pname)
                seen.add(pname)
            if not seen:
                self._save_profile_combo.addItem("default", "default")
            idx = self._save_profile_combo.findData(prev) if prev else -1
            if idx < 0:
                idx = 0
            self._save_profile_combo.setCurrentIndex(idx)
            self._save_profile_combo.blockSignals(False)
            self._on_save_profile_combo_changed(idx)

    def _export_saves(self, *, as_zip: bool) -> None:
        if self._port is None:
            return
        if not self._ps5_cfg.host:
            self._logs_status_lbl.setText("Configure PS5 IP via PS5 Setup... first.")
            return
        slug = resolve_data_slug(self._port, self._port_config)
        self.popup_opened.emit()
        if as_zip:
            dest_raw, _ = QFileDialog.getSaveFileName(
                self, "Export PS5 Saves (.zip)", str(Path.home() / f"{slug}-saves.zip"), "ZIP Archive (*.zip)"
            )
        else:
            dest_raw = QFileDialog.getExistingDirectory(self, "Export PS5 Saves to Folder", str(Path.home()))
        if not dest_raw:
            return
        prof = self._save_profile_edit.text().strip() or None
        if prof and (prof == "(root)" or "/" in prof):
            prof = None
        self._run_task(
            lambda cb: export_saves(
                self._ps5_cfg, slug, Path(dest_raw), profile=prof, progress_cb=cb, ftp_factory=self._ftp_factory
            ),
            on_ok=lambda res: self._logs_status_lbl.setText(
                f"Exported {res['file_count']} save files ({res['total_bytes']} bytes)."
            ),
            on_err=lambda e: self._logs_status_lbl.setText(f"Save export failed: {e}"),
            write=False,
            label="Export PS5 Saves",
        )

    def _import_saves(self, *, as_folder: bool = False) -> None:
        if self._port is None:
            return
        if not self._ps5_cfg.host:
            self._logs_status_lbl.setText("Configure PS5 IP via PS5 Setup... first.")
            return
        self.popup_opened.emit()
        if as_folder:
            src_raw = QFileDialog.getExistingDirectory(
                self, "Select Switch Emulator Save Folder (Eden / Ryujinx / Citron / Yuzu / JKSV)", str(Path.home())
            )
        else:
            slug = resolve_data_slug(self._port, self._port_config)
            bdir = data_home() / "save_backups" / slug
            start_dir = str(bdir) if bdir.is_dir() and any(bdir.glob("*.zip")) else str(Path.home())
            src_raw, _ = QFileDialog.getOpenFileName(
                self, "Select Save / Backup Archive (.zip)", start_dir, "ZIP Archive (*.zip);;All Files (*)"
            )
        if not src_raw:
            return
        self._start_save_import_from_path(Path(src_raw))

    def _start_save_import_from_path(self, src_path: Path) -> None:
        if self._port is None:
            return
        if not self._ps5_cfg.host:
            self._logs_status_lbl.setText("Configure PS5 IP via PS5 Setup... first.")
            return
        port = self._port
        slug = resolve_data_slug(port, self._port_config)
        prof = self._save_profile_edit.text().strip() or "default"

        def _after_inspect(info: dict[str, Any]) -> None:
            disp = str(info.get("display_name") or "").strip()
            prof_name = str(info.get("profile") or prof)
            user_label = f"{disp} ({prof_name})" if disp else prof_name
            target_dir = str(info.get("target_dir") or "")
            existing_files = int(info.get("existing_files") or 0)

            if info.get("needs_first_launch"):
                QMessageBox.information(
                    self,
                    i18n_t("save_needs_first_launch_title"),
                    i18n_t("save_needs_first_launch_body", user_label=user_label),
                )
                return

            if existing_files > 0:
                reply = QMessageBox.warning(
                    self,
                    i18n_t("save_overwrite_title"),
                    i18n_t(
                        "save_overwrite_body",
                        user_label=user_label,
                        count=existing_files,
                        target_dir=target_dir,
                    ),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
            else:
                reply = QMessageBox.question(
                    self,
                    i18n_t("save_import_confirm_title"),
                    i18n_t(
                        "save_import_confirm_body",
                        user_label=user_label,
                        target_dir=target_dir,
                    ),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
            if reply != QMessageBox.StandardButton.Yes:
                self._logs_status_lbl.setText("Save import cancelled.")
                return

            def _on_import_done(res: dict[str, Any]) -> None:
                self._logs_status_lbl.setText(
                    f"Imported {res['file_count']} save files -> {res.get('target_dir')} "
                    f"(backup: {res.get('backup_path')})."
                )
                self._refresh_local_backups_list()
                self._refresh_save_profiles()

            self._run_task(
                lambda cb: import_emulator_saves(
                    self._ps5_cfg,
                    slug,
                    src_path,
                    port_id=port.id,
                    profile=prof,
                    progress_cb=cb,
                    ftp_factory=self._ftp_factory,
                ),
                on_ok=_on_import_done,
                on_err=lambda e: self._logs_status_lbl.setText(f"Save import failed: {e}"),
                write=True,
                label="Import PS5 Saves",
            )

        self._run_task(
            lambda _cb: inspect_emulator_save_target(
                self._ps5_cfg, slug, port_id=port.id, profile=prof, ftp_factory=self._ftp_factory
            ),
            on_ok=_after_inspect,
            on_err=lambda e: self._logs_status_lbl.setText(f"Save target check failed: {e}"),
            write=False,
            label="Inspect PS5 Save Target",
        )

    def _logs_dest_dir(self) -> Path:
        pid = self._port.id if self._port is not None else "hub"
        d = data_home() / "logs" / pid
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _pull_ps5_logs(self) -> None:
        if self._port is None:
            return
        if not self._ps5_cfg.host:
            self._logs_status_lbl.setText("Configure PS5 IP via PS5 Setup... first.")
            return
        port = self._port
        slug = resolve_data_slug(port, self._port_config)
        dest_dir = self._logs_dest_dir()
        self._logs_status_lbl.setText("Pulling PS5 logs...")
        self._run_task(
            lambda cb: pull_ps5_logs(
                self._ps5_cfg,
                port.title_id,
                slug,
                port.id,
                dest_dir,
                progress_cb=cb,
                ftp_factory=self._ftp_factory,
            ),
            on_ok=self._populate_pulled_logs,
            on_err=lambda e: self._logs_status_lbl.setText(f"Log pull failed: {e}"),
            write=False,
            label="Pull PS5 Logs",
        )

    def _populate_pulled_logs(self, logs: list[RemoteLogFile]) -> None:
        self._pulled_logs = list(logs)
        self._logs_list.clear()
        for lf in logs:
            tag = " [SKIPPED >16MiB]" if lf.skipped_oversized else f" ({lf.size} B)"
            self._logs_list.addItem(f"{lf.name}{tag}")
        self._logs_status_lbl.setText(f"Pulled {len(logs)} log entries.")
        if logs:
            self._logs_list.setCurrentRow(0)

    def _on_log_selected(self, row: int) -> None:
        if 0 <= row < len(self._pulled_logs):
            lf = self._pulled_logs[row]
            self._log_viewer.setPlainText(lf.warning if lf.skipped_oversized else (lf.content or lf.preview))

    def _open_logs_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._logs_dest_dir())))

    def _attach_issue_screenshots(self) -> None:
        self.popup_opened.emit()
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Attach Screenshots for GitHub Issue",
            str(Path.home()),
            "Images (*.png *.jpg *.jpeg *.webp *.bmp);;All Files (*)",
        )
        if not files:
            return
        for f in files:
            p = Path(f)
            if p.is_file() and p not in self._issue_screenshots:
                self._issue_screenshots.append(p)
        n = len(self._issue_screenshots)
        self._issue_shots_lbl.setText(f"{n} screenshot(s) attached")

    def _clear_issue_screenshots(self) -> None:
        self._issue_screenshots.clear()
        self._issue_shots_lbl.setText("No screenshots attached (optional)")

    def _run_bug_report(self, *, open_github: bool) -> None:
        if self._port is None or self.is_write_busy():
            return
        port = self._port
        slug = resolve_data_slug(port, self._port_config)
        title = self._issue_title_edit.text().strip()
        desc = self._issue_desc_edit.toPlainText().strip()
        build_log = self._build_log.toPlainText()
        shots = list(self._issue_screenshots)
        self._issue_status_lbl.setText("Extracting sanitized PS5 & Hub build logs and building diagnostic .zip...")

        def _on_ok(res: BugReportResult) -> None:
            self._issue_status_lbl.setText(
                f"✓ Saved {res.zip_path.name} ({len(res.collected_logs)} log(s), {len(res.attached_images)} screenshot(s))."
            )
            self.operation_completed.emit()
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(res.zip_path.parent)))
            if open_github and res.issue_url:
                QDesktopServices.openUrl(QUrl(res.issue_url))

        target_repo = self._selected_issue_target_repo()
        self._run_task(
            lambda cb: create_bug_report_bundle(
                port,
                self._ps5_cfg,
                data_slug=slug,
                issue_title=title,
                description=desc,
                build_log=build_log,
                screenshots=shots,
                progress_cb=cb,
                ftp_factory=self._ftp_factory,
                target_repo=target_repo,
            ),
            on_ok=_on_ok,
            on_err=lambda e: self._issue_status_lbl.setText(f"Bug report failed: {e}"),
            on_msg=self._issue_status_lbl.setText,
        )

    # ── Artwork Handlers (Strictly 1 Image) ──────────────────────────────────

    def set_artwork_cover_path(self, cover_path: Path | str | None) -> None:
        self._cover_path_edit.setText(str(cover_path) if cover_path else "")

    def _artwork_options(self) -> CoverFrameOptions:
        return CoverFrameOptions(
            fit_mode="cover",
            zoom=self._zoom_slider.value() / 100.0,
            offset_x=self._offset_x_slider.value() / 100.0,
            offset_y=self._offset_y_slider.value() / 100.0,
        ).clamped()

    def _browse_cover_image(self) -> None:
        self.popup_opened.emit()
        start = self._cover_path_edit.text().strip()
        if start.lower().startswith(("http://", "https://")) or not start:
            start = str(Path.home())
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Select Single Cover Image",
            start,
            "Images (*.png *.jpg *.jpeg *.webp *.bmp);;All Files (*)",
        )
        if chosen:
            self._cover_path_edit.setText(chosen)

    def _on_cover_edit_return(self) -> None:
        raw = self._cover_path_edit.text().strip()
        if raw.lower().startswith(("http://", "https://")):
            self._fetch_artwork_url()

    def _fetch_artwork_url(self, *, then_apply: bool = False, then_deploy: bool = False) -> None:
        if self._port is None or self.is_write_busy():
            return
        raw = self._cover_path_edit.text().strip()
        if not raw.lower().startswith(("http://", "https://")):
            self._artwork_status_lbl.setText("Paste a valid http:// or https:// image URL first.")
            return
        port_id = self._port.id
        self._artwork_status_lbl.setText("Downloading cover image from URL...")

        def _on_fetched(local_path: Path) -> None:
            self._cover_path_edit.setText(str(local_path))
            self.refresh_artwork_preview()
            self._artwork_status_lbl.setText("Fetched cover image — previews updated.")
            if then_apply:
                self._apply_artwork_cover()
            elif then_deploy:
                self._deploy_artwork_to_ps5()

        self._run_task(
            lambda _cb: fetch_cover_from_url(raw, port_id),
            on_ok=_on_fetched,
            on_err=lambda e: self._artwork_status_lbl.setText(f"URL fetch failed: {e}"),
        )

    def refresh_artwork_preview(self) -> None:
        raw = self._cover_path_edit.text().strip()
        if raw.lower().startswith(("http://", "https://")):
            self._artwork_status_lbl.setText("URL detected — click Fetch URL (or press Enter) to download & preview.")
            return
        if not raw or not Path(raw).is_file():
            self._preview_card_lbl.setPixmap(QPixmap())
            self._preview_card_lbl.setText("2:3 Hub Card")
            self._preview_icon_lbl.setPixmap(QPixmap())
            self._preview_icon_lbl.setText("icon0.png (512×512)")
            self._preview_hero_lbl.setPixmap(QPixmap())
            self._preview_hero_lbl.setText("pic0.dds / pic1.dds (4K BC7)")
            return

        cover = Path(raw)
        ps5_opts = self._artwork_options()
        hub_opts = CoverFrameOptions(
            fit_mode="contain",
            zoom=ps5_opts.zoom,
            offset_x=ps5_opts.offset_x,
            offset_y=ps5_opts.offset_y,
        )
        try:
            card_pm = render_preview_pixmap(cover, (160, 240), options=hub_opts, icon_boost=False)
            icon_pm = render_preview_pixmap(cover, (200, 200), options=ps5_opts, icon_boost=True)
            hero_pm = render_preview_pixmap(cover, (356, 200), options=ps5_opts, icon_boost=False)
            self._preview_card_lbl.setPixmap(card_pm)
            self._preview_icon_lbl.setPixmap(icon_pm)
            self._preview_hero_lbl.setPixmap(hero_pm)
        except Exception as exc:
            self._artwork_status_lbl.setText(f"Preview error: {exc}")

    def _apply_artwork_cover(self) -> None:
        if self._port is None:
            return
        raw = self._cover_path_edit.text().strip()
        if raw.lower().startswith(("http://", "https://")):
            self._fetch_artwork_url(then_apply=True)
            return
        if not raw or not Path(raw).is_file():
            self._artwork_status_lbl.setText("Select a valid cover image file or fetch an image URL first.")
            return
        opts = self._artwork_options()
        sce_sys = self._resolved_title_dir() / "sce_sys"
        mirror = sce_sys if sce_sys.is_dir() else None
        try:
            written = apply_port_cover(self._port.id, Path(raw), options=opts, also_mirror_sce_sys=mirror)
        except Exception as exc:
            self._artwork_status_lbl.setText(f"Artwork error: {exc}")
            QMessageBox.warning(self, "Artwork Error", str(exc))
            return
        msg = (
            f"✓ Applied to Hub (Contain) & generated {len(written)} 24-bit RGB PS5 PNGs (Cover)!"
        )
        self._artwork_status_lbl.setText(msg)
        self._artwork_banner.setText(msg)
        self._artwork_banner.setVisible(True)
        self._apply_artwork_btn.setText("✓ Applied to Hub!")
        QTimer.singleShot(2500, lambda: self._apply_artwork_btn.setText("Generate && Apply to Hub"))
        self.cover_updated.emit(self._port.id)

    def _reset_artwork_cover(self) -> None:
        if self._port is None:
            return
        clear_port_cover(self._port.id)
        self._cover_path_edit.clear()
        self.refresh_artwork_preview()
        self._artwork_status_lbl.setText("Reset to default Hub cover.")
        self._artwork_banner.setText("✓ Reset to default Hub cover.")
        self._artwork_banner.setVisible(True)
        self.cover_updated.emit(self._port.id)

    def _deploy_artwork_to_ps5(self) -> None:
        if self._port is None or self.is_write_busy():
            return
        raw = self._cover_path_edit.text().strip()
        if raw.lower().startswith(("http://", "https://")):
            self._fetch_artwork_url(then_deploy=True)
            return
        if not self._ps5_cfg.host:
            self._artwork_status_lbl.setText("Configure PS5 IP via PS5 Setup... first.")
            return
        port = self._port
        art_dir = staged_artwork_dir(port.id)
        opts = self._artwork_options()
        cover_file = Path(raw) if raw and Path(raw).is_file() else None
        sce_sys = self._resolved_title_dir() / "sce_sys"
        mirror = sce_sys if sce_sys.is_dir() else None
        self._artwork_status_lbl.setText(f"Encoding 4K BC7 artwork & deploying {port.title_id} to PS5...")

        def _encode_and_deploy(cb: Callable[[str], None]) -> list[str]:
            cb(f"Encoding 4K BC7 PS5 background (pic0.dds / pic1.dds) for {port.title_id}...")
            if cover_file is not None:
                apply_port_cover(
                    port.id,
                    cover_file,
                    options=opts,
                    also_mirror_sce_sys=mirror,
                    generate_dds=True,
                )
            else:
                ensure_port_dds_artwork(
                    port.id,
                    options=opts,
                    also_mirror_sce_sys=mirror,
                )
            return deploy_appmeta(
                self._ps5_cfg, port.title_id, art_dir, progress_cb=cb, ftp_factory=self._ftp_factory
            )

        self._run_task(
            _encode_and_deploy,
            on_ok=lambda files: (
                self._artwork_status_lbl.setText(f"✓ Deployed {len(files)} artwork files (icon0.png + 4K BC7 pic0/pic1.dds) to PS5!"),
                self._artwork_banner.setText(f"✓ Deployed {len(files)} artwork files (icon0.png + 4K BC7 pic0/pic1.dds) to PS5 ({port.title_id})!"),
                self._artwork_banner.setVisible(True),
            ),
            on_err=lambda e: self._artwork_status_lbl.setText(f"Artwork deploy failed: {e}"),
            on_msg=lambda msg: self._artwork_status_lbl.setText(msg),
            write=True,
            label="Deploy Artwork to PS5",
        )

    # ── Global PS5 Setup Dialog ──────────────────────────────────────────────

    def _open_ps5_dialog(self) -> None:
        dlg = PS5ConnectionDialog(probe_fn=self._probe_fn, config=self._ps5_cfg, parent=self)
        if dlg.exec():
            cfg = dlg.connection_config()
            save_ps5_config(cfg)
            self.set_ps5_config(cfg)
            self.ps5_config_changed.emit(cfg)

    @staticmethod
    def _port_has_classic_gui(port: PortEntry, port_config: dict[str, Any]) -> bool:
        """Return False when a port is headless (no per-port desktop GUI)."""
        if port.has_gui is False:
            return False
        if port_config.get("has_gui") is False or port_config.get("headless") is True:
            return False
        if port.local_project_root:
            lpath = Path(port.local_project_root)
            if lpath.is_dir() and not (lpath / "builder" / "gui.py").is_file():
                return False
        return True

    def _on_classic_clicked(self) -> None:
        if self._port is not None:
            self.classic_builder_requested.emit(self._port)

    # ── Console Keyboard Navigation ──────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:
        fw = self.focusWidget()
        is_text_input = isinstance(fw, (QLineEdit, QPlainTextEdit, QSpinBox))
        if is_text_input:
            if event.key() == Qt.Key.Key_Escape:
                fw.clearFocus()
                self.setFocus()
                return
            super().keyPressEvent(event)
            return

        key = event.key()
        mods = event.modifiers()
        if key == Qt.Key.Key_Escape:
            self.back_requested.emit()
        elif key == Qt.Key.Key_Q or (key == Qt.Key.Key_PageUp and mods & Qt.KeyboardModifier.ControlModifier):
            next_key = self._tab_bar.step_tab(-1)
            self._on_tab_changed(next_key)
        elif key == Qt.Key.Key_E or (key == Qt.Key.Key_PageDown and mods & Qt.KeyboardModifier.ControlModifier):
            next_key = self._tab_bar.step_tab(+1)
            self._on_tab_changed(next_key)
        elif key == Qt.Key.Key_F11:
            self.fullscreen_toggle_requested.emit()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event: Any) -> None:
        self.shutdown_workers()
        super().closeEvent(event)
