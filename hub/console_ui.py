# ps5-recomp-windows — Pure-PyQt6 PlayStation console UI primitives & PS5 connection dialog.
# SPDX-License-Identifier: GPL-3.0-or-later
"""DualSense glyphs, adaptive hint bar, L1/R1 tab bar, 6-stage progress bar, and PS5 FTP dialog."""

from __future__ import annotations

import math
import time
from typing import Any, Callable

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
)
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from hub.catalog import get_ps5_prefs, normalize_ps5_storage, set_ps5_prefs
from hub.engine_runner import BUILD_STAGES
from hub.ps5_ftp import (
    DEFAULT_STORAGE_ROOT,
    PS5ConnectionConfig,
    STORAGE_ROOT_LABELS,
    SUPPORTED_STORAGE_ROOTS,
    probe_ps5_connection,
)

DUALSENSE_COLORS: dict[str, str] = {
    "cross": "#7cb8ff",
    "circle": "#ff7c7c",
    "triangle": "#6be3b0",
    "square": "#e58cff",
    "l1": "#cbd5e1",
    "r1": "#cbd5e1",
    "l1/r1": "#cbd5e1",
}

_SYMBOL_ALIASES: dict[str, str] = {
    "cross": "cross",
    "x": "cross",
    "✕": "cross",
    "×": "cross",
    "circle": "circle",
    "o": "circle",
    "○": "circle",
    "triangle": "triangle",
    "△": "triangle",
    "square": "square",
    "□": "square",
    "l1": "l1",
    "r1": "r1",
    "l1/r1": "l1/r1",
    "l1+r1": "l1/r1",
}

_DETACHED_DIALOG_THREADS: set[QThread] = set()


def _normalize_symbol(symbol: str) -> str:
    key = str(symbol or "").strip().lower()
    return _SYMBOL_ALIASES.get(key, "cross")


