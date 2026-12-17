# ps5-recomp-windows — Premium GameBanana 2-column Mod Browser & Detail Dialog.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Visual 2-column GameBanana RomFS mod browser, async thumbnails, category pills & detail modal."""

from __future__ import annotations

import io
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QPainter, QPainterPath, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from hub.mods import (
    GB_CATEGORIES,
    GameBananaMod,
    StagedMod,
    browse_gamebanana_mods,
    fetch_mod_detail,
    fetch_mod_image_bytes,
    match_mod_category,
)

_THUMB_CACHE: dict[str, QPixmap] = {}
_DETACHED_MOD_THREADS: set[QThread] = set()


def _format_size(size_bytes: int) -> str:
    b = max(0, int(size_bytes or 0))
    if b >= 1024 * 1024:
        return f"{b / (1024 * 1024):.1f} MB"
    if b >= 1024:
        return f"{b / 1024:.0f} KB"
    return f"{b} B"


def _rounded_pixmap(raw_bytes: bytes, w: int, h: int, radius: int = 8) -> QPixmap | None:
    pm = QPixmap()
    if not pm.loadFromData(raw_bytes):
        # Fallback through Pillow (handles WebP/AVIF on Windows Qt6 wheels lacking optional plugins)
        try:
            with Image.open(io.BytesIO(raw_bytes)) as im:
                buf = io.BytesIO()
                im.convert("RGBA").save(buf, format="PNG")
                if not pm.loadFromData(buf.getvalue(), "PNG"):
                    return None
        except Exception:
            return None
    scaled = pm.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
    x = max(0, (scaled.width() - w) // 2)
    y = max(0, (scaled.height() - h) // 2)
    cropped = scaled.copy(x, y, w, h)
    out = QPixmap(w, h)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    path = QPainterPath()
    path.addRoundedRect(0.0, 0.0, float(w), float(h), float(radius), float(radius))
    p.setClipPath(path)
    p.drawPixmap(0, 0, cropped)
    p.end()
    return out


class _WorkerThread(QThread):
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, fn: Callable[[], Any], parent: Any = None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            res = self._fn()
            if not self.isInterruptionRequested():
                self.succeeded.emit(res)
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.failed.emit(str(exc))


class _ThumbBatchWorker(QThread):
    thumb_ready = pyqtSignal(str, bytes)

    def __init__(
        self,
        urls: list[str],
        fetch_fn: Callable[[str], bytes | None],
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._urls = list(urls)
        self._fetch_fn = fetch_fn

    def run(self) -> None:
        pending = [u for u in self._urls if u and u not in _THUMB_CACHE]
        if not pending:
            return

        def _dl(url: str) -> tuple[str, bytes | None]:
            if self.isInterruptionRequested():
                return url, None
            try:
                return url, self._fetch_fn(url)
            except Exception:
                return url, None

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(_dl, u) for u in pending]
            for fut in as_completed(futures):
                if self.isInterruptionRequested():
                    pool.shutdown(wait=False, cancel_futures=True)
                    return
                try:
                    url, data = fut.result()
                except Exception:
                    continue
                if data and not self.isInterruptionRequested():
                    self.thumb_ready.emit(url, data)


def _shutdown_thread(w: QThread | None, timeout_ms: int = 350) -> None:
    if w is None or not w.isRunning():
        return
    w.requestInterruption()
    if not w.wait(timeout_ms):
        for sig_name in ("succeeded", "failed", "thumb_ready", "finished"):
            sig = getattr(w, sig_name, None)
            if sig is not None:
                try:
                    sig.disconnect()
                except TypeError:
                    pass
        w.setParent(None)
        _DETACHED_MOD_THREADS.add(w)
        w.finished.connect(lambda t=w: _DETACHED_MOD_THREADS.discard(t))


class GameBananaModCard(QFrame):
    """Clickable horizontal mod card with rounded thumbnail, title, meta & Install button."""

    clicked = pyqtSignal(object)
    install_clicked = pyqtSignal(object)

    def __init__(
        self,
        mod: GameBananaMod,
        *,
        accent: str = "#10b981",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.mod = mod
        self._accent = accent
        self.setObjectName("gbModCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(84)
        self.setStyleSheet(
            """
            QFrame#gbModCard {
                background: rgba(11, 17, 30, 225);
                border: 1px solid rgba(255, 255, 255, 22);
                border-radius: 12px;
            }
            QFrame#gbModCard:hover {
                background: rgba(18, 28, 48, 245);
                border-color: rgba(255, 255, 255, 68);
            }
            """
        )

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 12, 8)
        lay.setSpacing(12)

        self._thumb_lbl = QLabel(self)
        self._thumb_lbl.setFixedSize(108, 66)
        self._thumb_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._thumb_lbl.setStyleSheet(
            "background: rgba(8, 12, 22, 240); color: #5b7094; border: 1px solid rgba(255,255,255,20);"
            "border-radius: 8px; font-size: 10px; font-weight: 700;"
        )
        self._thumb_lbl.setText("MOD")
        if mod.thumb_url and mod.thumb_url in _THUMB_CACHE:
            self._thumb_lbl.setPixmap(_THUMB_CACHE[mod.thumb_url])
            self._thumb_lbl.setText("")
        lay.addWidget(self._thumb_lbl)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 2, 0, 2)
        text_col.setSpacing(4)

        title_lbl = QLabel(mod.name, self)
        title_lbl.setStyleSheet("color: #f3f7ff; font-size: 13px; font-weight: 800; background: transparent;")
        title_lbl.setWordWrap(False)
        text_col.addWidget(title_lbl)

        cat = mod.category or "Mod"
        author = mod.author or "Unknown"
        meta_lbl = QLabel(f"{author}  ·  {cat}  ·  ★ {mod.likes}", self)
        meta_lbl.setStyleSheet("color: #8ca3c7; font-size: 11px; font-weight: 600; background: transparent;")
        text_col.addWidget(meta_lbl)
        text_col.addStretch(1)
        lay.addLayout(text_col, 1)

        c = QColor(accent)
        accent_hex = c.name() if c.isValid() else "#10b981"
        self.install_btn = QPushButton("Install", self)
        self.install_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.install_btn.setFixedHeight(30)
        self.install_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {accent_hex}; border: 1px solid rgba(255,255,255,26);"
            "  border-radius: 8px; padding: 4px 12px; font-size: 12px; font-weight: 800; }"
            f"QPushButton:hover {{ background: {accent_hex}; color: #08101c; border-color: {accent_hex}; }}"
        )
        self.install_btn.clicked.connect(lambda _chk=False: self.install_clicked.emit(self.mod))
        lay.addWidget(self.install_btn)

    def set_thumbnail_pixmap(self, pm: QPixmap) -> None:
        self._thumb_lbl.setPixmap(pm)
        self._thumb_lbl.setText("")

    def mouseReleaseEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.mod)
        super().mouseReleaseEvent(event)


