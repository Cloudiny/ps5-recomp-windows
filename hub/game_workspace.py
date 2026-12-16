# ps5-recomp-windows — Per-game 5-tab PS5 Console Workspace widget.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unified 5-tab console workspace: Build & Deploy, conditional Mods, Saves & Logs, 1-Image Artwork, Settings."""

from __future__ import annotations

import ftplib
import sys
from pathlib import Path
from typing import Any, Callable

from PyQt6.QtCore import QPointF, Qt, QThread, QUrl, pyqtSignal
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

from hub import data_home, default_output_root, hub_root, is_ephemeral_mount_path
from hub.artwork import (
    CoverFrameOptions,
    apply_port_cover,
    clear_port_cover,
    render_preview_pixmap,
    staged_artwork_dir,
)
from hub.catalog import (
    PortEntry,
    get_custom_cover,
    get_port_paths,
    get_ps5_prefs,
    get_start_fullscreen,
    load_prefs,
    save_prefs,
    set_port_paths,
    set_ps5_prefs,
    set_start_fullscreen,
)
from hub.console_ui import (
    ConsoleHintBar,
    ConsoleTabBar,
    PS5ConnectionDialog,
    SixStageProgressBar,
)
from hub.engine_runner import BuildRequest, EngineBuildWorker
from hub.mods import (
    GameBananaMod,
    download_and_stage_mod,
    fetch_mods_page,
    list_staged_mods,
    port_supports_mods,
    resolve_gamebanana_game_id,
    stage_local_mod,
)
from hub.ps5_ftp import (
    PS5ConnectionConfig,
    RemoteLogFile,
    SUPPORTED_STORAGE_ROOTS,
    delete_remote_mod,
    deploy_appmeta,
    deploy_ffpkg,
    deploy_title,
    detect_installed_title,
    export_saves,
    import_saves,
    list_remote_mods,
    list_save_profiles,
    load_ps5_config,
    probe_ps5_connection,
    pull_ps5_logs,
    resolve_data_slug,
    save_ps5_config,
    upload_mod_folder,
)
from hub.wsl_runtime import RuntimeStatus, ensure_linux_ps5_kit, ensure_shared_sdk, probe_runtime_status

_DETACHED_WORKSPACE_WORKERS: set[QThread] = set()