class DualSenseIcon(QWidget):
    """Pure-QPainter vector DualSense button / shoulder badge with 1x/2x DPR support."""

    def __init__(self, symbol: str = "cross", *, size: int = 24, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._symbol = _normalize_symbol(symbol)
        self._icon_size = max(16, int(size))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._sync_fixed_size()

    @staticmethod
    def _logical_size_for(sym: str, icon_size: int) -> QSize:
        h = max(16, int(icon_size))
        if sym == "l1/r1":
            w = int(round(h * 2.15))
        elif sym in ("l1", "r1"):
            w = int(round(h * 1.45))
        else:
            w = h
        return QSize(w, h)

    def _logical_size(self) -> QSize:
        return self._logical_size_for(self._symbol, self._icon_size)

    def _sync_fixed_size(self) -> None:
        sz = self._logical_size()
        self.setFixedSize(sz)
        self.updateGeometry()

    def symbol(self) -> str:
        return self._symbol

    def set_symbol(self, symbol: str) -> None:
        norm = _normalize_symbol(symbol)
        if norm != self._symbol:
            self._symbol = norm
            self._sync_fixed_size()
            self.update()

    def color(self) -> QColor:
        return QColor(DUALSENSE_COLORS.get(self._symbol, "#7cb8ff"))

    @staticmethod
    def _paint_glyph(p: QPainter, rect: QRectF, sym: str, color: QColor) -> None:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        inner = rect.adjusted(1.5, 1.5, -1.5, -1.5)
        is_shoulder = sym in ("l1", "r1", "l1/r1")
        radius = inner.height() * 0.36 if is_shoulder else inner.height() * 0.5

        bg = QColor(14, 21, 36, 232)
        border = QColor(color)
        border.setAlpha(140 if not is_shoulder else 115)
        p.setBrush(bg)
        p.setPen(QPen(border, 1.25))
        p.drawRoundedRect(inner, radius, radius)

        if is_shoulder:
            label = "L1/R1" if sym == "l1/r1" else sym.upper()
            font = QFont("DejaVu Sans", max(7, int(round(inner.height() * 0.38))), QFont.Weight.Bold)
            p.setFont(font)
            p.setPen(QColor("#e8f0ff"))
            p.drawText(inner, Qt.AlignmentFlag.AlignCenter, label)
            return

        cx = inner.center().x()
        cy = inner.center().y()
        r = min(inner.width(), inner.height()) * 0.255
        stroke = max(1.8, inner.height() * 0.095)
        pen = QPen(color, stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)

        if sym == "cross":
            p.drawLine(QPointF(cx - r, cy - r), QPointF(cx + r, cy + r))
            p.drawLine(QPointF(cx + r, cy - r), QPointF(cx - r, cy + r))
        elif sym == "circle":
            p.drawEllipse(QPointF(cx, cy), r, r)
        elif sym == "square":
            sq = QRectF(cx - r * 0.92, cy - r * 0.92, r * 1.84, r * 1.84)
            p.drawRoundedRect(sq, 1.2, 1.2)
        elif sym == "triangle":
            top = QPointF(cx, cy - r * 1.05)
            dx = r * math.cos(math.radians(30.0))
            dy = r * math.sin(math.radians(30.0))
            left = QPointF(cx - dx, cy + dy * 1.15)
            right = QPointF(cx + dx, cy + dy * 1.15)
            p.drawPolygon(QPolygonF([top, right, left]))

    def to_pixmap(self, dpr: float = 1.0) -> QPixmap:
        return self.render_pixmap(self._symbol, size=self._icon_size, dpr=dpr)

    @classmethod
    def render_pixmap(cls, symbol: str, *, size: int = 24, dpr: float = 1.0) -> QPixmap:
        norm = _normalize_symbol(symbol)
        color = QColor(DUALSENSE_COLORS.get(norm, "#7cb8ff"))
        ratio = max(1.0, float(dpr))
        logical = cls._logical_size_for(norm, size)
        px_w = max(1, int(round(logical.width() * ratio)))
        px_h = max(1, int(round(logical.height() * ratio)))
        pm = QPixmap(px_w, px_h)
        pm.fill(Qt.GlobalColor.transparent)
        pm.setDevicePixelRatio(ratio)
        painter = QPainter(pm)
        try:
            cls._paint_glyph(
                painter,
                QRectF(0.0, 0.0, float(logical.width()), float(logical.height())),
                norm,
                color,
            )
        finally:
            painter.end()
        return pm

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        try:
            self._paint_glyph(painter, QRectF(self.rect()), self._symbol, self.color())
        finally:
            painter.end()


class ConsoleHintBar(QFrame):
    """Adaptive PlayStation footer hint bar updating cleanly between Home and Workspace contexts."""

    HOME_HINTS_CAROUSEL: list[tuple[str, str]] = [
        ("✕", "Open Workspace"),
        ("△", "Grid / Carousel"),
        ("□", "Pick Cover"),
        ("○", "Close"),
    ]
    HOME_HINTS_GRID: list[tuple[str, str]] = [
        ("✕", "Open Workspace"),
        ("△", "Carousel / Grid"),
        ("□", "Pick Cover"),
        ("○", "Close"),
    ]
    WORKSPACE_HINTS_BY_TAB: dict[str, list[tuple[str, str]]] = {
        "build": [
            ("✕", "Build PS5"),
            ("□", "Deploy FTP"),
            ("L1/R1", "Switch Tab"),
            ("○", "Back Home"),
        ],
        "mods": [
            ("✕", "Stage Mod"),
            ("□", "Upload to PS5"),
            ("L1/R1", "Switch Tab"),
            ("○", "Back Home"),
        ],
        "saves": [
            ("✕", "Export Saves"),
            ("□", "Pull PS5 Logs"),
            ("L1/R1", "Switch Tab"),
            ("○", "Back Home"),
        ],
        "artwork": [
            ("✕", "Apply Cover"),
            ("□", "Deploy Artwork"),
            ("L1/R1", "Switch Tab"),
            ("○", "Back Home"),
        ],
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._hints: list[tuple[str, str]] = []
        self._item_widgets: list[QWidget] = []
        self.setObjectName("consoleHintBar")
        self.setStyleSheet(
            """
            QFrame#consoleHintBar {
                background: rgba(9, 14, 26, 212);
                border: 1px solid rgba(255, 255, 255, 24);
                border-radius: 12px;
            }
            """
        )
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(14, 6, 14, 6)
        self._layout.setSpacing(16)
        self._layout.addStretch(1)
        self.set_mode("home")

    def hints(self) -> list[tuple[str, str]]:
        return list(self._hints)

    def set_mode(self, mode: str, *, tab_key: str = "build", view_mode: str = "carousel") -> None:
        m = str(mode or "home").strip().lower()
        if m == "workspace":
            preset = self.WORKSPACE_HINTS_BY_TAB.get(tab_key, self.WORKSPACE_HINTS_BY_TAB["build"])
        else:
            preset = self.HOME_HINTS_GRID if view_mode == "grid" else self.HOME_HINTS_CAROUSEL
        self.set_hints(preset)

    def set_hints(self, hints: list[tuple[str, str]]) -> None:
        self._hints = [(str(sym), str(label)) for sym, label in hints]
        for w in self._item_widgets:
            self._layout.removeWidget(w)
            w.setParent(None)
            w.deleteLater()
        self._item_widgets.clear()

        while self._layout.count():
            self._layout.takeAt(0)

        self._layout.addStretch(1)
        for sym, text in self._hints:
            holder = QWidget(self)
            row = QHBoxLayout(holder)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            icon = DualSenseIcon(sym, size=20, parent=holder)
            lbl = QLabel(text, holder)
            lbl.setStyleSheet("color: #c9d8ef; font-size: 11.5px; font-weight: 600; background: transparent;")
            row.addWidget(icon)
            row.addWidget(lbl)
            self._layout.addWidget(holder)
            self._item_widgets.append(holder)
        self._layout.addStretch(1)


class ConsoleTabBar(QWidget):
    """Console navigation strip with [L1] / [R1] shoulder pills and conditional tab visibility."""

    DEFAULT_TABS: tuple[tuple[str, str], ...] = (
        ("build", "Build && Deploy"),
        ("mods", "Mods"),
        ("saves", "Saves && Logs"),
        ("artwork", "Artwork"),
    )

    tab_changed = pyqtSignal(str)

    def __init__(
        self,
        tabs: tuple[tuple[str, str], ...] | list[tuple[str, str]] = DEFAULT_TABS,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._accent = "#1a75ff"
        self._accent2 = "#f5c542"
        self._tab_order: list[str] = []
        self._tab_buttons: dict[str, QPushButton] = {}
        self._tab_visible: dict[str, bool] = {}
        self._current_key = ""

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        self._l1_btn = self._make_shoulder_btn("L1", "Previous tab (Q / Ctrl+PgUp)")
        self._l1_btn.clicked.connect(lambda: self.step_tab(-1))
        lay.addWidget(self._l1_btn)

        for key, label in tabs:
            k = str(key)
            qt_label = str(label).replace("&&", "&").replace("&", "&&")
            btn = QPushButton(qt_label, self)
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setObjectName(f"consoleTab_{k}")
            btn.clicked.connect(lambda _chk=False, target=k: self.set_current_tab(target))
            self._tab_order.append(k)
            self._tab_buttons[k] = btn
            self._tab_visible[k] = True
            lay.addWidget(btn)

        self._r1_btn = self._make_shoulder_btn("R1", "Next tab (E / Ctrl+PgDn)")
        self._r1_btn.clicked.connect(lambda: self.step_tab(+1))
        lay.addWidget(self._r1_btn)

        if self._tab_order:
            self._current_key = self._tab_order[0]
        self._refresh_styles()

    def _make_shoulder_btn(self, text: str, tip: str) -> QPushButton:
        btn = QPushButton(self)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(tip)
        btn.setFixedSize(40, 30)
        btn.setStyleSheet(
            """
            QPushButton {
                background: rgba(15, 22, 38, 220);
                border: 1px solid rgba(255, 255, 255, 42);
                border-radius: 10px;
                padding: 2px;
            }
            QPushButton:hover {
                background: rgba(32, 46, 78, 235);
                border-color: rgba(255, 255, 255, 110);
            }
            """
        )
        inner = QHBoxLayout(btn)
        inner.setContentsMargins(2, 2, 2, 2)
        inner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        inner.addWidget(DualSenseIcon(text.lower(), size=20, parent=btn))
        return btn

    def set_accent(self, accent: str, accent2: str = "#f5c542") -> None:
        c1 = QColor(accent)
        c2 = QColor(accent2)
        self._accent = c1.name() if c1.isValid() else "#1a75ff"
        self._accent2 = c2.name() if c2.isValid() else "#f5c542"
        self._refresh_styles()

    def _refresh_styles(self) -> None:
        a = QColor(self._accent)
        a2 = QColor(self._accent2)
        active_bg = f"rgba({a.red()}, {a.green()}, {a.blue()}, 44)"
        active_border = a2.name()
        css = f"""
            QPushButton {{
                background: rgba(14, 20, 34, 170);
                color: #9cb0cf;
                border: 1px solid rgba(255, 255, 255, 26);
                border-bottom: 2px solid transparent;
                border-radius: 10px;
                padding: 6px 14px;
                font-size: 12px;
                font-weight: 700;
            }}
            QPushButton:hover {{
                background: rgba(24, 34, 58, 210);
                color: #f3f7ff;
                border-color: rgba(255, 255, 255, 65);
            }}
            QPushButton:checked {{
                background: {active_bg};
                color: #ffffff;
                border: 1px solid rgba({a.red()}, {a.green()}, {a.blue()}, 150);
                border-bottom: 2.5px solid {active_border};
            }}
        """
        for key, btn in self._tab_buttons.items():
            btn.setStyleSheet(css)
            btn.setChecked(key == self._current_key)

    def visible_tab_keys(self) -> list[str]:
        return [k for k in self._tab_order if self._tab_visible.get(k, True)]

    def is_tab_visible(self, key: str) -> bool:
        return bool(self._tab_visible.get(key, False))

    def set_tab_visible(self, key: str, visible: bool) -> None:
        if key not in self._tab_buttons:
            return
        vis = bool(visible)
        self._tab_visible[key] = vis
        self._tab_buttons[key].setVisible(vis)
        if not vis and self._current_key == key:
            vis_keys = self.visible_tab_keys()
            if vis_keys:
                self.set_current_tab(vis_keys[0], emit=True)
        else:
            self._refresh_styles()

    def current_key(self) -> str:
        return self._current_key

    def tab_label(self, key: str) -> str:
        btn = self._tab_buttons.get(key)
        return btn.text().replace("&&", "&") if btn is not None else ""

    def set_current_tab(self, key: str, *, emit: bool = True) -> bool:
        if key not in self._tab_buttons or not self._tab_visible.get(key, False):
            return False
        changed = key != self._current_key
        self._current_key = key
        self._refresh_styles()
        if emit and changed:
            self.tab_changed.emit(key)
        return True

    def step_tab(self, delta: int) -> str:
        vis = self.visible_tab_keys()
        if not vis:
            return self._current_key
        if self._current_key not in vis:
            next_key = vis[0]
        else:
            idx = vis.index(self._current_key)
            next_key = vis[(idx + int(delta)) % len(vis)]
        self.set_current_tab(next_key, emit=True)
        return next_key

    cycle_tab = step_tab


class SixStageProgressBar(QFrame):
    """Six-stage animated PS5 pipeline bar with strict zero-CPU idle timer management."""

    cancel_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._accent = QColor("#1a75ff")
        self._accent2 = QColor("#f5c542")
        self._stage_idx = 0
        self._percent = 0
        self._state = "idle"  # idle | running | complete | cancelled | failed
        self._pulse_phase = 0.0
        self._start_ts: float | None = None
        self._last_eta_sec: int = -1

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(32)
        self._pulse_timer.timeout.connect(self._on_pulse_tick)

        self.setObjectName("sixStageProgress")
        self.setStyleSheet(
            """
            QFrame#sixStageProgress {
                background: rgba(11, 16, 28, 224);
                border: 1px solid rgba(255, 255, 255, 28);
                border-radius: 14px;
            }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(8)

        nodes_row = QHBoxLayout()
        nodes_row.setSpacing(8)
        self._node_frames: list[QFrame] = []
        self._node_dots: list[QLabel] = []
        self._node_labels: list[QLabel] = []

        for idx, stage_name in enumerate(BUILD_STAGES):
            node = QFrame(self)
            node.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            n_lay = QHBoxLayout(node)
            n_lay.setContentsMargins(8, 5, 8, 5)
            n_lay.setSpacing(6)

            dot = QLabel(str(idx + 1), node)
            dot.setFixedSize(20, 20)
            dot.setAlignment(Qt.AlignmentFlag.AlignCenter)

            lbl = QLabel(stage_name, node)
            lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

            n_lay.addWidget(dot)
            n_lay.addWidget(lbl, 1)
            nodes_row.addWidget(node, 1)
            self._node_frames.append(node)
            self._node_dots.append(dot)
            self._node_labels.append(lbl)

        root.addLayout(nodes_row)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(10)

        self._pct_badge = QLabel("0%", self)
        self._pct_badge.setFixedWidth(48)
        self._pct_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._pct_badge.setStyleSheet(
            "background: rgba(255,255,255,14); color: #e2ecff; border-radius: 8px;"
            "padding: 3px 6px; font-size: 11px; font-weight: 700;"
        )
        meta_row.addWidget(self._pct_badge)

        self._status_lbl = QLabel("Idle — Ready to build or deploy", self)
        self._status_lbl.setStyleSheet("color: #9eb3d2; font-size: 11.5px; font-weight: 600;")
        meta_row.addWidget(self._status_lbl, 1)

        self._eta_lbl = QLabel("", self)
        self._eta_lbl.setVisible(False)
        self._eta_lbl.setStyleSheet(
            "background: rgba(255,255,255,10); color: #cbd9f0; border: 1px solid rgba(255,255,255,20);"
            "border-radius: 8px; padding: 3px 9px; font-size: 11px; font-weight: 700;"
        )
        meta_row.addWidget(self._eta_lbl)

        self._cancel_btn = QPushButton("Cancel", self)
        self._cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cancel_btn.setEnabled(False)
        self._cancel_btn.setVisible(False)
        self._cancel_btn.setStyleSheet(
            """
            QPushButton {
                background: rgba(220, 38, 38, 45);
                color: #fecaca;
                border: 1px solid rgba(239, 68, 68, 150);
                border-radius: 9px;
                padding: 4px 12px;
                font-size: 11px;
                font-weight: 700;
            }
            QPushButton:hover {
                background: rgba(220, 38, 38, 90);
                color: #ffffff;
            }
            """
        )
        self._cancel_btn.clicked.connect(self.cancel_requested.emit)
        meta_row.addWidget(self._cancel_btn)

        root.addLayout(meta_row)
        self._render_nodes()

    @staticmethod
    def _fmt_duration(seconds: float) -> str:
        s = max(0, int(round(seconds)))
        mins, sec = divmod(s, 60)
        hrs, mins = divmod(mins, 60)
        if hrs > 0:
            return f"{hrs}h {mins:02d}m"
        if mins > 0:
            return f"{mins}m {sec:02d}s"
        return f"{sec}s"

    def _update_eta_label(self, *, force: bool = False) -> None:
        if self._start_ts is None:
            self._eta_lbl.setVisible(False)
            self._eta_lbl.clear()
            return
        elapsed = max(0.0, time.monotonic() - self._start_ts)
        sec_int = int(elapsed)
        if not force and sec_int == self._last_eta_sec:
            return
        self._last_eta_sec = sec_int
        if self._state == "complete":
            self._eta_lbl.setText(f"Finished in {self._fmt_duration(elapsed)}")
            self._eta_lbl.setVisible(True)
            return
        if self._state != "running":
            self._eta_lbl.setText(f"Elapsed {self._fmt_duration(elapsed)}")
            self._eta_lbl.setVisible(True)
            return
        if 3 <= self._percent < 100 and elapsed >= 2.0:
            rem = elapsed * (100.0 - float(self._percent)) / float(self._percent)
            self._eta_lbl.setText(f"Elapsed {self._fmt_duration(elapsed)} · Est. ~{self._fmt_duration(rem)} left")
        else:
            self._eta_lbl.setText(f"Elapsed {self._fmt_duration(elapsed)} · Estimating...")
        self._eta_lbl.setVisible(True)

    def _on_pulse_tick(self) -> None:
        if self._state != "running":
            self._stop_pulse()
            return
        self._pulse_phase = (self._pulse_phase + 0.14) % (2.0 * math.pi)
        self._update_eta_label(force=False)
        self._render_nodes()

    def _start_pulse(self) -> None:
        if not self._pulse_timer.isActive():
            self._pulse_timer.start()

    def _stop_pulse(self) -> None:
        if self._pulse_timer.isActive():
            self._pulse_timer.stop()
        self._pulse_phase = 0.0

    def is_animating(self) -> bool:
        return self._pulse_timer.isActive()

    def stage_index(self) -> int:
        return self._stage_idx

    def percent(self) -> int:
        return self._percent

    def state(self) -> str:
        return self._state

    def set_accent(self, accent: str, accent2: str = "#f5c542") -> None:
        c1 = QColor(accent)
        c2 = QColor(accent2)
        self._accent = c1 if c1.isValid() else QColor("#1a75ff")
        self._accent2 = c2 if c2.isValid() else QColor("#f5c542")
        self._render_nodes()

    def set_stage(self, stage_index: int, message: str = "", *, active: bool = True) -> None:
        self._stage_idx = max(0, min(len(BUILD_STAGES) - 1, int(stage_index)))
        self._state = "running" if active else "idle"
        if message:
            self._status_lbl.setText(message)
        if active:
            if self._start_ts is None:
                self._start_ts = time.monotonic()
            self._cancel_btn.setVisible(True)
            self._cancel_btn.setEnabled(True)
            self._update_eta_label(force=True)
            self._start_pulse()
        else:
            self._cancel_btn.setVisible(False)
            self._cancel_btn.setEnabled(False)
            self._stop_pulse()
        self._render_nodes()

    def set_progress(self, pct: int, message: str = "", *, stage_index: int | None = None) -> None:
        self._percent = max(0, min(100, int(pct)))
        self._pct_badge.setText(f"{self._percent}%")
        if stage_index is not None:
            self._stage_idx = max(0, min(len(BUILD_STAGES) - 1, int(stage_index)))
        if message:
            self._status_lbl.setText(message)
        if self._state != "running":
            self._state = "running"
        if self._start_ts is None:
            self._start_ts = time.monotonic()
        self._cancel_btn.setVisible(True)
        self._cancel_btn.setEnabled(True)
        self._update_eta_label(force=True)
        self._start_pulse()
        self._render_nodes()

    def set_complete(self, message: str = "Complete", *, through_stage: int | None = None) -> None:
        self._state = "complete"
        last_idx = len(BUILD_STAGES) - 1
        self._completed_through = last_idx if through_stage is None else max(0, min(last_idx, int(through_stage)))
        self._stage_idx = self._completed_through
        self._percent = 100
        self._pct_badge.setText("100%")
        self._status_lbl.setText(message or "Complete")
        self._cancel_btn.setVisible(False)
        self._cancel_btn.setEnabled(False)
        self._update_eta_label(force=True)
        self._stop_pulse()
        self._render_nodes()

    def set_cancelled(self, message: str = "Cancelled") -> None:
        self._state = "cancelled"
        self._status_lbl.setText(message or "Cancelled")
        self._cancel_btn.setVisible(False)
        self._cancel_btn.setEnabled(False)
        self._update_eta_label(force=True)
        self._stop_pulse()
        self._render_nodes()

    def set_failed(self, message: str = "Failed") -> None:
        self._state = "failed"
        self._status_lbl.setText(message or "Failed")
        self._cancel_btn.setVisible(False)
        self._cancel_btn.setEnabled(False)
        self._update_eta_label(force=True)
        self._stop_pulse()
        self._render_nodes()

    def reset(self) -> None:
        self._state = "idle"
        self._stage_idx = 0
        self._completed_through = len(BUILD_STAGES) - 1
        self._percent = 0
        self._start_ts = None
        self._last_eta_sec = -1
        self._pct_badge.setText("0%")
        self._status_lbl.setText("Idle — Ready to build or deploy")
        self._eta_lbl.setVisible(False)
        self._eta_lbl.clear()
        self._cancel_btn.setVisible(False)
        self._cancel_btn.setEnabled(False)
        self._stop_pulse()
        self._render_nodes()

    def _render_nodes(self) -> None:
        pulse = 0.5 + 0.5 * math.sin(self._pulse_phase)
        a = self._accent
        a2 = self._accent2
        for idx, (frame, dot, lbl) in enumerate(zip(self._node_frames, self._node_dots, self._node_labels)):
            is_done = (
                (self._state == "complete" and idx <= self._completed_through)
                or (self._state not in ("idle", "complete") and idx < self._stage_idx)
            )
            is_current = self._state == "running" and idx == self._stage_idx
            is_err = self._state == "failed" and idx == self._stage_idx
            is_cancel = self._state == "cancelled" and idx == self._stage_idx

            if is_done:
                frame_bg = "rgba(16, 185, 129, 34)"
                frame_bd = "rgba(52, 211, 153, 145)"
                dot_bg = "#10b981"
                dot_fg = "#06281e"
                dot_txt = "✓"
                txt_col = "#d1fae5"
            elif is_current:
                alpha_bg = int(42 + 44 * pulse)
                alpha_bd = int(150 + 95 * pulse)
                frame_bg = f"rgba({a.red()}, {a.green()}, {a.blue()}, {alpha_bg})"
                frame_bd = f"rgba({a2.red()}, {a2.green()}, {a2.blue()}, {alpha_bd})"
                dot_bg = a2.name()
                dot_fg = "#09101d"
                dot_txt = str(idx + 1)
                txt_col = "#ffffff"
            elif is_err:
                frame_bg = "rgba(220, 38, 38, 42)"
                frame_bd = "rgba(248, 113, 113, 175)"
                dot_bg = "#ef4444"
                dot_fg = "#ffffff"
                dot_txt = "!"
                txt_col = "#fee2e2"
            elif is_cancel:
                frame_bg = "rgba(245, 158, 11, 34)"
                frame_bd = "rgba(251, 191, 36, 140)"
                dot_bg = "#f59e0b"
                dot_fg = "#1c1304"
                dot_txt = "–"
                txt_col = "#fef3c7"
            else:
                frame_bg = "rgba(255, 255, 255, 8)"
                frame_bd = "rgba(255, 255, 255, 22)"
                dot_bg = "rgba(255, 255, 255, 20)"
                dot_fg = "#8ba0c0"
                dot_txt = str(idx + 1)
                txt_col = "#8396b5"

            frame.setStyleSheet(
                f"QFrame {{ background: {frame_bg}; border: 1px solid {frame_bd}; border-radius: 10px; }}"
            )
            dot.setText(dot_txt)
            dot.setStyleSheet(
                f"background: {dot_bg}; color: {dot_fg}; border: none; border-radius: 10px;"
                "font-size: 10px; font-weight: 800;"
            )
            lbl.setStyleSheet(f"color: {txt_col}; border: none; background: transparent; font-size: 11px; font-weight: 700;")

    def hideEvent(self, event: Any) -> None:
        self._stop_pulse()
        super().hideEvent(event)

    def closeEvent(self, event: Any) -> None:
        self._stop_pulse()
        super().closeEvent(event)


StagedProgressWidget = SixStageProgressBar


class _PS5ProbeWorker(QThread):
    probed = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(
        self,
        cfg: PS5ConnectionConfig,
        probe_fn: Callable[[PS5ConnectionConfig], list[str]],
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._probe_fn = probe_fn

    def run(self) -> None:
        try:
            roots = list(self._probe_fn(self._cfg))
            self.probed.emit(roots)
        except Exception as exc:
            self.failed.emit(str(exc))


class PS5ConnectionDialog(QDialog):
    """Global PS5 FTP connection & storage-drive settings dialog."""

    config_saved = pyqtSignal(object)

    def __init__(
        self,
        *,
        probe_fn: Callable[[PS5ConnectionConfig], list[str]] | None = None,
        config: PS5ConnectionConfig | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._probe_fn = probe_fn or probe_ps5_connection
        self._probe_worker: _PS5ProbeWorker | None = None
        self._probing = False
        self.setWindowTitle("PS5 FTP Connection")
        self.setMinimumWidth(460)
        self.setStyleSheet(
            """
            QDialog {
                background: #0b1120;
                color: #eaf0ff;
            }
            QLabel {
                color: #c8d6ee;
                font-size: 12px;
            }
            QLineEdit, QSpinBox, QComboBox {
                background: rgba(18, 26, 44, 240);
                color: #f4f8ff;
                border: 1px solid rgba(255, 255, 255, 42);
                border-radius: 8px;
                padding: 6px 10px;
                font-size: 12px;
            }
            QLineEdit:focus, QSpinBox:focus, QComboBox:focus {
                border-color: #3b82f6;
            }
            QPushButton {
                background: rgba(24, 34, 56, 225);
                color: #e4edff;
                border: 1px solid rgba(255, 255, 255, 42);
                border-radius: 9px;
                padding: 7px 14px;
                font-size: 12px;
                font-weight: 700;
            }
            QPushButton:hover {
                background: rgba(38, 54, 88, 240);
                border-color: #f5c542;
            }
            """
        )

        prefs = get_ps5_prefs()
        initial_host = config.host if config is not None else str(prefs.get("ps5_ip", ""))
        initial_port = config.port if config is not None else int(prefs.get("ps5_port", 2121))
        initial_storage = normalize_ps5_storage(
            config.storage_root if config is not None else prefs.get("ps5_storage")
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        hdr = QLabel("Connect to PlayStation 5 (etaHEN / ftpsrv)", self)
        hdr.setStyleSheet("color: #ffffff; font-size: 14px; font-weight: 800;")
        root.addWidget(hdr)

        grid = QGridLayout()
        grid.setSpacing(10)

        grid.addWidget(QLabel("PS5 IP / Host:", self), 0, 0)
        self.host_input = QLineEdit(initial_host, self)
        self.host_input.setPlaceholderText("e.g. 192.168.1.50")
        grid.addWidget(self.host_input, 0, 1)

        grid.addWidget(QLabel("FTP Port:", self), 1, 0)
        self.port_input = QSpinBox(self)
        self.port_input.setRange(1, 65535)
        self.port_input.setValue(initial_port if 1 <= initial_port <= 65535 else 2121)
        grid.addWidget(self.port_input, 1, 1)

        grid.addWidget(QLabel("Storage Drive:", self), 2, 0)
        self.storage_combo = QComboBox(self)
        for root_path in SUPPORTED_STORAGE_ROOTS:
            label = STORAGE_ROOT_LABELS.get(root_path, root_path)
            if root_path == DEFAULT_STORAGE_ROOT:
                label = f"{label} — Default"
            self.storage_combo.addItem(label, root_path)
        self.select_storage_root(initial_storage)
        grid.addWidget(self.storage_combo, 2, 1)

        root.addLayout(grid)

        self.test_btn = QPushButton("Test Connection && Detect Drives", self)
        self.test_btn.clicked.connect(self.test_connection)
        root.addWidget(self.test_btn)

        self.status_label = QLabel("Not tested yet.", self)
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: #9bb0cf; font-size: 11.5px;")
        root.addWidget(self.status_label)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.cancel_btn = QPushButton("Cancel", self)
        self.cancel_btn.clicked.connect(self.reject)
        self.save_btn = QPushButton("Save", self)
        self.save_btn.setStyleSheet(
            "QPushButton { background: #1d5cff; color: #ffffff; border-color: rgba(255,255,255,70); }"
            "QPushButton:hover { background: #2d6eff; }"
        )
        self.save_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.save_btn)
        root.addLayout(btn_row)

    def select_storage_root(self, storage_root: str) -> None:
        norm = normalize_ps5_storage(storage_root)
        idx = self.storage_combo.findData(norm)
        self.storage_combo.setCurrentIndex(idx if idx >= 0 else 0)

    def connection_config(self) -> PS5ConnectionConfig:
        raw_storage = self.storage_combo.currentData()
        if not raw_storage:
            raw_storage = self.storage_combo.currentText()
        return PS5ConnectionConfig(
            host=self.host_input.text().strip(),
            port=int(self.port_input.value()),
            storage_root=normalize_ps5_storage(str(raw_storage)),
        )

    def is_probing(self) -> bool:
        return self._probing or (self._probe_worker is not None and self._probe_worker.isRunning())

    def test_connection(self) -> None:
        if self.is_probing():
            return
        cfg = self.connection_config()
        if not cfg.host:
            self.status_label.setText("Enter your PS5 IP address first.")
            return
        self._probing = True
        self.test_btn.setEnabled(False)
        self.status_label.setText(f"Probing {cfg.host}:{cfg.port} (PASV)...")
        worker = _PS5ProbeWorker(cfg, self._probe_fn, self)
        self._probe_worker = worker
        worker.probed.connect(self._on_probe_ok)
        worker.failed.connect(self._on_probe_fail)
        worker.start()

    def _on_probe_ok(self, roots: list[str]) -> None:
        self._probing = False
        self.test_btn.setEnabled(True)
        if roots:
            self.status_label.setText("Connected — detected storage: " + ", ".join(roots))
        else:
            self.status_label.setText("Connected, but no standard storage mounts were detected.")

    def _on_probe_fail(self, err: str) -> None:
        self._probing = False
        self.test_btn.setEnabled(True)
        self.status_label.setText(f"Connection failed: {err}")

    def accept(self) -> None:
        cfg = self.connection_config()
        set_ps5_prefs(ip=cfg.host, port=cfg.port, storage=cfg.storage_root)
        self.config_saved.emit(cfg)
        self.shutdown()
        super().accept()

    def reject(self) -> None:
        self.shutdown()
        super().reject()

    def shutdown(self, timeout_ms: int = 400) -> None:
        w = self._probe_worker
        if w is not None and w.isRunning():
            w.requestInterruption()
            if not w.wait(timeout_ms):
                for sig_name in ("probed", "failed", "finished"):
                    sig = getattr(w, sig_name, None)
                    if sig is not None:
                        try:
                            sig.disconnect()
                        except TypeError:
                            pass
                w.setParent(None)
                _DETACHED_DIALOG_THREADS.add(w)
                w.finished.connect(lambda t=w: _DETACHED_DIALOG_THREADS.discard(t))
        self._probe_worker = None
        self._probing = False

    def closeEvent(self, event: Any) -> None:
        self.shutdown()
        super().closeEvent(event)