class ModDetailDialog(QDialog):
    """Rich GameBanana mod detail modal with gallery, file picker, description & Install to PS5."""

    install_requested = pyqtSignal(object, int)

    def __init__(
        self,
        mod: GameBananaMod,
        *,
        port_name: str = "",
        has_ps5: bool = False,
        accent: str = "#10b981",
        fetch_detail_fn: Callable[[GameBananaMod], GameBananaMod] | None = None,
        fetch_img_fn: Callable[[str], bytes | None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._mod = mod
        self._has_ps5 = has_ps5
        self._accent = QColor(accent).name() if QColor(accent).isValid() else "#10b981"
        self._fetch_detail_fn = fetch_detail_fn or (lambda m: fetch_mod_detail(m.mod_id, wip=m.wip))
        self._fetch_img_fn = fetch_img_fn or fetch_mod_image_bytes
        self._workers: list[QThread] = []
        self._gallery_urls: list[str] = list(mod.gallery_urls)
        if not self._gallery_urls and (mod.full_img_url or mod.thumb_url):
            self._gallery_urls = [mod.full_img_url or mod.thumb_url]
        self._gallery_idx = 0
        self._gallery_bytes: dict[str, bytes] = {}

        suffix = f" — {port_name}" if port_name else ""
        self.setWindowTitle(f"{mod.name}{suffix}")
        self.setMinimumSize(720, 560)
        self.setStyleSheet(
            f"""
            QDialog {{
                background: #080f1d;
                color: #eaf0ff;
                border: 1px solid {self._accent};
            }}
            QLabel {{ color: #d6e2f5; background: transparent; }}
            QComboBox {{
                background: rgba(14, 22, 38, 240);
                color: #f3f7ff;
                border: 1px solid rgba(255, 255, 255, 42);
                border-radius: 9px;
                padding: 7px 12px;
                font-size: 12px;
                font-weight: 700;
            }}
            QPlainTextEdit {{
                background: rgba(10, 16, 28, 220);
                color: #dde8fa;
                border: 1px solid rgba(255, 255, 255, 22);
                border-radius: 10px;
                padding: 8px;
                font-size: 12.5px;
            }}
            QPushButton {{
                background: rgba(20, 30, 50, 225);
                color: #e6efff;
                border: 1px solid rgba(255, 255, 255, 38);
                border-radius: 9px;
                padding: 8px 16px;
                font-size: 12px;
                font-weight: 700;
            }}
            QPushButton:hover {{
                background: rgba(34, 50, 82, 240);
                border-color: {self._accent};
            }}
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)

        title_lbl = QLabel(mod.name, self)
        title_lbl.setWordWrap(True)
        title_lbl.setStyleSheet("color: #ffffff; font-size: 22px; font-weight: 800;")
        root.addWidget(title_lbl)

        self._meta_lbl = QLabel(self._format_meta(mod), self)
        self._meta_lbl.setStyleSheet("color: #8ea7cc; font-size: 12.5px; font-weight: 600;")
        root.addWidget(self._meta_lbl)

        self.file_combo = QComboBox(self)
        self._populate_files(mod.files)
        root.addWidget(self.file_combo)

        gal_row = QHBoxLayout()
        gal_row.setSpacing(14)

        self._preview_lbl = QLabel("Loading preview...", self)
        self._preview_lbl.setFixedSize(268, 152)
        self._preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_lbl.setStyleSheet(
            f"background: rgba(10, 16, 28, 245); color: #7e95b8; border: 1px solid {self._accent};"
            "border-radius: 10px; font-size: 11.5px;"
        )
        gal_row.addWidget(self._preview_lbl)

        gal_ctrl = QVBoxLayout()
        gal_ctrl.addStretch(1)
        nav_row = QHBoxLayout()
        self._prev_img_btn = QPushButton("◀", self)
        self._prev_img_btn.setFixedWidth(40)
        self._prev_img_btn.clicked.connect(lambda: self._step_gallery(-1))
        self._gal_counter_lbl = QLabel("1 / 1", self)
        self._gal_counter_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._gal_counter_lbl.setStyleSheet("color: #9cb2d4; font-size: 11.5px; font-weight: 700;")
        self._next_img_btn = QPushButton("▶", self)
        self._next_img_btn.setFixedWidth(40)
        self._next_img_btn.clicked.connect(lambda: self._step_gallery(+1))
        nav_row.addWidget(self._prev_img_btn)
        nav_row.addWidget(self._gal_counter_lbl, 1)
        nav_row.addWidget(self._next_img_btn)
        gal_ctrl.addLayout(nav_row)

        self._expand_btn = QPushButton("Expand preview", self)
        self._expand_btn.clicked.connect(self._expand_preview)
        gal_ctrl.addWidget(self._expand_btn)
        gal_ctrl.addStretch(1)
        gal_row.addLayout(gal_ctrl, 1)
        root.addLayout(gal_row)

        self._desc_view = QPlainTextEdit(self)
        self._desc_view.setReadOnly(True)
        self._desc_view.setPlainText(mod.summary or "Loading full mod description...")
        root.addWidget(self._desc_view, 1)

        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch(1)
        self.close_btn = QPushButton("Close", self)
        self.close_btn.clicked.connect(self.reject)
        self.open_page_btn = QPushButton("Open page", self)
        self.open_page_btn.clicked.connect(self._open_page)
        self.install_btn = QPushButton("Install to PS5" if has_ps5 else "Download && Stage", self)
        self.install_btn.setStyleSheet(
            f"QPushButton {{ background: {self._accent}; color: #07131e; border: 1px solid {self._accent};"
            "  border-radius: 9px; padding: 9px 20px; font-size: 13px; font-weight: 800; }"
            "QPushButton:hover { border-color: #ffffff; }"
        )
        self.install_btn.clicked.connect(self._on_install_clicked)
        btns.addWidget(self.close_btn)
        btns.addWidget(self.open_page_btn)
        btns.addWidget(self.install_btn)
        root.addLayout(btns)

        self._update_gallery_controls()
        if not mod.files or not mod.gallery_urls:
            self._load_detail_async()
        else:
            self._load_current_gallery_image()

    @staticmethod
    def _format_meta(mod: GameBananaMod) -> str:
        parts = [mod.author or "Unknown", mod.category or "Mod", f"♥ {mod.likes}"]
        if mod.views:
            parts.append(f"{mod.views} views")
        return "  ·  ".join(parts)

    def _populate_files(self, files: list[dict[str, Any]]) -> None:
        self.file_combo.clear()
        if not files:
            self.file_combo.addItem("Loading downloadable files...")
            self.file_combo.setEnabled(False)
            return
        self.file_combo.setEnabled(True)
        for idx, f in enumerate(files):
            fname = str(f.get("_sFile") or f"mod_file_{idx + 1}.zip")
            sz = int(f.get("_nFilesize") or 0)
            label = f"{fname} ({_format_size(sz)})" if sz > 0 else fname
            self.file_combo.addItem(label, idx)

    def _load_detail_async(self) -> None:
        worker = _WorkerThread(lambda: self._fetch_detail_fn(self._mod), self)
        self._workers.append(worker)
        worker.succeeded.connect(self._on_detail_loaded)
        worker.failed.connect(lambda e: self._desc_view.setPlainText(self._mod.summary or f"Could not load details: {e}"))
        worker.start()

    def _on_detail_loaded(self, detail: GameBananaMod) -> None:
        self._mod = GameBananaMod(
            mod_id=detail.mod_id or self._mod.mod_id,
            name=detail.name or self._mod.name,
            author=detail.author or self._mod.author,
            summary=detail.summary or self._mod.summary,
            version=detail.version or self._mod.version,
            category=detail.category or self._mod.category,
            downloads=detail.downloads or self._mod.downloads,
            likes=detail.likes or self._mod.likes,
            views=detail.views or self._mod.views,
            wip=self._mod.wip,
            thumb_url=detail.thumb_url or self._mod.thumb_url,
            full_img_url=detail.full_img_url or self._mod.full_img_url,
            gallery_urls=detail.gallery_urls or self._gallery_urls,
            profile_url=detail.profile_url or self._mod.profile_url,
            files=detail.files or self._mod.files,
        )
        self._meta_lbl.setText(self._format_meta(self._mod))
        self._desc_view.setPlainText(self._mod.summary or "No description provided.")
        self._populate_files(self._mod.files)
        if self._mod.gallery_urls:
            self._gallery_urls = list(self._mod.gallery_urls)
            self._gallery_idx = 0
        self._update_gallery_controls()
        self._load_current_gallery_image()

    def _update_gallery_controls(self) -> None:
        n = len(self._gallery_urls)
        self._gal_counter_lbl.setText(f"{self._gallery_idx + 1} / {n}" if n else "No preview")
        self._prev_img_btn.setEnabled(n > 1)
        self._next_img_btn.setEnabled(n > 1)
        self._expand_btn.setEnabled(n > 0)

    def _step_gallery(self, delta: int) -> None:
        if not self._gallery_urls:
            return
        self._gallery_idx = (self._gallery_idx + delta) % len(self._gallery_urls)
        self._update_gallery_controls()
        self._load_current_gallery_image()

    def _load_current_gallery_image(self) -> None:
        if not self._gallery_urls:
            self._preview_lbl.setText("No preview image")
            return
        url = self._gallery_urls[self._gallery_idx]
        if url in self._gallery_bytes:
            self._apply_preview_bytes(self._gallery_bytes[url])
            return
        self._preview_lbl.setText("Loading preview...")
        worker = _WorkerThread(lambda u=url: (u, self._fetch_img_fn(u)), self)
        self._workers.append(worker)
        worker.succeeded.connect(self._on_gallery_img_ready)
        worker.start()

    def _on_gallery_img_ready(self, payload: tuple[str, bytes | None]) -> None:
        url, raw = payload
        if raw:
            self._gallery_bytes[url] = raw
            if self._gallery_urls and self._gallery_urls[self._gallery_idx] == url:
                self._apply_preview_bytes(raw)
        elif self._gallery_urls and self._gallery_urls[self._gallery_idx] == url:
            self._preview_lbl.setText("Preview unavailable")

    def _apply_preview_bytes(self, raw: bytes) -> None:
        pm = _rounded_pixmap(raw, 266, 150, radius=9)
        if pm is not None:
            self._preview_lbl.setPixmap(pm)
            self._preview_lbl.setText("")

    def _expand_preview(self) -> None:
        if not self._gallery_urls:
            return
        url = self._gallery_urls[self._gallery_idx]
        raw = self._gallery_bytes.get(url)
        if not raw:
            return
        pm = QPixmap()
        if not pm.loadFromData(raw):
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"{self._mod.name} — Preview")
        dlg.setStyleSheet("background: #060b14;")
        lay = QVBoxLayout(dlg)
        img_lbl = QLabel(dlg)
        img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        img_lbl.setPixmap(pm.scaled(960, 600, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        lay.addWidget(img_lbl)
        dlg.resize(980, 620)
        dlg.exec()

    def _open_page(self) -> None:
        if self._mod.profile_url:
            QDesktopServices.openUrl(QUrl(self._mod.profile_url))

    def _on_install_clicked(self) -> None:
        file_idx = self.file_combo.currentData()
        idx = int(file_idx) if isinstance(file_idx, int) else 0
        self.install_requested.emit(self._mod, idx)
        self.accept()

    def shutdown(self) -> None:
        for w in list(self._workers):
            _shutdown_thread(w)
        self._workers.clear()

    def closeEvent(self, event: Any) -> None:
        self.shutdown()
        super().closeEvent(event)


class ModsBrowserWidget(QWidget):
    """Unified premium Mods tab: 2-column GameBanana Browser + Your Mods (PS5 & Local)."""

    install_mod_requested = pyqtSignal(object, int)  # (GameBananaMod, file_index)
    stage_folder_requested = pyqtSignal()
    stage_archive_requested = pyqtSignal()
    upload_staged_requested = pyqtSignal(object)  # StagedMod
    push_queue_requested = pyqtSignal()
    remove_staged_requested = pyqtSignal(object)  # StagedMod
    refresh_remote_requested = pyqtSignal()
    delete_remote_requested = pyqtSignal(str)  # mod_name

    def __init__(self, *, offline_preview: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._offline_preview = offline_preview
        self._game_id = 0
        self._port_name = ""
        self._has_ps5 = False
        self._accent = "#10b981"
        self._all_mods: list[GameBananaMod] = []
        self._active_category = "all"
        self._cards: list[GameBananaModCard] = []
        self._cards_by_thumb: dict[str, list[GameBananaModCard]] = {}
        self._remote_entries: list[dict[str, Any]] = []
        self._staged_entries: list[StagedMod] = []
        self._remote_rows: list[QWidget] = []
        self._staged_rows: list[QWidget] = []
        self._remote_mods_path = "/data/mods/"
        self._search_worker: _WorkerThread | None = None
        self._thumb_worker: _ThumbBatchWorker | None = None
        self._session_id = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 2, 4, 2)
        root.setSpacing(8)

        # Header + Search controls
        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        self._eyebrow_lbl = QLabel("From GameBanana and your PS5 console", self)
        self._eyebrow_lbl.setStyleSheet("color: #34d399; font-size: 11px; font-style: italic; font-weight: 700;")
        self._heading_lbl = QLabel("Mods", self)
        self._heading_lbl.setStyleSheet("color: #ffffff; font-size: 18px; font-weight: 800;")
        title_col.addWidget(self._eyebrow_lbl)
        title_col.addWidget(self._heading_lbl)
        hdr_row.addLayout(title_col, 1)

        self.search_edit = QLineEdit(self)
        self.search_edit.setPlaceholderText("Search mods on GameBanana...")
        self.search_edit.setMinimumWidth(220)
        self.search_edit.returnPressed.connect(self.trigger_search)
        self.sort_combo = QComboBox(self)
        self.sort_combo.addItems(["default", "new", "updated"])
        self.sort_combo.setFixedWidth(104)
        self.sort_combo.currentIndexChanged.connect(lambda _i: self.trigger_search())
        self.search_btn = QPushButton("Search", self)
        self.search_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search_btn.clicked.connect(self.trigger_search)
        hdr_row.addWidget(self.search_edit)
        hdr_row.addWidget(self.sort_combo)
        hdr_row.addWidget(self.search_btn)
        root.addLayout(hdr_row)

        # Sub-tabs (Browse / Your Mods) + count + RomFS-only filter
        sub_row = QHBoxLayout()
        sub_row.setSpacing(10)
        self._browse_tab_btn = QPushButton("Browse", self)
        self._browse_tab_btn.setCheckable(True)
        self._browse_tab_btn.setChecked(True)
        self._browse_tab_btn.clicked.connect(lambda: self._switch_subtab(0))
        self._yours_tab_btn = QPushButton("Your Mods (0/0)", self)
        self._yours_tab_btn.setCheckable(True)
        self._yours_tab_btn.clicked.connect(lambda: self._switch_subtab(1))
        self.status_lbl = QLabel("Open Mods to browse GameBanana.", self)
        self.status_lbl.setStyleSheet("color: #34d399; font-size: 12px; font-weight: 700;")
        self.romfs_only_check = QCheckBox("PS5 RomFS-compatible mods only", self)
        self.romfs_only_check.setChecked(True)
        self.romfs_only_check.toggled.connect(lambda _chk: self.trigger_search())
        sub_row.addWidget(self._browse_tab_btn)
        sub_row.addWidget(self._yours_tab_btn)
        sub_row.addWidget(self.status_lbl, 1)
        sub_row.addWidget(self.romfs_only_check)
        root.addLayout(sub_row)

        # Stacked sub-pages: 0 = Browse Grid, 1 = Your Mods
        self._sub_stack = QStackedWidget(self)
        self._sub_stack.addWidget(self._build_browse_page())
        self._sub_stack.addWidget(self._build_your_mods_page())
        root.addWidget(self._sub_stack, 1)

        self._apply_accent_styles()

    def _build_browse_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        cat_row = QHBoxLayout()
        cat_row.setSpacing(6)
        self._cat_btns: dict[str, QPushButton] = {}
        for key, label in GB_CATEGORIES:
            btn = QPushButton(f"{label.replace('&', '&&')} (0)", page)
            btn.setCheckable(True)
            btn.setChecked(key == "all")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _chk=False, k=key: self.select_category(k))
            self._cat_btns[key] = btn
            cat_row.addWidget(btn)
        cat_row.addStretch(1)
        lay.addLayout(cat_row)

        self._grid_scroll = QScrollArea(page)
        self._grid_scroll.setWidgetResizable(True)
        self._grid_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._grid_scroll.setStyleSheet("QScrollArea { background: transparent; } QScrollArea > QWidget > QWidget { background: transparent; }")

        self._grid_host = QWidget(self._grid_scroll)
        self._grid_layout = QGridLayout(self._grid_host)
        self._grid_layout.setContentsMargins(2, 2, 6, 4)
        self._grid_layout.setHorizontalSpacing(10)
        self._grid_layout.setVerticalSpacing(8)
        self._grid_layout.setColumnStretch(0, 1)
        self._grid_layout.setColumnStretch(1, 1)
        self._grid_scroll.setWidget(self._grid_host)
        lay.addWidget(self._grid_scroll, 1)

        self._footer_lbl = QLabel("Click any mod to view its gallery and full description.", page)
        self._footer_lbl.setStyleSheet("color: #7c93b8; font-size: 11px;")
        lay.addWidget(self._footer_lbl)
        return page

    def _build_your_mods_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(10)

        # Clean top toolbar matching the sleek stacked Your Mods design
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.stage_arc_btn = QPushButton("Install .zip / .7z", page)
        self.stage_arc_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stage_arc_btn.clicked.connect(self.stage_archive_requested.emit)
        self.stage_dir_btn = QPushButton("Install folder", page)
        self.stage_dir_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stage_dir_btn.clicked.connect(self.stage_folder_requested.emit)
        self.refresh_remote_btn = QPushButton("Refresh PS5", page)
        self.refresh_remote_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_remote_btn.setStyleSheet(
            "QPushButton { background: #38bdf8; color: #061423; border: 1px solid #38bdf8;"
            "  border-radius: 9px; padding: 7px 14px; font-size: 12px; font-weight: 800; }"
            "QPushButton:hover { background: #7dd3fc; border-color: #ffffff; }"
        )
        self.refresh_remote_btn.clicked.connect(self.refresh_remote_requested.emit)
        self.push_queue_btn = QPushButton("▲  Push Queue to PS5", page)
        self.push_queue_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.push_queue_btn.clicked.connect(self.push_queue_requested.emit)

        bar.addWidget(self.stage_arc_btn)
        bar.addWidget(self.stage_dir_btn)
        bar.addWidget(self.refresh_remote_btn)
        bar.addStretch(1)
        bar.addWidget(self.push_queue_btn)
        lay.addLayout(bar)

        scroll = QScrollArea(page)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; } QScrollArea > QWidget > QWidget { background: transparent; }")

        host = QWidget(scroll)
        host_lay = QVBoxLayout(host)
        host_lay.setContentsMargins(0, 2, 4, 4)
        host_lay.setSpacing(12)

        card_css = (
            "QFrame#modsPanelCard { background: rgba(11, 18, 32, 228); border: 1px solid rgba(255, 255, 255, 24);"
            "  border-radius: 14px; }"
        )

        # Card 1: Installed on PS5
        self._ps5_card = QFrame(host)
        self._ps5_card.setObjectName("modsPanelCard")
        self._ps5_card.setStyleSheet(card_css)
        ps5_lay = QVBoxLayout(self._ps5_card)
        ps5_lay.setContentsMargins(16, 14, 16, 14)
        ps5_lay.setSpacing(8)
        self._ps5_card_hdr = QLabel(f"Installed on PS5 ({self._remote_mods_path})", self._ps5_card)
        self._ps5_card_hdr.setStyleSheet("color: #f3f7ff; font-size: 14px; font-weight: 800; background: transparent;")
        ps5_lay.addWidget(self._ps5_card_hdr)
        self._ps5_rows_lay = QVBoxLayout()
        self._ps5_rows_lay.setSpacing(6)
        ps5_lay.addLayout(self._ps5_rows_lay)
        host_lay.addWidget(self._ps5_card)

        # Card 2: Local Queue Ready to Push
        self._local_card = QFrame(host)
        self._local_card.setObjectName("modsPanelCard")
        self._local_card.setStyleSheet(card_css)
        loc_lay = QVBoxLayout(self._local_card)
        loc_lay.setContentsMargins(16, 14, 16, 14)
        loc_lay.setSpacing(8)
        loc_hdr = QLabel("Local Queue Ready to Push", self._local_card)
        loc_hdr.setStyleSheet("color: #f3f7ff; font-size: 14px; font-weight: 800; background: transparent;")
        loc_lay.addWidget(loc_hdr)
        self._local_rows_lay = QVBoxLayout()
        self._local_rows_lay.setSpacing(6)
        loc_lay.addLayout(self._local_rows_lay)
        host_lay.addWidget(self._local_card)

        host_lay.addStretch(1)
        scroll.setWidget(host)
        lay.addWidget(scroll, 1)

        self._rebuild_remote_rows()
        self._rebuild_staged_rows()
        return page

    def _apply_accent_styles(self) -> None:
        c = QColor(self._accent)
        hx = c.name() if c.isValid() else "#10b981"
        self._eyebrow_lbl.setStyleSheet(f"color: {hx}; font-size: 11px; font-style: italic; font-weight: 700;")
        self.status_lbl.setStyleSheet(f"color: {hx}; font-size: 12px; font-weight: 700;")
        primary_css = (
            f"QPushButton {{ background: {hx}; color: #07131e; border: 1px solid {hx};"
            "  border-radius: 9px; padding: 7px 16px; font-size: 12px; font-weight: 800; }"
            "QPushButton:hover { border-color: #ffffff; }"
        )
        self.search_btn.setStyleSheet(primary_css)
        self.push_queue_btn.setStyleSheet(primary_css)
        tab_css = (
            "QPushButton { background: rgba(16, 24, 42, 180); color: #9ab0d1;"
            "  border: 1px solid rgba(255,255,255,26); border-radius: 9px; padding: 6px 14px; font-weight: 700; }"
            f"QPushButton:checked {{ background: rgba({c.red()},{c.green()},{c.blue()},42); color: #ffffff;"
            f"  border: 1px solid {hx}; }}"
        )
        self._browse_tab_btn.setStyleSheet(tab_css)
        self._yours_tab_btn.setStyleSheet(tab_css)
        pill_css = (
            "QPushButton { background: transparent; color: #9cb2d4; border: 1px solid transparent;"
            "  border-radius: 9px; padding: 5px 11px; font-size: 11.5px; font-weight: 700; }"
            "QPushButton:hover { color: #ffffff; background: rgba(255,255,255,14); }"
            f"QPushButton:checked {{ background: rgba({c.red()},{c.green()},{c.blue()},44); color: {hx};"
            f"  border: 1px solid {hx}; }}"
        )
        for btn in self._cat_btns.values():
            btn.setStyleSheet(pill_css)

    def _switch_subtab(self, idx: int) -> None:
        self._sub_stack.setCurrentIndex(idx)
        self._browse_tab_btn.setChecked(idx == 0)
        self._yours_tab_btn.setChecked(idx == 1)

    def set_remote_mods_path_label(self, remote_path: str) -> None:
        self._remote_mods_path = remote_path
        self._ps5_card_hdr.setText(f"Installed on PS5 ({remote_path})")

    def configure_port(self, *, game_id: int, port_name: str, accent: str, has_ps5: bool) -> None:
        self._session_id += 1
        self.shutdown_workers()
        self._game_id = int(game_id or 0)
        self._port_name = port_name
        self._has_ps5 = has_ps5
        self._accent = QColor(accent).name() if QColor(accent).isValid() else "#10b981"
        self._all_mods = []
        self._active_category = "all"
        self.search_edit.clear()
        self._eyebrow_lbl.setText(
            f"From GameBanana (ID {self._game_id}) and your PS5 console"
            if self._game_id > 0
            else "Local RomFS mods & your PS5 console"
        )
        self._heading_lbl.setText(f"Mods · {port_name}" if port_name else "Mods")
        self.search_btn.setEnabled(self._game_id > 0)
        self.search_edit.setEnabled(self._game_id > 0)
        self._apply_accent_styles()
        self._rebuild_cards()
        self._switch_subtab(0 if self._game_id > 0 else 1)

    def set_has_ps5(self, has_ps5: bool) -> None:
        self._has_ps5 = bool(has_ps5)

    def set_status_text(self, text: str) -> None:
        self.status_lbl.setText(text)

    def set_staged_mods(self, mods: list[StagedMod]) -> None:
        self._staged_entries = list(mods)
        self._rebuild_staged_rows()
        self._update_your_mods_badge()

    def set_remote_mods(self, entries: list[dict[str, Any]]) -> None:
        self._remote_entries = list(entries)
        self._rebuild_remote_rows()
        self._update_your_mods_badge()

    def remote_mod_rows(self) -> list[QWidget]:
        return list(self._remote_rows)

    def staged_mod_rows(self) -> list[QWidget]:
        return list(self._staged_rows)

    @staticmethod
    def _clear_vbox(lay: QVBoxLayout) -> None:
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.setParent(None)
                w.deleteLater()

    def _rebuild_remote_rows(self) -> None:
        self._clear_vbox(self._ps5_rows_lay)
        self._remote_rows.clear()
        if not self._remote_entries:
            empty = QLabel("No mods installed on PS5 yet, or PS5 not connected.", self._ps5_card)
            empty.setStyleSheet("color: #7c93b8; font-size: 12px; padding: 6px 2px; background: transparent;")
            self._ps5_rows_lay.addWidget(empty)
            return

        for entry in self._remote_entries:
            mod_name = str(entry["name"])
            row = QFrame(self._ps5_card)
            row.setStyleSheet(
                "QFrame { background: rgba(16, 25, 44, 175); border: 1px solid rgba(255,255,255,16); border-radius: 10px; }"
            )
            rl = QHBoxLayout(row)
            rl.setContentsMargins(12, 8, 12, 8)
            rl.setSpacing(10)
            lbl = QLabel(f"📦  {mod_name}", row)
            lbl.setStyleSheet("color: #eef5ff; font-size: 13px; font-weight: 700; border: none; background: transparent;")
            del_btn = QPushButton("Delete", row)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setStyleSheet(
                "QPushButton { background: rgba(127, 29, 29, 55); color: #fca5a5; border: 1px solid rgba(248, 113, 113, 110);"
                "  border-radius: 8px; padding: 5px 14px; font-size: 11.5px; font-weight: 700; }"
                "QPushButton:hover { background: rgba(185, 28, 28, 140); color: #ffffff; border-color: #f87171; }"
            )
            del_btn.clicked.connect(lambda _chk=False, n=mod_name: self.delete_remote_requested.emit(n))
            rl.addWidget(lbl, 1)
            rl.addWidget(del_btn)
            self._ps5_rows_lay.addWidget(row)
            self._remote_rows.append(row)

    def _rebuild_staged_rows(self) -> None:
        self._clear_vbox(self._local_rows_lay)
        self._staged_rows.clear()
        if not self._staged_entries:
            empty = QLabel("No local mods queued yet. Download from Browse or add a .zip / folder.", self._local_card)
            empty.setStyleSheet("color: #7c93b8; font-size: 12px; padding: 6px 2px; background: transparent;")
            self._local_rows_lay.addWidget(empty)
            return

        for mod in self._staged_entries:
            row = QFrame(self._local_card)
            row.setStyleSheet(
                "QFrame { background: rgba(16, 25, 44, 175); border: 1px solid rgba(255,255,255,16); border-radius: 10px; }"
            )
            rl = QHBoxLayout(row)
            rl.setContentsMargins(12, 8, 12, 8)
            rl.setSpacing(8)
            lbl = QLabel(f"📦  {mod.name}  ({mod.file_count} files · {_format_size(mod.total_bytes)})", row)
            lbl.setStyleSheet("color: #eef5ff; font-size: 12.5px; font-weight: 700; border: none; background: transparent;")
            up_btn = QPushButton("Upload to PS5", row)
            up_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            up_btn.clicked.connect(lambda _chk=False, m=mod: self.upload_staged_requested.emit(m))
            rm_btn = QPushButton("Remove", row)
            rm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            rm_btn.setStyleSheet(
                "QPushButton { background: rgba(127, 29, 29, 55); color: #fca5a5; border: 1px solid rgba(248, 113, 113, 110);"
                "  border-radius: 8px; padding: 5px 12px; font-size: 11.5px; font-weight: 700; }"
                "QPushButton:hover { background: rgba(185, 28, 28, 140); color: #ffffff; }"
            )
            rm_btn.clicked.connect(lambda _chk=False, m=mod: self.remove_staged_requested.emit(m))
            rl.addWidget(lbl, 1)
            rl.addWidget(up_btn)
            rl.addWidget(rm_btn)
            self._local_rows_lay.addWidget(row)
            self._staged_rows.append(row)

    def _update_your_mods_badge(self) -> None:
        self._yours_tab_btn.setText(f"Your Mods ({len(self._remote_entries)}/{len(self._staged_entries)})")

    def is_busy(self) -> bool:
        return bool(self._search_worker and self._search_worker.isRunning())

    def trigger_search(self) -> None:
        if self._game_id <= 0:
            return
        _shutdown_thread(self._search_worker)
        _shutdown_thread(self._thumb_worker)
        sid = self._session_id
        gid = self._game_id
        query = self.search_edit.text().strip()
        sort = self.sort_combo.currentText().strip() or "default"
        romfs_only = self.romfs_only_check.isChecked()
        self.status_lbl.setText(f"Loading GameBanana mods ({self._port_name or f'ID {gid}'})...")

        worker = _WorkerThread(
            lambda: browse_gamebanana_mods(gid, query=query, sort=sort, max_pages=3, ps5_romfs_only=romfs_only),
            self,
        )
        self._search_worker = worker

        def _on_ok(mods: list[GameBananaMod]) -> None:
            if sid == self._session_id:
                self._on_mods_loaded(mods)

        def _on_err(err: str) -> None:
            if sid == self._session_id:
                self.status_lbl.setText(f"GameBanana search failed: {err}")

        worker.succeeded.connect(_on_ok)
        worker.failed.connect(_on_err)
        worker.start()

    def _on_mods_loaded(self, mods: list[GameBananaMod]) -> None:
        self._all_mods = list(mods)
        self.status_lbl.setText(
            f"{len(self._all_mods)} mods found on GameBanana ({self._port_name})"
            if self._port_name
            else f"{len(self._all_mods)} mods found on GameBanana"
        )
        self._update_category_counts()
        self._rebuild_cards()
        self._start_thumb_loader()

    def _update_category_counts(self) -> None:
        for key, label in GB_CATEGORIES:
            cnt = sum(1 for m in self._all_mods if match_mod_category(m, key))
            self._cat_btns[key].setText(f"{label.replace('&', '&&')} ({cnt})")

    def select_category(self, cat_key: str) -> None:
        self._active_category = cat_key if cat_key in self._cat_btns else "all"
        for k, btn in self._cat_btns.items():
            btn.setChecked(k == self._active_category)
        self._rebuild_cards()

    def visible_cards(self) -> list[GameBananaModCard]:
        return list(self._cards)

    def _clear_grid(self) -> None:
        self._cards.clear()
        self._cards_by_thumb.clear()
        while self._grid_layout.count():
            item = self._grid_layout.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.setParent(None)
                w.deleteLater()

    def _rebuild_cards(self) -> None:
        self._clear_grid()
        filtered = [m for m in self._all_mods if match_mod_category(m, self._active_category)]
        if not filtered:
            empty = QLabel(
                "No matching RomFS mods found." if self._all_mods else "No mods loaded yet.",
                self._grid_host,
            )
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet("color: #7c93b8; font-size: 13px; padding: 28px;")
            self._grid_layout.addWidget(empty, 0, 0, 1, 2)
            self._footer_lbl.setText("0 mods shown.")
            return

        for idx, mod in enumerate(filtered):
            card = GameBananaModCard(mod, accent=self._accent, parent=self._grid_host)
            card.clicked.connect(self._open_mod_detail)
            card.install_clicked.connect(lambda m: self.install_mod_requested.emit(m, 0))
            self._grid_layout.addWidget(card, idx // 2, idx % 2)
            self._cards.append(card)
            if mod.thumb_url:
                self._cards_by_thumb.setdefault(mod.thumb_url, []).append(card)

        self._footer_lbl.setText(f"• {len(filtered)} mods shown · Click any mod to view its gallery and full description.")

    def _start_thumb_loader(self) -> None:
        if self._offline_preview:
            return
        urls = [m.thumb_url for m in self._all_mods if m.thumb_url and m.thumb_url not in _THUMB_CACHE]
        if not urls:
            return
        _shutdown_thread(self._thumb_worker)
        sid = self._session_id
        worker = _ThumbBatchWorker(urls, fetch_mod_image_bytes, self)
        self._thumb_worker = worker

        def _on_thumb(url: str, raw: bytes) -> None:
            if sid != self._session_id:
                return
            pm = _rounded_pixmap(raw, 108, 66, radius=8)
            if pm is None:
                return
            _THUMB_CACHE[url] = pm
            for card in self._cards_by_thumb.get(url, []):
                card.set_thumbnail_pixmap(pm)

        worker.thumb_ready.connect(_on_thumb)
        worker.start()

    def _open_mod_detail(self, mod: GameBananaMod) -> None:
        dlg = ModDetailDialog(
            mod,
            port_name=self._port_name,
            has_ps5=self._has_ps5,
            accent=self._accent,
            parent=self,
        )
        dlg.install_requested.connect(self.install_mod_requested.emit)
        dlg.exec()
        dlg.shutdown()

    def shutdown_workers(self) -> None:
        _shutdown_thread(self._search_worker)
        _shutdown_thread(self._thumb_worker)
        self._search_worker = None
        self._thumb_worker = None