def _qcolor(hex_str: str, fallback: str = "#1a75ff") -> QColor:
    c = QColor(hex_str)
    return c if c.isValid() else QColor(fallback)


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
    close_requested = pyqtSignal()
    ps5_config_changed = pyqtSignal(object)
    hints_changed = pyqtSignal(list)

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
        self._loading_port = False
        self._port_session_id: int = 0

        self._workers: list[QThread] = []
        self._write_workers: set[QThread] = set()
        self._build_worker: EngineBuildWorker | None = None
        self._gb_mods_cache: list[GameBananaMod] = []
        self._pulled_logs: list[RemoteLogFile] = []

        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._apply_base_stylesheet()

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(10)

        root.addWidget(self._build_top_bar())

        self._busy_banner = QLabel("", self)
        self._busy_banner.setObjectName("workspaceBusyBanner")
        self._busy_banner.setWordWrap(True)
        self._busy_banner.setVisible(False)
        self._busy_banner.setStyleSheet(
            "background: rgba(245, 158, 11, 38); color: #fde68a;"
            "border: 1px solid rgba(251, 191, 36, 170); border-radius: 10px;"
            "padding: 7px 12px; font-size: 12px; font-weight: 700;"
        )
        root.addWidget(self._busy_banner)

        self._tab_stack = QStackedWidget(self)
        self._tab_pages: dict[str, QWidget] = {}
        self._build_all_tabs()
        root.addWidget(self._tab_stack, 1)

        self._hint_bar = ConsoleHintBar(self)
        self._hint_bar.set_mode("workspace", tab_key="build")
        root.addWidget(self._hint_bar)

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

        self._tab_bar = ConsoleTabBar(parent=bar)
        lay.addWidget(self._tab_bar, 1)

        self._classic_btn = QPushButton("Classic Builder ↗", bar)
        self._classic_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._classic_btn.setToolTip("Launch the original per-port desktop builder window")
        self._classic_btn.clicked.connect(self._on_classic_clicked)
        lay.addWidget(self._classic_btn)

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
            ("settings", self._create_settings_tab),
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

        paths_box = QGroupBox("Decrypted Game Dump", page)
        p_grid = QGridLayout(paths_box)
        p_grid.setSpacing(8)

        p_grid.addWidget(QLabel("Decrypted Dump:", paths_box), 0, 0)
        self._dump_edit = QLineEdit(paths_box)
        self._dump_edit.setPlaceholderText("Decrypted game dump folder (exefs/ + romfs/) or unpacked .nup file...")
        self._dump_edit.textChanged.connect(self._persist_port_paths)
        p_grid.addWidget(self._dump_edit, 0, 1)
        self._dump_dir_btn = QPushButton("Folder...", paths_box)
        self._dump_dir_btn.clicked.connect(self._browse_dump_dir)
        self._dump_nup_btn = QPushButton(".nup File...", paths_box)
        self._dump_nup_btn.clicked.connect(self._browse_nup_file)
        p_grid.addWidget(self._dump_dir_btn, 0, 2)
        p_grid.addWidget(self._dump_nup_btn, 0, 3)

        p_grid.addWidget(QLabel("Build Output:", paths_box), 1, 0)
        self._out_summary_lbl = QLabel(str(default_output_root()), paths_box)
        self._out_summary_lbl.setStyleSheet(
            "color: #9eb3d2; font-size: 11.5px; padding: 3px 6px;"
            "background: rgba(12, 18, 32, 160); border: 1px solid rgba(255, 255, 255, 18); border-radius: 7px;"
        )
        self._out_summary_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        p_grid.addWidget(self._out_summary_lbl, 1, 1)
        self._change_out_btn = QPushButton("Change in Settings", paths_box)
        self._change_out_btn.setToolTip("Open Settings to change the global Output Folder for all ports.")
        self._change_out_btn.clicked.connect(self._open_output_settings)
        p_grid.addWidget(self._change_out_btn, 1, 2, 1, 2)

        lay.addWidget(paths_box)

        opts_box = QGroupBox("PS5 Build && Deployment Options", page)
        o_grid = QGridLayout(opts_box)
        o_grid.setSpacing(8)

        o_grid.addWidget(QLabel("Resolution:", opts_box), 0, 0)
        self._res_combo = QComboBox(opts_box)
        self._res_combo.addItems(["2560x1440", "3840x2160", "1920x1080", "1280x720"])
        o_grid.addWidget(self._res_combo, 0, 1)

        o_grid.addWidget(QLabel("Target Hz:", opts_box), 0, 2)
        self._fps_combo = QComboBox(opts_box)
        self._fps_combo.addItems(["60", "120", "30"])
        o_grid.addWidget(self._fps_combo, 0, 3)

        o_grid.addWidget(QLabel("FrameGen:", opts_box), 0, 4)
        self._fg_combo = QComboBox(opts_box)
        self._fg_combo.addItems(["off", "2x"])
        o_grid.addWidget(self._fg_combo, 0, 5)

        self._hud_check = QCheckBox("FPS HUD", opts_box)
        self._hud_check.setChecked(True)
        self._prompts_check = QCheckBox("PlayStation Prompts", opts_box)
        self._prompts_check.setChecked(True)
        self._shaders_check = QCheckBox("Pre-compiled Shaders", opts_box)
        self._shaders_check.setChecked(True)
        self._ffpkg_check = QCheckBox("Pack .ffpkg (Single File)", opts_box)
        self._ffpkg_check.setToolTip("Package the PS5 build into a single .ffpkg image instead of a loose title folder.")
        self._auto_deploy_check = QCheckBox("Auto-Deploy to PS5 after Build", opts_box)
        self._auto_deploy_check.setToolTip("Automatically upload the completed build to your configured PS5 over FTP.")

        o_grid.addWidget(self._hud_check, 1, 0, 1, 2)
        o_grid.addWidget(self._prompts_check, 1, 2, 1, 2)
        o_grid.addWidget(self._shaders_check, 1, 4, 1, 2)
        o_grid.addWidget(self._ffpkg_check, 2, 0, 1, 2)
        o_grid.addWidget(self._auto_deploy_check, 2, 2, 1, 4)

        lay.addWidget(opts_box)

        ps5_row = QHBoxLayout()
        ps5_row.setSpacing(8)
        self._ps5_status_badge = QLabel("PS5 Status: Not probed yet", page)
        self._ps5_status_badge.setStyleSheet(
            "background: rgba(16, 24, 42, 220); color: #a9bee0;"
            "border: 1px solid rgba(255, 255, 255, 26); border-radius: 10px; padding: 6px 12px;"
        )
        ps5_row.addWidget(self._ps5_status_badge, 1)
        self._detect_ps5_btn = QPushButton("Detect on PS5", page)
        self._detect_ps5_btn.clicked.connect(self._detect_ps5_title)
        ps5_row.addWidget(self._detect_ps5_btn)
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
            "Upload the built game to your PS5 over FTP (automatically sends .ffpkg when Pack .ffpkg is enabled)."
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
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(10)

        self._mods_status_lbl = QLabel("RomFS mods only (Switch ExeFS / ReShade DLLs are rejected automatically).", page)
        self._mods_status_lbl.setStyleSheet("color: #9cb3d9; font-size: 12px; font-weight: 600;")
        lay.addWidget(self._mods_status_lbl)

        cols = QHBoxLayout()
        cols.setSpacing(10)

        local_box = QGroupBox("Local Staged RomFS Mods", page)
        l_lay = QVBoxLayout(local_box)
        l_btns = QHBoxLayout()
        self._stage_mod_dir_btn = QPushButton("Stage Folder...", local_box)
        self._stage_mod_dir_btn.clicked.connect(self._stage_mod_folder)
        self._stage_mod_arc_btn = QPushButton("Stage .zip / .7z...", local_box)
        self._stage_mod_arc_btn.clicked.connect(self._stage_mod_archive)
        l_btns.addWidget(self._stage_mod_dir_btn)
        l_btns.addWidget(self._stage_mod_arc_btn)
        l_lay.addLayout(l_btns)

        self._staged_mods_list = QListWidget(local_box)
        l_lay.addWidget(self._staged_mods_list, 1)
        self._upload_mod_btn = QPushButton("Upload Selected to PS5", local_box)
        self._upload_mod_btn.clicked.connect(self._upload_selected_mod)
        l_lay.addWidget(self._upload_mod_btn)
        cols.addWidget(local_box, 1)

        remote_box = QGroupBox("Installed PS5 Mods", page)
        r_lay = QVBoxLayout(remote_box)
        self._refresh_remote_mods_btn = QPushButton("Refresh PS5 Mods", remote_box)
        self._refresh_remote_mods_btn.clicked.connect(self._refresh_remote_mods)
        r_lay.addWidget(self._refresh_remote_mods_btn)
        self._remote_mods_list = QListWidget(remote_box)
        r_lay.addWidget(self._remote_mods_list, 1)
        self._delete_remote_mod_btn = QPushButton("Delete Selected from PS5", remote_box)
        self._delete_remote_mod_btn.clicked.connect(self._delete_selected_remote_mod)
        r_lay.addWidget(self._delete_remote_mod_btn)
        cols.addWidget(remote_box, 1)

        lay.addLayout(cols, 1)

        gb_box = QGroupBox("GameBanana Browser", page)
        gb_lay = QVBoxLayout(gb_box)
        gb_search_row = QHBoxLayout()
        self._gb_search_edit = QLineEdit(gb_box)
        self._gb_search_edit.setPlaceholderText("Search GameBanana RomFS mods...")
        self._gb_search_btn = QPushButton("Search GameBanana", gb_box)
        self._gb_search_btn.clicked.connect(self._search_gamebanana)
        gb_search_row.addWidget(self._gb_search_edit, 1)
        gb_search_row.addWidget(self._gb_search_btn)
        gb_lay.addLayout(gb_search_row)

        self._gb_results_list = QListWidget(gb_box)
        self._gb_results_list.setMaximumHeight(150)
        gb_lay.addWidget(self._gb_results_list)

        self._gb_install_btn = QPushButton("Download && Stage Selected Mod", gb_box)
        self._gb_install_btn.clicked.connect(self._install_selected_gb_mod)
        gb_lay.addWidget(self._gb_install_btn)
        lay.addWidget(gb_box)

        return page

    # ── Tab 3: Saves & Logs ──────────────────────────────────────────────────

    def _create_saves_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(10)

        saves_box = QGroupBox("PS5 Save Game Backup && Restore (Mandatory Pre-Import Backup)", page)
        s_lay = QVBoxLayout(saves_box)

        top_row = QHBoxLayout()
        self._refresh_saves_btn = QPushButton("Refresh Save Profiles", saves_box)
        self._refresh_saves_btn.clicked.connect(self._refresh_save_profiles)
        top_row.addWidget(self._refresh_saves_btn)
        top_row.addWidget(QLabel("Target Profile:", saves_box))
        self._save_profile_edit = QLineEdit("default", saves_box)
        self._save_profile_edit.setMaximumWidth(180)
        top_row.addWidget(self._save_profile_edit)
        top_row.addStretch(1)
        s_lay.addLayout(top_row)

        self._saves_table = QTableWidget(0, 4, saves_box)
        self._saves_table.setHorizontalHeaderLabels(["Profile", "Storage", "Files", "Size (Bytes)"])
        self._saves_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._saves_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._saves_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._saves_table.setMaximumHeight(165)
        s_lay.addWidget(self._saves_table)

        s_btns = QHBoxLayout()
        self._export_save_zip_btn = QPushButton("Export Save (.zip)", saves_box)
        self._export_save_zip_btn.clicked.connect(lambda: self._export_saves(as_zip=True))
        self._export_save_dir_btn = QPushButton("Export Save Folder", saves_box)
        self._export_save_dir_btn.clicked.connect(lambda: self._export_saves(as_zip=False))
        self._import_save_btn = QPushButton("Import Save (Auto-Backup)", saves_box)
        self._import_save_btn.clicked.connect(self._import_saves)
        s_btns.addWidget(self._export_save_zip_btn)
        s_btns.addWidget(self._export_save_dir_btn)
        s_btns.addWidget(self._import_save_btn)
        s_lay.addLayout(s_btns)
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
        self._cover_path_edit.setPlaceholderText("Select a single PNG / JPG / WEBP cover image...")
        self._cover_path_edit.textChanged.connect(self.refresh_artwork_preview)
        pick_row.addWidget(self._cover_path_edit, 1)
        self._pick_cover_btn = QPushButton("Choose Cover Image...", src_box)
        self._pick_cover_btn.clicked.connect(self._browse_cover_image)
        self._reset_artwork_btn = QPushButton("Reset to Default", src_box)
        self._reset_artwork_btn.clicked.connect(self._reset_artwork_cover)
        pick_row.addWidget(self._pick_cover_btn)
        pick_row.addWidget(self._reset_artwork_btn)
        s_lay.addLayout(pick_row)

        opts_row = QHBoxLayout()
        opts_row.setSpacing(14)
        self._fit_cover_radio = QRadioButton("Cover (Fill Crop)", src_box)
        self._fit_contain_radio = QRadioButton("Contain (Blurred Backdrop)", src_box)
        self._fit_cover_radio.setChecked(True)
        self._fit_group = QButtonGroup(src_box)
        self._fit_group.addButton(self._fit_cover_radio)
        self._fit_group.addButton(self._fit_contain_radio)
        self._fit_cover_radio.toggled.connect(self.refresh_artwork_preview)
        opts_row.addWidget(self._fit_cover_radio)
        opts_row.addWidget(self._fit_contain_radio)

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
        lay.addWidget(src_box)

        prev_box = QGroupBox("Live Previews (Hub 2:3 Card · PS5 512×512 Icon · PS5 1920×1080 Home Hero)", page)
        pv_lay = QHBoxLayout(prev_box)
        pv_lay.setSpacing(14)

        self._preview_card_lbl = self._make_preview_slot(prev_box, "2:3 Hub Card", (160, 240))
        self._preview_icon_lbl = self._make_preview_slot(prev_box, "icon0.png (512×512)", (200, 200))
        self._preview_hero_lbl = self._make_preview_slot(prev_box, "pic0.png (1920×1080)", (356, 200))

        for title, lbl in (
            ("2:3 Hub Card", self._preview_card_lbl),
            ("PS5 icon0.png (512×512)", self._preview_icon_lbl),
            ("PS5 pic0.png (1920×1080)", self._preview_hero_lbl),
        ):
            col = QVBoxLayout()
            cap = QLabel(title, prev_box)
            cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cap.setStyleSheet("color: #9eb3d2; font-size: 11px; font-weight: 700;")
            col.addWidget(cap)
            col.addWidget(lbl, 1, Qt.AlignmentFlag.AlignCenter)
            pv_lay.addLayout(col)

        lay.addWidget(prev_box, 1)

        art_btns = QHBoxLayout()
        self._apply_artwork_btn = QPushButton("Generate && Apply to Hub", page)
        self._apply_artwork_btn.clicked.connect(self._apply_artwork_cover)
        self._deploy_artwork_btn = QPushButton("Deploy Artwork to PS5", page)
        self._deploy_artwork_btn.clicked.connect(self._deploy_artwork_to_ps5)
        self._artwork_status_lbl = QLabel("Select 1 cover image to generate 24-bit RGB icon0.png + pic0.png + pic1.png.", page)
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

    # ── Tab 5: Settings ──────────────────────────────────────────────────────

    def _create_settings_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(10)

        ps5_box = QGroupBox("Global PS5 Connection", page)
        pg = QGridLayout(ps5_box)
        pg.setSpacing(8)
        pg.addWidget(QLabel("PS5 IP / Host:", ps5_box), 0, 0)
        self._settings_ip_edit = QLineEdit(ps5_box)
        pg.addWidget(self._settings_ip_edit, 0, 1)
        pg.addWidget(QLabel("Port:", ps5_box), 0, 2)
        self._settings_port_spin = QSpinBox(ps5_box)
        self._settings_port_spin.setRange(1, 65535)
        self._settings_port_spin.setValue(2121)
        pg.addWidget(self._settings_port_spin, 0, 3)

        pg.addWidget(QLabel("Storage Drive:", ps5_box), 1, 0)
        self._settings_storage_combo = QComboBox(ps5_box)
        self._settings_storage_combo.addItems(["auto", *SUPPORTED_STORAGE_ROOTS])
        pg.addWidget(self._settings_storage_combo, 1, 1)

        self._settings_save_ps5_btn = QPushButton("Save PS5 Settings", ps5_box)
        self._settings_save_ps5_btn.clicked.connect(self._save_settings_ps5)
        self._settings_test_ps5_btn = QPushButton("Test Connection && Detect Drives", ps5_box)
        self._settings_test_ps5_btn.clicked.connect(self._test_settings_ps5)
        self._open_ps5_dialog_btn = QPushButton("PS5 Connection Dialog...", ps5_box)
        self._open_ps5_dialog_btn.clicked.connect(self._open_ps5_dialog)
        pg.addWidget(self._settings_save_ps5_btn, 1, 2)
        pg.addWidget(self._settings_test_ps5_btn, 1, 3)
        pg.addWidget(self._open_ps5_dialog_btn, 2, 0, 1, 2)
        self._settings_ps5_status = QLabel("", ps5_box)
        self._settings_ps5_status.setStyleSheet("color: #9eb3d2; font-size: 11.5px;")
        pg.addWidget(self._settings_ps5_status, 2, 2, 1, 2)
        lay.addWidget(ps5_box)

        hub_box = QGroupBox("Hub Display && Global Defaults", page)
        hg = QGridLayout(hub_box)
        hg.setSpacing(8)
        hg.addWidget(QLabel("Output Folder:", hub_box), 0, 0)
        self._default_out_edit = QLineEdit(hub_box)
        self._default_out_edit.setPlaceholderText(str(default_output_root()))
        self._default_out_edit.setToolTip(
            "Global parent folder for PS5 builds (each game is saved under <Output Folder>/<port_id>)."
        )
        self._default_out_edit.textChanged.connect(self._save_default_out_root)
        hg.addWidget(self._default_out_edit, 0, 1)
        self._default_out_btn = QPushButton("Browse...", hub_box)
        self._default_out_btn.clicked.connect(self._browse_default_out_dir)
        hg.addWidget(self._default_out_btn, 0, 2)

        self._fullscreen_check = QCheckBox("Start in Fullscreen Console Mode", hub_box)
        self._fullscreen_check.toggled.connect(self._on_fullscreen_pref_toggled)
        hg.addWidget(self._fullscreen_check, 1, 0, 1, 3)
        lay.addWidget(hub_box)

        rt_box = QGroupBox("Shared Runtime && ps5-kit-v1", page)
        rt_lay = QHBoxLayout(rt_box)
        self._runtime_status_lbl = QLabel("Checking runtime...", rt_box)
        self._runtime_status_lbl.setWordWrap(True)
        self._repair_runtime_btn = QPushButton("Check / Repair Runtime && SDK", rt_box)
        self._repair_runtime_btn.clicked.connect(self._repair_runtime_sdk)
        rt_lay.addWidget(self._runtime_status_lbl, 1)
        rt_lay.addWidget(self._repair_runtime_btn)
        lay.addWidget(rt_box)

        lay.addStretch(1)
        return page

    # ── Public API & State Sync ──────────────────────────────────────────────

    def current_port(self) -> PortEntry | None:
        return self._port

    def ps5_config(self) -> PS5ConnectionConfig:
        return self._ps5_cfg

    def set_ps5_config(self, cfg: PS5ConnectionConfig) -> None:
        self._ps5_cfg = cfg
        self._loading_port = True
        try:
            self._settings_ip_edit.setText(cfg.host)
            self._settings_port_spin.setValue(int(cfg.port) if 1 <= int(cfg.port) <= 65535 else 2121)
            idx = self._settings_storage_combo.findText(cfg.storage_root or "auto")
            self._settings_storage_combo.setCurrentIndex(max(0, idx))
        finally:
            self._loading_port = False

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
        page = self._tab_pages.get(key)
        if page is not None:
            idx = list(self._tab_pages.keys()).index(key)
            self._tab_stack.setCurrentIndex(idx)
        self._hint_bar.set_mode("workspace", tab_key=key)
        self.hints_changed.emit(self._hint_bar.hints())

    def set_port(self, port: PortEntry, port_config: dict[str, Any] | None = None) -> None:
        self._port_session_id += 1
        self._port = port
        self._port_config = dict(port_config) if port_config else {}
        self.clear_busy_notice()

        self._title_badge.setText(port.title_id)
        self._game_title_lbl.setText(port.name)
        self._apply_port_theme(port)

        supports_mods = port_supports_mods(port, self._port_config)
        self._tab_bar.set_tab_visible("mods", supports_mods)
        gb_id = resolve_gamebanana_game_id(port, self._port_config)
        self._gb_search_btn.setEnabled(gb_id > 0)
        self._gb_install_btn.setEnabled(gb_id > 0)

        self._loading_port = True
        try:
            saved = get_port_paths(port.id)
            self._dump_edit.setText(saved["dump_path"])

            custom_cover = get_custom_cover(port.id)
            self._cover_path_edit.setText(str(custom_cover) if custom_cover else "")
        finally:
            self._loading_port = False

        self._refresh_out_summary()
        self._refresh_staged_mods_list()
        self.refresh_artwork_preview()
        self._progress_bar.reset()
        self._ps5_status_badge.setText(f"PS5 Status: Ready ({port.title_id})")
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
                storage_root=str(prefs.get("ps5_storage", "auto")),
            )
            self.set_ps5_config(cfg)
            saved_out = str(load_prefs().get("default_out_root", "") or "").strip()
            if saved_out and is_ephemeral_mount_path(saved_out):
                saved_out = ""
            self._default_out_edit.setPlaceholderText(str(default_output_root()))
            self._default_out_edit.setText(saved_out)
            self._fullscreen_check.setChecked(get_start_fullscreen())
        finally:
            self._loading_port = False
        self._refresh_out_summary()

        if self._offline_preview:
            self._runtime_status_lbl.setText("Offline preview mode — runtime check skipped.")
        else:
            self._runtime_status_lbl.setText("Checking runtime in background...")

    def set_runtime_status(self, status: RuntimeStatus) -> None:
        """Update the Settings runtime status label from an asynchronous probe."""
        self._runtime_status_lbl.setText(status.detail)

    def show_busy_notice(self, message: str) -> None:
        """Display a prominent inline notice inside the workspace while an operation is active."""
        self._busy_banner.setText(message)
        self._busy_banner.setVisible(True)

    def clear_busy_notice(self) -> None:
        self._busy_banner.clear()
        self._busy_banner.setVisible(False)

    # ── Worker Tracking & Lifecycle ──────────────────────────────────────────

    def _track_worker(self, worker: QThread, *, write: bool = False) -> None:
        if worker not in self._workers:
            self._workers.append(worker)
        if write:
            self._write_workers.add(worker)
        worker.finished.connect(lambda w=worker: self._on_worker_finished(w))

    def _on_worker_finished(self, worker: QThread) -> None:
        if worker in self._workers:
            self._workers.remove(worker)
        self._write_workers.discard(worker)
        if worker is self._build_worker:
            self._build_worker = None
        if not worker.isRunning():
            worker.setParent(None)
        if not self.is_busy():
            self.clear_busy_notice()

    def is_busy(self) -> bool:
        if self._build_worker is not None and self._build_worker.isRunning():
            return True
        return any(w.isRunning() for w in self._workers)

    def is_write_busy(self) -> bool:
        """Return True if a build or mutating transfer/write worker is actively running."""
        if self._build_worker is not None and self._build_worker.isRunning():
            return True
        if any(w.isRunning() for w in self._write_workers):
            return True
        if self.is_busy() and not any(w.isRunning() for w in self._workers):
            return True
        return False

    def request_cancel_all(self) -> None:
        if self._build_worker is not None and self._build_worker.isRunning():
            self._build_worker.request_cancel("keep")
        for w in list(self._workers):
            if w.isRunning():
                w.requestInterruption()

    def shutdown_workers(self, timeout_ms: int = 500) -> None:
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
    ) -> _TaskWorker:
        sid = self._port_session_id
        worker = _TaskWorker(fn, self)
        self._track_worker(worker, write=write)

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
        set_port_paths(
            self._port.id,
            dump_path=self._dump_edit.text().strip(),
        )

    def _open_output_settings(self) -> None:
        self.set_current_tab("settings")
        self._default_out_edit.setFocus()

    def _refresh_out_summary(self) -> None:
        self._out_summary_lbl.setText(str(self._resolved_out_root()))

    def _browse_dump_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Select Decrypted Game Dump Folder (exefs/ + romfs/)",
            self._dump_edit.text() or str(Path.home()),
        )
        if chosen:
            self._dump_edit.setText(chosen)

    def _browse_nup_file(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Select Decrypted .nup Archive",
            self._dump_edit.text() or str(Path.home()),
            "Decrypted .nup Archives (*.nup);;All Files (*)",
        )
        if chosen:
            self._dump_edit.setText(chosen)

    def _toggle_build_log(self, checked: bool) -> None:
        self._build_log.setVisible(checked)
        self._log_toggle_btn.setText("Hide Build Log" if checked else "Show Build Log")

    def _resolved_out_root(self) -> Path:
        raw = self._default_out_edit.text().strip()
        if raw and is_ephemeral_mount_path(raw):
            raw = ""
        base = Path(raw) if raw else default_output_root()
        if self._port is not None:
            return base if base.name == self._port.id else (base / self._port.id)
        return base

    def _resolved_title_dir(self) -> Path:
        assert self._port is not None
        out_root = self._resolved_out_root()
        candidates = [
            out_root / f"{self._port.title_id}-vulkan",
            out_root / self._port.title_id,
        ]
        for c in candidates:
            if c.is_dir():
                return c
        return candidates[0]

    def _start_build(self, action: str = "build") -> None:
        if self._port is None or self.is_busy():
            return
        dump_raw = self._dump_edit.text().strip()
        if dump_raw and Path(dump_raw).suffix.lower() in (".nsp", ".xci", ".nsz", ".xcz"):
            QMessageBox.warning(
                self,
                "Decrypted Dump Required",
                "Encrypted package files (.nsp / .xci / .nsz / .xcz) are not supported.\n"
                "Select your already-decrypted game dump folder (exefs/ + romfs/).",
            )
            return
        req = BuildRequest(
            port=self._port,
            action=action,
            game_path=Path(dump_raw) if dump_raw else None,
            out_root=self._resolved_out_root(),
            res=self._res_combo.currentText(),
            hz=int(self._fps_combo.currentText()),
            frame_gen=self._fg_combo.currentText(),
            fps_hud=self._hud_check.isChecked(),
            include_prompts=self._prompts_check.isChecked(),
            include_shaders=self._shaders_check.isChecked(),
            pack_ffpkg=self._ffpkg_check.isChecked(),
            eboot_only=False,
            auto_deploy=self._auto_deploy_check.isChecked(),
            ps5_config=self._ps5_cfg,
        )
        self._build_log.clear()
        self._progress_bar.set_stage(0, f"Starting {self._port.name} build...", active=True)
        worker = EngineBuildWorker(req, self)
        self._build_worker = worker
        self._track_worker(worker)
        worker.stage_changed.connect(lambda idx, name: self._progress_bar.set_stage(idx, name, active=True))
        worker.progress.connect(lambda pct, msg: self._progress_bar.set_progress(pct, msg))
        worker.log_line.connect(self._build_log.appendPlainText)
        worker.finished_ok.connect(self._on_build_ok)
        worker.failed.connect(self._on_build_failed)
        worker.cancelled.connect(self._on_build_cancelled)
        worker.start()

    def _on_build_ok(self, result: dict[str, Any]) -> None:
        self._progress_bar.set_complete("Build complete")
        self._build_log.appendPlainText(f"[OK] Title output: {result.get('title_dir', '')}")

    def _on_build_failed(self, err: str) -> None:
        self._progress_bar.set_failed(err.splitlines()[0] if err else "Build failed")
        self._build_log.appendPlainText(f"[ERROR] {err}")

    def _on_build_cancelled(self, msg: str) -> None:
        self._progress_bar.set_cancelled(msg)
        self._build_log.appendPlainText(f"[CANCELLED] {msg}")

    def _detect_ps5_title(self) -> None:
        if self._port is None or not self._ps5_cfg.host:
            self._ps5_status_badge.setText("PS5 Status: Configure PS5 IP in Settings first.")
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

    def _on_ps5_title_detected(self, st: Any) -> None:
        if st is None:
            self._ps5_status_badge.setText("PS5 Status: Not installed yet")
            return
        self._ps5_status_badge.setText(
            f"PS5 Status: Installed ({st.mode}) on {st.storage_root} · saves={'yes' if st.has_saves else 'no'}"
        )

    def _start_smart_deploy(self) -> None:
        if self._port is None or self.is_busy():
            return
        ffpkg = self._resolved_out_root() / f"{self._port.title_id}.ffpkg"
        title_dir = self._resolved_title_dir()
        if ffpkg.is_file() and (self._ffpkg_check.isChecked() or not title_dir.is_dir()):
            self._start_deploy_ffpkg()
            return
        self._start_deploy_title(fast_update=False)

    def _start_deploy_title(self, *, fast_update: bool) -> None:
        if self._port is None or self.is_busy():
            return
        if not self._ps5_cfg.host:
            self._ps5_status_badge.setText("PS5 Status: Configure PS5 IP in Settings first.")
            return
        port = self._port
        title_dir = self._resolved_title_dir()
        slug = resolve_data_slug(port, self._port_config)
        self._progress_bar.set_stage(5, "Deploying to PS5 via FTP...", active=True)
        self._run_task(
            lambda cb: deploy_title(
                self._ps5_cfg,
                port.title_id,
                slug,
                title_dir,
                fast_update=fast_update,
                progress_cb=cb,
                ftp_factory=self._ftp_factory,
            ),
            on_ok=lambda s: (
                self._progress_bar.set_complete(f"Deployed {len(s.uploaded)} files to {s.storage_root}"),
                self._build_log.appendPlainText(f"[FTP] Deployed {len(s.uploaded)} files ({s.mode})."),
            ),
            on_err=self._on_build_failed,
            on_msg=self._build_log.appendPlainText,
            write=True,
        )

    def _start_deploy_ffpkg(self) -> None:
        if self._port is None or self.is_busy():
            return
        if not self._ps5_cfg.host:
            self._ps5_status_badge.setText("PS5 Status: Configure PS5 IP in Settings first.")
            return
        port = self._port
        ffpkg = self._resolved_out_root() / f"{port.title_id}.ffpkg"
        self._progress_bar.set_stage(5, f"Deploying {ffpkg.name} to PS5...", active=True)
        self._run_task(
            lambda cb: deploy_ffpkg(
                self._ps5_cfg, port.title_id, ffpkg, progress_cb=cb, ftp_factory=self._ftp_factory
            ),
            on_ok=lambda s: self._progress_bar.set_complete(f"Uploaded {port.title_id}.ffpkg to {s.storage_root}"),
            on_err=self._on_build_failed,
            on_msg=self._build_log.appendPlainText,
            write=True,
        )

    # ── Mods Handlers ────────────────────────────────────────────────────────

    def _refresh_staged_mods_list(self) -> None:
        self._staged_mods_list.clear()
        if self._port is None:
            return
        for mod in list_staged_mods(self._port.id):
            item = QListWidgetItem(f"{mod.name} ({mod.file_count} files, {mod.total_bytes // 1024} KiB)")
            item.setData(Qt.ItemDataRole.UserRole, mod)
            self._staged_mods_list.addItem(item)

    def _stage_mod_folder(self) -> None:
        if self._port is None:
            return
        folder = QFileDialog.getExistingDirectory(self, "Select RomFS Mod Folder", str(Path.home()))
        if not folder:
            return
        try:
            staged = stage_local_mod(Path(folder), self._port.id)
            self._mods_status_lbl.setText(f"Staged mod '{staged.name}' ({staged.file_count} files).")
            self._refresh_staged_mods_list()
        except Exception as exc:
            QMessageBox.warning(self, "Incompatible or Invalid Mod", str(exc))

    def _stage_mod_archive(self) -> None:
        if self._port is None:
            return
        arc, _ = QFileDialog.getOpenFileName(
            self, "Select Mod Archive", str(Path.home()), "Mod Archives (*.zip *.7z);;All Files (*)"
        )
        if not arc:
            return
        try:
            staged = stage_local_mod(Path(arc), self._port.id)
            self._mods_status_lbl.setText(f"Staged mod '{staged.name}' ({staged.file_count} files).")
            self._refresh_staged_mods_list()
        except Exception as exc:
            QMessageBox.warning(self, "Incompatible or Invalid Mod", str(exc))

    def _upload_selected_mod(self) -> None:
        if self._port is None:
            return
        item = self._staged_mods_list.currentItem()
        if item is None:
            return
        mod = item.data(Qt.ItemDataRole.UserRole)
        slug = resolve_data_slug(self._port, self._port_config)
        self._mods_status_lbl.setText(f"Uploading '{mod.name}' to PS5...")
        self._run_task(
            lambda cb: upload_mod_folder(
                self._ps5_cfg, slug, mod.path, mod.name, progress_cb=cb, ftp_factory=self._ftp_factory
            ),
            on_ok=lambda files: (
                self._mods_status_lbl.setText(f"Uploaded '{mod.name}' ({len(files)} files)."),
                self._refresh_remote_mods(),
            ),
            on_err=lambda e: self._mods_status_lbl.setText(f"Upload failed: {e}"),
            write=True,
        )

    def _refresh_remote_mods(self) -> None:
        if self._port is None:
            return
        slug = resolve_data_slug(self._port, self._port_config)
        self._run_task(
            lambda _cb: list_remote_mods(self._ps5_cfg, slug, ftp_factory=self._ftp_factory),
            on_ok=self._populate_remote_mods,
            on_err=lambda e: self._mods_status_lbl.setText(f"PS5 mod list failed: {e}"),
        )

    def _populate_remote_mods(self, entries: list[dict[str, Any]]) -> None:
        self._remote_mods_list.clear()
        for entry in entries:
            item = QListWidgetItem(str(entry["name"]))
            item.setData(Qt.ItemDataRole.UserRole, entry)
            self._remote_mods_list.addItem(item)

    def _delete_selected_remote_mod(self) -> None:
        if self._port is None:
            return
        item = self._remote_mods_list.currentItem()
        if item is None:
            return
        mod_name = str(item.data(Qt.ItemDataRole.UserRole)["name"])
        slug = resolve_data_slug(self._port, self._port_config)
        self._run_task(
            lambda _cb: delete_remote_mod(self._ps5_cfg, slug, mod_name, ftp_factory=self._ftp_factory),
            on_ok=lambda n: (
                self._mods_status_lbl.setText(f"Removed '{mod_name}' ({n} entries deleted)."),
                self._refresh_remote_mods(),
            ),
            on_err=lambda e: self._mods_status_lbl.setText(f"Delete failed: {e}"),
            write=True,
        )

    def _search_gamebanana(self) -> None:
        if self._port is None:
            return
        game_id = resolve_gamebanana_game_id(self._port, self._port_config)
        if game_id <= 0:
            return
        query = self._gb_search_edit.text().strip()
        self._mods_status_lbl.setText(f"Searching GameBanana (Game {game_id})...")
        self._run_task(
            lambda _cb: fetch_mods_page(game_id, page=1, search=query),
            on_ok=self._populate_gb_results,
            on_err=lambda e: self._mods_status_lbl.setText(f"GameBanana search failed: {e}"),
        )

    def _populate_gb_results(self, payload: tuple[list[GameBananaMod], int]) -> None:
        mods, total = payload
        self._gb_mods_cache = list(mods)
        self._gb_results_list.clear()
        for mod in mods:
            self._gb_results_list.addItem(f"{mod.name} — by {mod.author or 'unknown'} ({mod.downloads} dl)")
        self._mods_status_lbl.setText(f"Found {total} GameBanana mods (showing {len(mods)}).")

    def _install_selected_gb_mod(self) -> None:
        if self._port is None:
            return
        row = self._gb_results_list.currentRow()
        if row < 0 or row >= len(self._gb_mods_cache):
            return
        mod = self._gb_mods_cache[row]
        port_id = self._port.id
        self._mods_status_lbl.setText(f"Downloading & validating '{mod.name}'...")
        self._run_task(
            lambda cb: download_and_stage_mod(port_id, mod, progress_cb=lambda _p, m: cb(m)),
            on_ok=lambda staged: (
                self._mods_status_lbl.setText(f"Staged '{staged.name}' from GameBanana."),
                self._refresh_staged_mods_list(),
            ),
            on_err=lambda e: self._mods_status_lbl.setText(f"Mod install failed: {e}"),
            on_msg=self._mods_status_lbl.setText,
            write=True,
        )

    # ── Saves & Logs Handlers ────────────────────────────────────────────────

    def _refresh_save_profiles(self) -> None:
        if self._port is None:
            return
        slug = resolve_data_slug(self._port, self._port_config)
        self._run_task(
            lambda _cb: list_save_profiles(self._ps5_cfg, slug, ftp_factory=self._ftp_factory),
            on_ok=self._populate_saves_table,
            on_err=lambda e: self._logs_status_lbl.setText(f"Save scan failed: {e}"),
        )

    def _populate_saves_table(self, profiles: list[Any]) -> None:
        self._saves_table.setRowCount(len(profiles))
        for r, prof in enumerate(profiles):
            self._saves_table.setItem(r, 0, QTableWidgetItem(str(prof.name)))
            self._saves_table.setItem(r, 1, QTableWidgetItem(str(prof.storage_root)))
            self._saves_table.setItem(r, 2, QTableWidgetItem(str(prof.file_count)))
            self._saves_table.setItem(r, 3, QTableWidgetItem(str(prof.total_bytes)))

    def _export_saves(self, *, as_zip: bool) -> None:
        if self._port is None:
            return
        slug = resolve_data_slug(self._port, self._port_config)
        if as_zip:
            dest_raw, _ = QFileDialog.getSaveFileName(
                self, "Export PS5 Saves (.zip)", str(Path.home() / f"{slug}-saves.zip"), "ZIP Archive (*.zip)"
            )
        else:
            dest_raw = QFileDialog.getExistingDirectory(self, "Export PS5 Saves to Folder", str(Path.home()))
        if not dest_raw:
            return
        prof = self._save_profile_edit.text().strip() or None
        self._run_task(
            lambda cb: export_saves(
                self._ps5_cfg, slug, Path(dest_raw), profile=prof, progress_cb=cb, ftp_factory=self._ftp_factory
            ),
            on_ok=lambda res: self._logs_status_lbl.setText(
                f"Exported {res['file_count']} save files ({res['total_bytes']} bytes)."
            ),
            on_err=lambda e: self._logs_status_lbl.setText(f"Save export failed: {e}"),
            write=True,
        )

    def _import_saves(self) -> None:
        if self._port is None:
            return
        src_raw, _ = QFileDialog.getOpenFileName(
            self, "Select Save Archive (.zip)", str(Path.home()), "ZIP Archive (*.zip);;All Files (*)"
        )
        if not src_raw:
            return
        slug = resolve_data_slug(self._port, self._port_config)
        prof = self._save_profile_edit.text().strip() or "default"
        self._run_task(
            lambda cb: import_saves(
                self._ps5_cfg, slug, Path(src_raw), profile=prof, progress_cb=cb, ftp_factory=self._ftp_factory
            ),
            on_ok=lambda res: self._logs_status_lbl.setText(
                f"Imported {res['file_count']} save files (backup: {res.get('backup_path')})."
            ),
            on_err=lambda e: self._logs_status_lbl.setText(f"Save import failed: {e}"),
            write=True,
        )

    def _logs_dest_dir(self) -> Path:
        pid = self._port.id if self._port is not None else "hub"
        d = data_home() / "logs" / pid
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _pull_ps5_logs(self) -> None:
        if self._port is None:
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
            write=True,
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

    # ── Artwork Handlers (Strictly 1 Image) ──────────────────────────────────

    def set_artwork_cover_path(self, cover_path: Path | str | None) -> None:
        self._cover_path_edit.setText(str(cover_path) if cover_path else "")

    def _artwork_options(self) -> CoverFrameOptions:
        return CoverFrameOptions(
            fit_mode="contain" if self._fit_contain_radio.isChecked() else "cover",
            zoom=self._zoom_slider.value() / 100.0,
            offset_x=self._offset_x_slider.value() / 100.0,
            offset_y=self._offset_y_slider.value() / 100.0,
        ).clamped()

    def _browse_cover_image(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Select Single Cover Image",
            self._cover_path_edit.text() or str(Path.home()),
            "Images (*.png *.jpg *.jpeg *.webp *.bmp);;All Files (*)",
        )
        if chosen:
            self._cover_path_edit.setText(chosen)

    def refresh_artwork_preview(self) -> None:
        raw = self._cover_path_edit.text().strip()
        if not raw or not Path(raw).is_file():
            self._preview_card_lbl.setPixmap(QPixmap())
            self._preview_card_lbl.setText("2:3 Hub Card")
            self._preview_icon_lbl.setPixmap(QPixmap())
            self._preview_icon_lbl.setText("icon0.png (512×512)")
            self._preview_hero_lbl.setPixmap(QPixmap())
            self._preview_hero_lbl.setText("pic0.png (1920×1080)")
            return

        cover = Path(raw)
        opts = self._artwork_options()
        try:
            card_pm = render_preview_pixmap(cover, (160, 240), options=opts, icon_boost=False)
            icon_pm = render_preview_pixmap(cover, (200, 200), options=opts, icon_boost=True)
            hero_pm = render_preview_pixmap(cover, (356, 200), options=opts, icon_boost=False)
            self._preview_card_lbl.setPixmap(card_pm)
            self._preview_icon_lbl.setPixmap(icon_pm)
            self._preview_hero_lbl.setPixmap(hero_pm)
        except Exception as exc:
            self._artwork_status_lbl.setText(f"Preview error: {exc}")

    def _apply_artwork_cover(self) -> None:
        if self._port is None:
            return
        raw = self._cover_path_edit.text().strip()
        if not raw or not Path(raw).is_file():
            self._artwork_status_lbl.setText("Select a valid cover image file first.")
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
        self._artwork_status_lbl.setText(f"Generated {len(written)} 24-bit RGB PNGs & synced Hub cover.")
        self.cover_updated.emit(self._port.id)

    def _reset_artwork_cover(self) -> None:
        if self._port is None:
            return
        clear_port_cover(self._port.id)
        self._cover_path_edit.clear()
        self.refresh_artwork_preview()
        self._artwork_status_lbl.setText("Reset to default Hub cover.")
        self.cover_updated.emit(self._port.id)

    def _deploy_artwork_to_ps5(self) -> None:
        if self._port is None or self.is_busy():
            return
        if not self._ps5_cfg.host:
            self._artwork_status_lbl.setText("Configure PS5 IP in Settings first.")
            return
        port = self._port
        art_dir = staged_artwork_dir(port.id)
        raw = self._cover_path_edit.text().strip()
        if raw and Path(raw).is_file():
            try:
                sce_sys = self._resolved_title_dir() / "sce_sys"
                mirror = sce_sys if sce_sys.is_dir() else None
                apply_port_cover(port.id, Path(raw), options=self._artwork_options(), also_mirror_sce_sys=mirror)
            except Exception as exc:
                self._artwork_status_lbl.setText(f"Artwork error: {exc}")
                QMessageBox.warning(self, "Artwork Error", str(exc))
                return
        self._artwork_status_lbl.setText(f"Deploying artwork for {port.title_id} to PS5...")
        self._run_task(
            lambda cb: deploy_appmeta(
                self._ps5_cfg, port.title_id, art_dir, progress_cb=cb, ftp_factory=self._ftp_factory
            ),
            on_ok=lambda files: self._artwork_status_lbl.setText(f"Deployed {len(files)} artwork files to PS5."),
            on_err=lambda e: self._artwork_status_lbl.setText(f"Artwork deploy failed: {e}"),
            write=True,
        )

    # ── Settings Handlers ────────────────────────────────────────────────────

    def _save_settings_ps5(self) -> None:
        cfg = PS5ConnectionConfig(
            host=self._settings_ip_edit.text().strip(),
            port=int(self._settings_port_spin.value()),
            storage_root=self._settings_storage_combo.currentText().strip() or "auto",
        )
        set_ps5_prefs(ip=cfg.host, port=cfg.port, storage=cfg.storage_root)
        save_ps5_config(cfg)
        self._ps5_cfg = cfg
        self._settings_ps5_status.setText("PS5 settings saved.")
        self.ps5_config_changed.emit(cfg)

    def _test_settings_ps5(self) -> None:
        self._save_settings_ps5()
        if not self._ps5_cfg.host:
            self._settings_ps5_status.setText("Enter your PS5 IP first.")
            return
        self._settings_ps5_status.setText(f"Probing {self._ps5_cfg.host}:{self._ps5_cfg.port}...")
        self._run_task(
            lambda _cb: self._probe_fn(self._ps5_cfg),
            on_ok=lambda roots: self._settings_ps5_status.setText(
                "Connected: " + (", ".join(roots) if roots else "no mounts")
            ),
            on_err=lambda e: self._settings_ps5_status.setText(f"Failed: {e}"),
        )

    def _open_ps5_dialog(self) -> None:
        dlg = PS5ConnectionDialog(probe_fn=self._probe_fn, config=self._ps5_cfg, parent=self)
        if dlg.exec():
            cfg = dlg.connection_config()
            self.set_ps5_config(cfg)
            self.ps5_config_changed.emit(cfg)

    def _browse_default_out_dir(self) -> None:
        start_dir = self._default_out_edit.text().strip()
        if not start_dir or is_ephemeral_mount_path(start_dir):
            start_dir = str(default_output_root())
        chosen = QFileDialog.getExistingDirectory(self, "Select Output Folder", start_dir)
        if chosen:
            self._default_out_edit.setText(chosen)

    def _save_default_out_root(self) -> None:
        if self._loading_port:
            return
        raw = self._default_out_edit.text().strip()
        if raw and is_ephemeral_mount_path(raw):
            raw = ""
        save_prefs(default_out_root=raw)
        self._refresh_out_summary()

    def _on_fullscreen_pref_toggled(self, checked: bool) -> None:
        if not self._loading_port:
            set_start_fullscreen(checked)

    def _repair_runtime_sdk(self) -> None:
        if self.is_busy():
            return
        self._runtime_status_lbl.setText("Checking / repairing runtime & ps5-kit-v1...")

        def _do_repair(cb: Callable[[str], None]) -> str:
            if sys.platform == "win32":
                ensure_shared_sdk(progress=lambda _p, m: cb(m))
            else:
                ensure_linux_ps5_kit(progress=lambda _p, m: cb(m))
            return probe_runtime_status().detail

        self._run_task(
            _do_repair,
            on_ok=self._runtime_status_lbl.setText,
            on_err=lambda e: self._runtime_status_lbl.setText(f"Runtime check failed: {e}"),
            on_msg=self._runtime_status_lbl.setText,
            write=True,
        )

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
