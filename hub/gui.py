# ps5-recomp-windows — Premium 3D-Tilt Cover-Flow Carousel & Grid Hub GUI (Pure PyQt6).
# SPDX-License-Identifier: GPL-3.0-or-later
"""Cloudiny PS5RecompHub — 3D perspective carousel & grid launcher for PS5 Builder AppImages."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Any

from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
    QTransform,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from hub import (
    APP_NAME,
    APP_TITLE,
    CODEBERG_API_BASE,
    CODEBERG_BASE_URL,
    CODEBERG_PROFILE_URL,
    DISTRO,
    GITHUB_PROFILE_URL,
    HUB_URL,
    SUPPORT_URL,
    __version__,
    active_profile_url,
    active_repo_url,
    data_home,
    get_fallback_mirror,
    hub_root,
    mark_mirror_source,
)
from hub.ambient_audio import HubAudioController
from hub.diagnostics import run_environment_doctor
from hub.i18n import get_language, set_language, t
from hub.catalog import (
    PortEntry,
    acknowledge_community_port,
    cached_appimage_for,
    cached_repo_stars,
    download_appimage,
    fetch_repo_stars,
    fetch_youtube_thumb,
    filter_ports,
    get_custom_cover,
    get_start_fullscreen,
    is_community_port_acknowledged,
    load_catalog,
    load_prefs,
    resolve_latest_appimage,
    save_prefs,
    set_custom_cover,
    youtube_thumb_cache_path,
)
from hub.console_ui import PS5ConnectionDialog
from hub.game_workspace import GameWorkspaceWidget
from hub.ps5_ftp import (
    PS5ConnectionConfig,
    load_ps5_config,
    probe_ps5_connection,
    probe_ps5_free_space,
    probe_ps5_installed_titles,
    probe_ps5_installed_versions,
    save_ps5_config,
    storage_bar_color,
)
from hub.updater import (
    HubUpdateInfo,
    apply_linux_appimage_update,
    apply_windows_core_update,
    check_for_hub_update,
    classify_release_update_mode,
    download_verified_asset,
    extract_tag_from_appimage_name,
    is_newer_version,
    relaunch_hub,
    strip_support_from_notes,
)
from hub.wsl_runtime import (
    RuntimeStatus,
    ensure_linux_ps5_kit,
    ensure_shared_sdk,
    ensure_universal_distro,
    extract_appimage_windows,
    linux_ps5_kit_dir,
    probe_runtime_status,
)

STRINGS: dict[str, str] = {
    "eyebrow": "PLAYSTATION 5 STATIC RECOMPILATIONS",
    "headline": "Choose Your Port",
    "search_placeholder": "Search by Title ID or game (e.g. PPSA99206, Fire Emblem, Zelda)...",
    "local_appimage": "+ Local .AppImage",
    "view_carousel": "3D Carousel",
    "view_grid": "Grid View",
    "launch": "Open →",
    "launching": "Preparing...",
    "release_soon": "Release Soon",
    "playable": "PLAYABLE ON PS5",
    "wip": "WIP · PS5",
    "cached": "Cached",
    "online": "GitHub Release",
    "pick_cover_tip": "Pick local cover art (right-click to reset)",
    "nav_hint": "← → Navigate  ·  Enter Launch  ·  Scroll Wheel  ·  G Toggle View",
    "wsl_ready": "WSL2 + ps5-kit ready",
    "wsl_pending": "WSL2 ready · One-time setup on launch",
    "wsl_missing": "WSL2 not detected",
    "linux_ready": "Linux + ps5-kit ready",
    "linux_install_sdk": "Linux · Install ps5-kit",
    "footer_ready": "Universal hub for PS5 Static Recompilations.",
    "no_matches": "No ports match your search.",
    "prepare_wsl_title": "Prepare Shared WSL2 Runtime",
    "prepare_wsl_msg": "This imports the offline PS5RecompHub-v2 runtime and unpacks shared ps5-kit-v1 once. Continue?",
    "prepare_linux_sdk_title": "Install Shared ps5-kit-v1",
    "prepare_linux_sdk_msg": "Download and verify shared ps5-kit-v1 (~263 MB) into ~/ps5-kit? Continue?",
    "error_title": "Could Not Launch Builder",
}


def _color(hex_str: str, fallback: str = "#1a75ff") -> QColor:
    c = QColor(hex_str)
    return c if c.isValid() else QColor(fallback)


def _blend(a: QColor, b: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
        int(a.alpha() + (b.alpha() - a.alpha()) * t),
    )


_KNOWN_MONOGRAMS: dict[str, str] = {
    "fefw": "FEFW",
    "xc3n2": "XC3",
    "bayo2": "B2",
    "bayo3": "B3",
    "eow": "EOW",
    "hwai": "HWAI",
    "orbitals": "ORB",
    "dkb": "DKB",
    "totk": "TOTK",
}


def _monogram(port: PortEntry) -> str:
    if port.id.lower() in _KNOWN_MONOGRAMS:
        return _KNOWN_MONOGRAMS[port.id.lower()]
    skip = {"the", "of", "and", "in", "to", "a", "an", "for", "edition"}
    words = [w for w in port.name.replace(":", " ").replace("-", " ").split() if w.lower() not in skip]
    if not words:
        return "PS5"
    if len(words) == 1:
        return words[0][:3].upper()
    return "".join(w[0].upper() for w in words[:4])


_DETACHED_BG_THREADS: set[QThread] = set()


class CatalogLoaderThread(QThread):
    loaded = pyqtSignal(list, bool)

    def run(self) -> None:
        entries, is_live = load_catalog(prefer_live=True, timeout=5.0)
        self.loaded.emit(entries, is_live)


class StatusProbeThread(QThread):
    probed = pyqtSignal(object)

    def run(self) -> None:
        self.probed.emit(probe_runtime_status())


class StarsLoaderThread(QThread):
    loaded = pyqtSignal(dict)

    def run(self) -> None:
        try:
            self.loaded.emit(fetch_repo_stars(timeout=6.0))
        except Exception:
            self.loaded.emit({})


class ThumbsLoaderThread(QThread):
    thumb_ready = pyqtSignal(str, object)

    def __init__(self, ports: list[PortEntry], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ports = list(ports)

    def run(self) -> None:
        for port in self._ports:
            if self.isInterruptionRequested():
                return
            if not port.youtube_id:
                continue
            try:
                path = fetch_youtube_thumb(port.youtube_id, timeout=6.0)
                if path is not None:
                    self.thumb_ready.emit(port.id, path)
            except Exception:
                continue


class UpdateCheckThread(QThread):
    found = pyqtSignal(object)

    def run(self) -> None:
        try:
            self.found.emit(check_for_hub_update())
        except Exception:
            self.found.emit(None)


def _fetch_latest_release_via_atom(repo: str, timeout: float = 5.0) -> tuple[str, str, str] | None:
    """Zero-rate-limit fallback using GitHub's public ``releases.atom`` feed."""
    import html as _html
    import re as _re
    import urllib.request as _ureq
    import xml.etree.ElementTree as _ET
    from hub import urlopen_tls

    url = f"https://github.com/{repo}/releases.atom"
    req = _ureq.Request(url, headers={"User-Agent": f"{APP_NAME}/{__version__}"})
    with urlopen_tls(req, timeout=timeout) as resp:
        xml_text = resp.read().decode("utf-8", errors="ignore")
    root = _ET.fromstring(xml_text)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    entry = root.find("a:entry", ns)
    if entry is None:
        return None
    link_el = entry.find("a:link", ns)
    html_url = link_el.attrib.get("href", "") if link_el is not None else ""
    latest_tag = html_url.rstrip("/").split("/")[-1].strip()
    if not latest_tag:
        return None
    raw_html = entry.findtext("a:content", "", ns) or ""
    # Convert HTML release body to clean plain/markdown lines for classifier & What's New dialog
    txt = _re.sub(r"(?i)<br\s*/?>", "\n", raw_html)
    txt = _re.sub(r"(?i)</(?:p|div|li|h[1-6]|ul|ol|blockquote)>", "\n", txt)
    txt = _re.sub(r"(?i)<li[^>]*>", "- ", txt)
    txt = _re.sub(r"(?i)<h[1-6][^>]*>", "### ", txt)
    txt = _re.sub(r"<[^>]+>", "", txt)
    txt = _html.unescape(txt)
    return latest_tag, txt, html_url


class PortUpdatesProbeThread(QThread):
    """Silently check GitHub Releases (with Atom zero-rate-limit fallback & 15m cache)."""

    probed = pyqtSignal(dict)

    def __init__(self, ports: list[PortEntry], parent: Any = None, *, force: bool = False) -> None:
        super().__init__(parent)
        self._ports = list(ports)
        self._force = force

    def run(self) -> None:
        import json as _json
        import time as _time
        import urllib.request as _ureq
        from hub import urlopen_tls

        prefs = load_prefs()
        cached_map = prefs.get("port_updates_cache") if isinstance(prefs.get("port_updates_cache"), dict) else {}
        cached_ts = float(prefs.get("port_updates_cache_ts") or 0.0)
        now = _time.time()
        # Use cached GitHub release metadata for 2 minutes unless forced (releases.atom has no 60/hr limit).
        if not self._force and cached_map and (now - cached_ts) < 120.0:
            refreshed: dict[str, dict[str, str]] = {}
            for port in self._ports:
                item = cached_map.get(port.id)
                if not isinstance(item, dict) or not item.get("tag"):
                    continue
                latest_tag = str(item["tag"])
                cached = cached_appimage_for(port.id)
                cached_tag = cached[0] if cached else None
                cached_ver = extract_tag_from_appimage_name(cached_tag or "") or cached_tag
                is_new = bool(cached_ver and is_newer_version(latest_tag, cached_ver))
                refreshed[port.id] = {**item, "cached_tag": cached_tag or "", "is_newer": "1" if is_new else "0"}
            if refreshed:
                self.probed.emit(refreshed)
                return

        results: dict[str, dict[str, str]] = {}
        api_rate_limited = False
        github_unreachable = False
        used_codeberg = False
        used_github = False
        for port in self._ports:
            repo = (port.repo or "").strip()
            if not repo or port.release_soon:
                continue
            latest_tag = ""
            notes = ""
            html_url = ""
            from_cb = False
            if not github_unreachable and not api_rate_limited:
                try:
                    url = f"https://api.github.com/repos/{repo}/releases/latest"
                    req = _ureq.Request(url, headers={"User-Agent": f"{APP_NAME}/{__version__}", "Accept": "application/json"})
                    with urlopen_tls(req, timeout=5.0) as resp:
                        data = _json.loads(resp.read().decode("utf-8"))
                    latest_tag = str(data.get("tag_name") or "").strip()
                    notes = str(data.get("body") or "")
                    html_url = str(data.get("html_url") or "")
                except Exception as exc:
                    if "403" in str(exc) or "429" in str(exc):
                        api_rate_limited = True
            if not latest_tag and not github_unreachable:
                try:
                    atom_res = _fetch_latest_release_via_atom(repo, timeout=5.0)
                    if atom_res is not None:
                        latest_tag, notes, html_url = atom_res
                except Exception:
                    github_unreachable = True
            if not latest_tag:
                cb_repo = (
                    (port.fallback_repo or "").strip()
                    if port.is_community
                    else repo
                )
                if not cb_repo:
                    continue
                try:
                    cb_url = f"{CODEBERG_API_BASE}/repos/{cb_repo}/releases/latest"
                    cb_req = _ureq.Request(cb_url, headers={"User-Agent": f"{APP_NAME}/{__version__}", "Accept": "application/json"})
                    with urlopen_tls(cb_req, timeout=5.0) as resp:
                        cb_data = _json.loads(resp.read().decode("utf-8"))
                    latest_tag = str(cb_data.get("tag_name") or "").strip()
                    notes = str(cb_data.get("body") or "")
                    html_url = str(cb_data.get("html_url") or f"{CODEBERG_BASE_URL}/{cb_repo}/releases/tag/{latest_tag}")
                    if latest_tag:
                        from_cb = True
                except Exception:
                    continue
            if not latest_tag:
                continue
            if from_cb:
                used_codeberg = True
            else:
                used_github = True
            cached = cached_appimage_for(port.id)
            cached_tag = cached[0] if cached else None
            cached_ver = extract_tag_from_appimage_name(cached_tag or "") or cached_tag
            is_new = bool(cached_ver and is_newer_version(latest_tag, cached_ver))
            results[port.id] = {
                "tag": latest_tag,
                "cached_tag": cached_tag or "",
                "mode": classify_release_update_mode(notes),
                "notes": strip_support_from_notes(notes),
                "url": html_url,
                "is_newer": "1" if is_new else "0",
            }
        if used_codeberg:
            mark_mirror_source("port_updates", "Codeberg")
        elif used_github:
            mark_mirror_source("port_updates", None)
        if results:
            try:
                save_prefs(port_updates_cache=results, port_updates_cache_ts=now)
            except Exception:
                pass
        self.probed.emit(results)


class PS5ProbeThread(QThread):
    probed = pyqtSignal(object, list, str)
    space_probed = pyqtSignal(object, object, object)
    versions_probed = pyqtSignal(object, dict)
    titles_probed = pyqtSignal(object, dict)

    def __init__(self, cfg: PS5ConnectionConfig, parent: Any = None, *, title_ids: list[str] | None = None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._title_ids = list(title_ids or [])

    def run(self) -> None:
        try:
            roots = list(probe_ps5_connection(self._cfg))
            self.probed.emit(self._cfg, roots, "")
            try:
                free_b, total_b = probe_ps5_free_space(self._cfg)
                self.space_probed.emit(self._cfg, free_b, total_b)
            except Exception:
                self.space_probed.emit(self._cfg, None, None)
            if self._title_ids:
                try:
                    titles = probe_ps5_installed_titles(self._cfg, self._title_ids)
                    vers = {tid: info["version"] for tid, info in titles.items()}
                    self.titles_probed.emit(self._cfg, titles)
                    self.versions_probed.emit(self._cfg, vers)
                except Exception:
                    self.titles_probed.emit(self._cfg, {})
                    self.versions_probed.emit(self._cfg, {})
        except Exception as exc:
            self.probed.emit(self._cfg, [], str(exc))
            self.space_probed.emit(self._cfg, None, None)
            self.titles_probed.emit(self._cfg, {})
            self.versions_probed.emit(self._cfg, {})


class HubUpdateWorker(QThread):
    progress = pyqtSignal(int, str)
    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, info: HubUpdateInfo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.info = info

    def run(self) -> None:
        try:
            if not self.info.asset_url or not self.info.sha256_url or not self.info.asset_name:
                raise RuntimeError("Missing verified update asset metadata.")
            updates_root = data_home() / "updates"
            updates_resolved = updates_root.resolve()
            dest = updates_root / self.info.asset_name
            dest_resolved = dest.resolve()
            if (
                not dest_resolved.is_relative_to(updates_resolved)
                or dest_resolved.parent != updates_resolved
            ):
                raise RuntimeError(f"Unsafe update asset filename: {self.info.asset_name!r}")
            downloaded = download_verified_asset(
                self.info.asset_url,
                self.info.sha256_url,
                dest,
                progress_cb=lambda p, m: self.progress.emit(int(p * 0.9), m),
            )
            if self.info.update_kind == "linux_appimage":
                appimage_raw = os.environ.get("APPIMAGE", "").strip()
                if not appimage_raw:
                    raise RuntimeError("APPIMAGE environment variable is not set.")
                self.progress.emit(94, f"Applying {self.info.asset_name}...")
                apply_linux_appimage_update(downloaded, Path(appimage_raw))
            elif self.info.update_kind == "windows_core_zip":
                self.progress.emit(94, f"Applying {self.info.asset_name}...")
                apply_windows_core_update(downloaded, hub_root())
            else:
                raise RuntimeError(f"Unsupported update kind: {self.info.update_kind}")
            self.progress.emit(100, f"Updated to v{self.info.latest_version}. Restarting...")
            self.finished_ok.emit(self.info)
        except Exception as exc:
            self.failed.emit(str(exc))


class PrepareRuntimeWorker(QThread):
    progress = pyqtSignal(int, str)
    finished_ok = pyqtSignal(str)
    failed = pyqtSignal(str)

    def run(self) -> None:
        try:
            if sys.platform == "win32":
                ensure_universal_distro(lambda p, m: self.progress.emit(p, m))
                ensure_shared_sdk(lambda p, m: self.progress.emit(p, m))
                self.progress.emit(100, f"{DISTRO} + ps5-kit-v1 ready.")
                self.finished_ok.emit(f"{DISTRO} + ps5-kit-v1 ready!")
            else:
                kit = ensure_linux_ps5_kit(lambda p, m: self.progress.emit(p, m))
                self.finished_ok.emit(f"Shared ps5-kit-v1 ready at {kit}")
        except Exception as exc:
            self.failed.emit(str(exc))


class LaunchPortWorker(QThread):
    progress = pyqtSignal(int, str)
    ready_to_spawn = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(
        self,
        port: PortEntry | None,
        local_appimage: Path | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.port = port
        self.local_appimage = local_appimage

    def run(self) -> None:
        try:
            appimage_path: Path | None = self.local_appimage
            tag_label = "local"

            if appimage_path is None:
                assert self.port is not None
                if not self.port.repo:
                    raise RuntimeError(
                        f"{self.port.name} ({self.port.title_id}) has no public release repository yet."
                    )
                cached = cached_appimage_for(self.port.id)
                self.progress.emit(6, f"Checking latest release for {self.port.repo}...")
                try:
                    asset = resolve_latest_appimage(
                        self.port.repo,
                        fallback_repo=(self.port.fallback_repo or None),
                        timeout=10.0,
                    )
                    tag_label = asset.tag
                    appimage_path = download_appimage(
                        self.port.id,
                        asset,
                        progress_cb=lambda p, m: self.progress.emit(int(8 + p * 0.42), m),
                    )
                except Exception as net_exc:
                    if cached is not None:
                        tag_label, appimage_path = cached
                        self.progress.emit(50, f"Offline fallback: using cached {appimage_path.name} ({tag_label})")
                    else:
                        raise RuntimeError(
                            f"Could not fetch latest .AppImage from GitHub or Codeberg for {self.port.repo}: {net_exc}"
                        ) from net_exc

            assert appimage_path is not None
            if sys.platform == "win32":
                extracted = extract_appimage_windows(
                    appimage_path,
                    progress=lambda p, m: self.progress.emit(max(52, p), m),
                )
                self.progress.emit(100, f"Launching {extracted.slug} builder...")
                self.ready_to_spawn.emit(
                    {
                        "mode": "windows_bridge",
                        "win_root": str(extracted.windows_project_root),
                        "linux_root": extracted.linux_project_root,
                        "appimage": str(appimage_path),
                        "tag": tag_label,
                    }
                )
            else:
                kit_dir = linux_ps5_kit_dir()
                if not (kit_dir / "tools" / "bin" / "clang").is_file():
                    self.progress.emit(52, "Installing shared ps5-kit-v1...")
                    kit_dir = ensure_linux_ps5_kit(
                        progress=lambda p, m: self.progress.emit(
                            max(52, min(96, 52 + int(p * 0.44))), m
                        )
                    )
                os.chmod(appimage_path, appimage_path.stat().st_mode | 0o111)
                self.progress.emit(100, f"Launching {appimage_path.name}...")
                self.ready_to_spawn.emit(
                    {
                        "mode": "linux_direct",
                        "appimage": str(appimage_path),
                        "tag": tag_label,
                        "ps5_kit": str(kit_dir),
                    }
                )
        except Exception as exc:
            self.failed.emit(str(exc))


class TiltCardWidget(QWidget):
    """3D-tilt 2:3 Collector's Steelbook Card with 2-layer HiDPI cache, parallax, glare & sheen."""

    clicked = pyqtSignal(object)
    launch_requested = pyqtSignal(object)
    video_requested = pyqtSignal(object)
    cover_changed = pyqtSignal(str)

    MAX_TILT_DEG = 12.0

    def __init__(
        self,
        port: PortEntry,
        *,
        lang: str = "en",
        compact: bool = False,
        grid_mode: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.port = port
        self.lang = "en"
        self.compact = compact
        self.grid_mode = grid_mode
        self._focused = True
        self._base_yaw = 0.0
        self._hover_yaw = 0.0
        self._hover_pitch = 0.0
        self._cur_yaw = 0.0
        self._cur_pitch = 0.0
        self._cur_scale = 1.0
        self._tgt_scale = 1.0
        self._glare_alpha = 0.0
        self._tgt_glare_alpha = 0.0
        self._sheen_pos = -0.5
        self._sheen_active = False
        self._mouse_nx = 0.0
        self._mouse_ny = 0.0
        self._hovered = False
        self._sliding = False
        self._busy_pct: int | None = None
        self._busy_text = ""
        self._cached_tag: str | None = None
        self._update_tag: str | None = None
        self._latest_tag: str | None = None
        self._ps5_version: str | None = None
        self._ps5_install_mode: str | None = None
        self._update_mode: str = "unknown"
        self._star_count: int | None = None
        self._cover_pixmap: QPixmap | None = None
        self._video_thumb_pixmap: QPixmap | None = None
        self._art_cache: QPixmap | None = None
        self._art_cache_key: tuple[Any, ...] | None = None
        self._fg_cache: QPixmap | None = None
        self._fg_cache_key: tuple[Any, ...] | None = None
        self._glare_sprite: QPixmap | None = None
        self._cover_btn_rect = QRectF()
        self._video_tile_local_rect = QRectF()
        self._video_tile_rect = QRectF()
        self._cta_local_rect = QRectF()
        self._cta_btn_rect = QRectF()
        self._cta_hovered = False
        self._cover_hovered = False
        self._press_pos: QPointF | None = None
        self._drag_swiped = False
        self._last_tf = QTransform()
        self._last_par = QPointF(0.0, 0.0)

        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        if compact:
            self.setFixedSize(300, 440)
        else:
            self.setFixedSize(420, 620)

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(24)
        self._anim_timer.timeout.connect(self._on_anim_tick)

        self.refresh_cached_state()
        self._reload_cover()

    def glow_pad(self) -> float:
        h = float(self.height())
        if self.grid_mode:
            return max(24.0, min(32.0, h * 0.06))
        if self.compact:
            return max(46.0, min(68.0, h * 0.115))
        return max(66.0, h * 0.135)

    def _card_rect(self) -> QRectF:
        pad = self.glow_pad()
        return QRectF(
            pad,
            pad,
            max(80.0, float(self.width()) - 2.0 * pad),
            max(120.0, float(self.height()) - 2.0 * pad),
        )

    def _to_card_base_pos(self, widget_pos: QPointF) -> QPointF:
        inv, invertible = self._last_tf.inverted()
        if invertible:
            return inv.map(widget_pos)
        return widget_pos

    def _to_card_fg_pos(self, widget_pos: QPointF) -> QPointF:
        return self._to_card_base_pos(widget_pos) - self._last_par

    def _ensure_anim(self) -> None:
        if not self._anim_timer.isActive():
            self._anim_timer.start()

    def trigger_sheen(self) -> None:
        self._sheen_pos = -0.45
        self._sheen_active = True
        self._ensure_anim()

    def refresh_cached_state(self) -> None:
        cached = cached_appimage_for(self.port.id)
        new_tag = cached[0] if cached else None
        if new_tag != self._cached_tag:
            self._cached_tag = new_tag
            self._fg_cache = None
            self.update()

    def set_update_info(
        self,
        tag: str | None,
        mode: str = "unknown",
        *,
        latest_tag: str | None = None,
        ps5_version: str | None = None,
        ps5_install_mode: str | None = None,
    ) -> None:
        if (
            tag != self._update_tag
            or mode != self._update_mode
            or latest_tag != self._latest_tag
            or ps5_version != self._ps5_version
            or ps5_install_mode != self._ps5_install_mode
        ):
            self._update_tag = tag
            self._update_mode = mode
            self._latest_tag = latest_tag
            self._ps5_version = ps5_version
            self._ps5_install_mode = ps5_install_mode
            self._fg_cache = None
            self.update()

    def set_star_count(self, stars: int | None) -> None:
        if stars != self._star_count:
            self._star_count = stars
            self._fg_cache = None
            self.update()

    def set_video_thumb(self, path: Path | None) -> None:
        pm: QPixmap | None = None
        if path is not None and path.is_file():
            loaded = QPixmap(str(path))
            if not loaded.isNull():
                pm = loaded
        self._video_thumb_pixmap = pm
        self._art_cache = None
        self._fg_cache = None
        self.update()

    def _reload_cover(self) -> None:
        p = get_custom_cover(self.port.id)
        if p is not None:
            pm = QPixmap(str(p))
            self._cover_pixmap = pm if not pm.isNull() else None
        else:
            self._cover_pixmap = None
        self._art_cache = None
        self._fg_cache = None
        self.update()

    def reload_cover(self) -> None:
        """Reload custom cover art from prefs and invalidate paint caches."""
        self._reload_cover()

    def _pick_custom_cover(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Custom Cover Art",
            str(Path.home()),
            "Images (*.png *.jpg *.jpeg *.webp)",
        )
        if path:
            set_custom_cover(self.port.id, Path(path))
            self._reload_cover()
            self.cover_changed.emit(self.port.id)

    def _reset_custom_cover(self) -> None:
        set_custom_cover(self.port.id, None)
        self._reload_cover()
        self.cover_changed.emit(self.port.id)

    def set_lang(self, lang: str) -> None:
        self.lang = "en"
        self._fg_cache = None
        self.update()

    def set_carousel_pose(self, *, focused: bool, base_yaw: float, size: QSize) -> None:
        was_focused = self._focused
        self._focused = focused
        self._base_yaw = base_yaw
        if self.size() != size:
            self.setFixedSize(size)
        if not focused:
            self._hover_yaw = 0.0
            self._hover_pitch = 0.0
            self._tgt_glare_alpha = 0.0
            self._tgt_scale = 0.98 if self._hovered else 1.0
        else:
            self._tgt_scale = 1.02 if self._hovered else 1.0
            if not was_focused:
                self.trigger_sheen()
        if was_focused != focused:
            self._fg_cache = None
        self._ensure_anim()
        self.update()

    def set_busy(self, pct: int | None, text: str = "") -> None:
        self._busy_pct = pct
        self._busy_text = text
        self.update()

    def _on_anim_tick(self) -> None:
        if not self.tick_animation():
            self._anim_timer.stop()

    def tick_animation(self) -> bool:
        target_yaw = self._base_yaw + (self._hover_yaw if (self._focused or self.compact) else 0.0)
        target_pitch = self._hover_pitch if (self._focused or self.compact) else 0.0
        lerp = 0.48 if self._hovered else 0.18
        self._cur_yaw += (target_yaw - self._cur_yaw) * lerp
        self._cur_pitch += (target_pitch - self._cur_pitch) * lerp
        self._cur_scale += (self._tgt_scale - self._cur_scale) * 0.30
        self._glare_alpha += (self._tgt_glare_alpha - self._glare_alpha) * (0.38 if self._hovered else 0.16)

        if self._sheen_active:
            self._sheen_pos += 0.065
            if self._sheen_pos >= 1.55:
                self._sheen_active = False

        settled = (
            abs(target_yaw - self._cur_yaw) < 0.05
            and abs(target_pitch - self._cur_pitch) < 0.05
            and abs(self._tgt_scale - self._cur_scale) < 0.002
            and abs(self._tgt_glare_alpha - self._glare_alpha) < 0.005
            and not self._sheen_active
        )
        if settled:
            self._cur_yaw = target_yaw
            self._cur_pitch = target_pitch
            self._cur_scale = self._tgt_scale
            self._glare_alpha = self._tgt_glare_alpha
            self.update()
            return False
        self.update()
        return True

    def enterEvent(self, event) -> None:
        self._hovered = True
        if self._focused or self.compact:
            self._tgt_glare_alpha = 1.0
            self._tgt_scale = 1.02
            self.trigger_sheen()
        else:
            self._tgt_scale = 0.98
        self._ensure_anim()
        super().enterEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if (event.buttons() & Qt.MouseButton.LeftButton) and self._press_pos is not None:
            dx = pos.x() - self._press_pos.x()
            if abs(dx) > 48.0:
                self._drag_swiped = True
                self._press_pos = None
                stage = self.parentWidget()
                if isinstance(stage, CarouselStage):
                    stage.step(-1 if dx > 0 else 1)
                    return

        r = self._card_rect()
        nx = max(-1.0, min(1.0, (pos.x() - r.center().x()) / max(1.0, r.width() * 0.5)))
        ny = max(-1.0, min(1.0, (pos.y() - r.center().y()) / max(1.0, r.height() * 0.5)))
        self._mouse_nx = nx
        self._mouse_ny = ny
        self._hovered = True
        if self._focused or self.compact:
            self._hover_yaw = nx * self.MAX_TILT_DEG
            self._hover_pitch = -ny * self.MAX_TILT_DEG
            self._tgt_glare_alpha = 1.0
            self._tgt_scale = 1.02
        else:
            self._tgt_scale = 0.98
        self._ensure_anim()

        fg_pos = self._to_card_fg_pos(pos)
        new_cta = self._cta_btn_rect.contains(fg_pos)
        if new_cta != self._cta_hovered:
            self._cta_hovered = new_cta
            self._fg_cache = None
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._hover_yaw = 0.0
        self._hover_pitch = 0.0
        self._tgt_glare_alpha = 0.0
        self._tgt_scale = 1.0
        if self._cta_hovered:
            self._cta_hovered = False
            self._fg_cache = None
        self._cover_hovered = False
        self._ensure_anim()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if event.button() == Qt.MouseButton.LeftButton:
            card_pos = self._to_card_base_pos(pos)
            fg_pos = card_pos - self._last_par
            if not self._card_rect().contains(card_pos):
                self._press_pos = None
                stage = self.parentWidget()
                if isinstance(stage, CarouselStage) and stage._click_card_at(self.mapToParent(pos)):
                    event.accept()
                    return
                super().mousePressEvent(event)
                return
            self._press_pos = pos
            self._drag_swiped = False
            if (self._focused or self.compact) and self._cta_btn_rect.contains(fg_pos):
                self._press_pos = None
                self.launch_requested.emit(self.port)
                return
            if (
                self._focused
                and not self.compact
                and not self._video_tile_rect.isNull()
                and self._video_tile_rect.contains(fg_pos)
            ):
                self._press_pos = None
                self.video_requested.emit(self.port)
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            had_press = self._press_pos is not None
            was_swiped = self._drag_swiped
            self._press_pos = None
            self._drag_swiped = False
            card_pos = self._to_card_base_pos(event.position())
            if had_press and not was_swiped and self._card_rect().contains(card_pos):
                self.clicked.emit(self.port)
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and (self._focused or self.compact):
            self.launch_requested.emit(self.port)
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:
        menu = QMenu(self)
        act_change = menu.addAction("Change cover image...")
        act_reset = menu.addAction("Reset cover image") if self._cover_pixmap is not None else None
        chosen = menu.exec(event.globalPos())
        if chosen is act_change:
            self._pick_custom_cover()
        elif act_reset is not None and chosen is act_reset:
            self._reset_custom_cover()

    def _ensure_art_cache(
        self, card_rect: QRectF, dpr: float, accent: QColor, accent2: QColor
    ) -> QPixmap:
        w = max(80, int(round(card_rect.width())))
        h = max(120, int(round(card_rect.height())))
        key = (
            w,
            h,
            round(dpr, 2),
            self._cover_pixmap is not None,
            self._video_thumb_pixmap is not None,
            self.port.id,
        )
        if self._sliding and self._art_cache is not None:
            return self._art_cache
        if self._art_cache is not None and self._art_cache_key == key:
            return self._art_cache

        pw = max(1, int(round(w * dpr)))
        ph = max(1, int(round(h * dpr)))
        pm = QPixmap(pw, ph)
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)

        pt = QPainter(pm)
        pt.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
            | QPainter.RenderHint.TextAntialiasing
        )
        full = QRectF(0.0, 0.0, float(w), float(h))
        radius = 16.0 if not self.compact else 13.0
        art_clip = QPainterPath()
        art_clip.addRoundedRect(full, radius, radius)
        pt.setClipPath(art_clip)
        pt.fillRect(full, QColor("#070b14"))

        if self._cover_pixmap is not None:
            scaled = self._cover_pixmap.scaled(
                pw,
                ph,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            sx = max(0, (scaled.width() - pw) // 2)
            sy = max(0, (scaled.height() - ph) // 2)
            pt.drawPixmap(full, scaled, QRectF(float(sx), float(sy), float(pw), float(ph)))
            vig = QLinearGradient(0.0, 0.0, 0.0, float(h))
            vig.setColorAt(0.0, QColor(8, 10, 14, 72))
            vig.setColorAt(0.24, QColor(8, 10, 14, 0))
            vig.setColorAt(0.74, QColor(8, 10, 14, 24))
            vig.setColorAt(1.0, QColor(6, 8, 12, 212))
            pt.fillRect(full, vig)
        else:
            base = QLinearGradient(0.0, 0.0, w * 0.4, float(h))
            base.setColorAt(0.0, _blend(QColor("#0c1324"), accent, 0.28))
            base.setColorAt(0.48, QColor("#080d18"))
            base.setColorAt(1.0, _blend(QColor("#060911"), accent2, 0.16))
            pt.fillRect(full, base)

            # Atmospheric darkened hero glow from cached gameplay capture (seamless alpha fade)
            if self._video_thumb_pixmap is not None and not self._video_thumb_pixmap.isNull():
                hero_h = int(round(ph * 0.64))
                hero = self._video_thumb_pixmap.scaled(
                    pw,
                    hero_h,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                hx = max(0, (hero.width() - pw) // 2)
                hy = max(0, (hero.height() - hero_h) // 2)
                masked = QPixmap(pw, hero_h)
                masked.setDevicePixelRatio(dpr)
                masked.fill(Qt.GlobalColor.transparent)
                mp = QPainter(masked)
                mp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                mp.drawPixmap(
                    QRectF(0.0, 0.0, float(w), h * 0.64),
                    hero,
                    QRectF(float(hx), float(hy), float(pw), float(hero_h)),
                )
                mp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
                alpha_mask = QLinearGradient(0.0, 0.0, 0.0, h * 0.64)
                alpha_mask.setColorAt(0.0, QColor(0, 0, 0, 72))
                alpha_mask.setColorAt(0.55, QColor(0, 0, 0, 34))
                alpha_mask.setColorAt(1.0, QColor(0, 0, 0, 0))
                mp.fillRect(QRectF(0.0, 0.0, float(w), h * 0.64), alpha_mask)
                mp.end()
                pt.drawPixmap(QPointF(0.0, 0.0), masked)

            # Soft upper-center accent radial bloom
            halo = QRadialGradient(QPointF(w * 0.50, h * 0.34), max(w, h) * 0.56)
            c_acc = QColor(accent)
            c_acc.setAlpha(72)
            c_acc2 = QColor(accent2)
            c_acc2.setAlpha(26)
            halo.setColorAt(0.0, c_acc)
            halo.setColorAt(0.50, c_acc2)
            halo.setColorAt(1.0, QColor(0, 0, 0, 0))
            pt.fillRect(full, halo)

            # Subtle architectural inner hairline frame
            frame_c = QColor(accent)
            frame_c.setAlpha(52)
            pt.setPen(QPen(frame_c, 1.0))
            pt.setBrush(Qt.BrushStyle.NoBrush)
            pt.drawRoundedRect(QRectF(14.0, 14.0, w - 28.0, h - 28.0), 12.0, 12.0)

            # Minimal fine diamond accent
            cx_d = w * 0.50
            cy_d = h * (0.20 if (self._video_thumb_pixmap is not None and not self.compact) else 0.29)
            line_c = QColor(accent2)
            line_c.setAlpha(74)
            pt.setPen(QPen(line_c, 1.0))
            pt.drawLine(QPointF(cx_d - 44.0, cy_d), QPointF(cx_d - 10.0, cy_d))
            pt.drawLine(QPointF(cx_d + 10.0, cy_d), QPointF(cx_d + 44.0, cy_d))
            pt.save()
            pt.translate(cx_d, cy_d)
            pt.rotate(45.0)
            pt.drawRect(QRectF(-4.0, -4.0, 8.0, 8.0))
            pt.restore()

        pt.end()
        self._art_cache = pm
        self._art_cache_key = key
        return pm

    def _ensure_fg_cache(
        self, card_rect: QRectF, dpr: float, accent: QColor, accent2: QColor
    ) -> QPixmap:
        w = max(80, int(round(card_rect.width())))
        h = max(120, int(round(card_rect.height())))
        key = (
            w,
            h,
            round(dpr, 2),
            self._focused,
            self._cta_hovered,
            self._cached_tag,
            self._update_tag,
            self._latest_tag,
            self._ps5_version,
            self._star_count,
            self._cover_pixmap is not None,
            self._video_thumb_pixmap is not None,
            self.compact,
        )
        if self._sliding and self._fg_cache is not None:
            return self._fg_cache
        if self._fg_cache is not None and self._fg_cache_key == key:
            return self._fg_cache

        pw = max(1, int(round(w * dpr)))
        ph = max(1, int(round(h * dpr)))
        pm = QPixmap(pw, ph)
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)

        p = QPainter(pm)
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
            | QPainter.RenderHint.TextAntialiasing
        )

        tr = STRINGS
        scale = w / 280.0
        self._video_tile_local_rect = QRectF()

        # ── Top Bar: Title ID pill + Star count pill + Status badge ──────────
        top_y = 12.0
        tid = self.port.title_id or "PS5"
        pill_font = QFont("DejaVu Sans Mono", 8 if self.compact else 9, QFont.Weight.Bold)
        p.setFont(pill_font)
        fm = QFontMetrics(pill_font)
        pill_w = fm.horizontalAdvance(tid) + 28.0
        pill_h = 24.0
        pill_rect = QRectF(12.0, top_y, pill_w, pill_h)

        p.setPen(QPen(QColor(255, 255, 255, 48), 1.0))
        p.setBrush(QColor(8, 12, 22, 215))
        p.drawRoundedRect(pill_rect, 12.0, 12.0)

        dot_c = QColor("#38d39f") if not self.port.release_soon else QColor("#f5c542")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(dot_c)
        p.drawEllipse(QPointF(pill_rect.left() + 11.0, pill_rect.center().y()), 3.5, 3.5)

        p.setPen(QColor("#f3f6fc"))
        p.drawText(
            pill_rect.adjusted(18.0, 0.0, -6.0, 0.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            tid,
        )

        # Gold ★ GitHub stars pill beside Title ID (leaves space for top-right install mode pill)
        after_top_left_x = pill_rect.right()
        if self._star_count is not None:
            star_txt = f"★ {self._star_count}"
            sfont = QFont("DejaVu Sans", 8, QFont.Weight.Bold)
            p.setFont(sfont)
            sfm = QFontMetrics(sfont)
            sw = sfm.horizontalAdvance(star_txt) + 16.0
            sx = pill_rect.right() + 6.0
            if sx + sw <= w - 46.0:
                srect = QRectF(sx, top_y, sw, pill_h)
                p.setPen(QPen(QColor(245, 197, 66, 155), 1.0))
                p.setBrush(QColor(245, 197, 66, 36))
                p.drawRoundedRect(srect, 12.0, 12.0)
                p.setPen(QColor("#fde68a"))
                p.drawText(srect, Qt.AlignmentFlag.AlignCenter, star_txt)
                after_top_left_x = srect.right()

        # Option A: Top-right compact PS5 installation format badge ("Loose", ".ffpkg", "Loose+.ffpkg")
        inst_mode_pill: tuple[str, QColor, QColor, QColor] | None = None
        if self._ps5_install_mode == "loose":
            inst_mode_pill = (
                "Loose",
                QColor(15, 52, 96, 228),
                QColor(56, 189, 248, 200),
                QColor("#bae6fd"),
            )
        elif self._ps5_install_mode == "ffpkg":
            inst_mode_pill = (
                ".ffpkg",
                QColor(76, 29, 149, 228),
                QColor(192, 132, 252, 205),
                QColor("#f3e8ff"),
            )
        elif self._ps5_install_mode == "both":
            inst_mode_pill = (
                "Loose+.ffpkg",
                QColor(120, 53, 15, 232),
                QColor(251, 191, 36, 215),
                QColor("#fef08a"),
            )
        inst_mode_drawn_top = False
        if inst_mode_pill is not None:
            m_txt, m_bg, m_bd, m_fg = inst_mode_pill
            mfont = QFont("DejaVu Sans", 7, QFont.Weight.Bold)
            p.setFont(mfont)
            mfm = QFontMetrics(mfont)
            mw = mfm.horizontalAdvance(m_txt) + 14.0
            mx = float(w) - 12.0 - mw
            if mx >= after_top_left_x + 6.0:
                mrect = QRectF(mx, top_y + 2.0, mw, 20.0)
                p.setPen(QPen(m_bd, 1.0))
                p.setBrush(m_bg)
                p.drawRoundedRect(mrect, 10.0, 10.0)
                p.setPen(m_fg)
                p.drawText(mrect, Qt.AlignmentFlag.AlignCenter, m_txt)
                inst_mode_drawn_top = True

        # Status badges below Title ID (two pills when update available: installed + new)
        installed_ver = self._ps5_version
        cached_ver = extract_tag_from_appimage_name(self._cached_tag or "") or self._cached_tag
        has_ps5_ver = bool(installed_ver and installed_ver != "installed")
        cur_ver = installed_ver if has_ps5_ver else cached_ver
        second_badge: tuple[str, QColor, QColor, QColor] | None = None
        if self._latest_tag and cur_ver and is_newer_version(self._latest_tag, cur_ver):
            badge_txt = f"PS5 {cur_ver}" if has_ps5_ver else f"Local {cur_ver}"
            bg = QColor(154, 52, 18, 232)
            bd = QColor(251, 146, 60, 225)
            fg = QColor("#ffedd5")
            second_badge = (
                f"▲ New {self._latest_tag}",
                QColor(120, 72, 12, 238),
                QColor(251, 191, 36, 235),
                QColor("#fef08a"),
            )
        elif self._latest_tag and installed_ver == "installed":
            badge_txt = "PS5 Installed"
            bg = QColor(154, 52, 18, 232)
            bd = QColor(251, 146, 60, 225)
            fg = QColor("#ffedd5")
            second_badge = (
                f"▲ New {self._latest_tag}",
                QColor(120, 72, 12, 238),
                QColor(251, 191, 36, 235),
                QColor("#fef08a"),
            )
        elif self._latest_tag and cur_ver:
            badge_txt = f"✓ PS5 {cur_ver} · Up to date" if has_ps5_ver else f"✓ Local {cur_ver} · Up to date"
            bg = QColor(20, 110, 80, 225)
            bd = QColor(74, 222, 128, 195)
            fg = QColor("#d9fff0")
        elif self._update_tag:
            badge_txt = f"▲ New {self._update_tag}"
            bg = QColor(154, 52, 18, 232)
            bd = QColor(251, 146, 60, 225)
            fg = QColor("#ffedd5")
        elif installed_ver:
            if installed_ver != "installed":
                badge_txt = f"● PS5 {installed_ver}"
            else:
                badge_txt = "● Installed on PS5"
            bg = QColor(30, 41, 59, 225)
            bd = QColor(148, 163, 184, 175)
            fg = QColor("#e2e8f0")
        elif self._cached_tag:
            badge_txt = f"● {cached_ver or self._cached_tag}"
            bg = QColor(30, 41, 59, 218)
            bd = QColor(148, 163, 184, 165)
            fg = QColor("#e2e8f0")
        elif self._latest_tag:
            badge_txt = f"● {self._latest_tag}"
            bg = QColor(15, 52, 96, 218)
            bd = QColor(56, 189, 248, 185)
            fg = QColor("#e0f2fe")
        elif self.port.release_soon:
            badge_txt = tr["release_soon"].upper()
            bg = QColor(120, 86, 20, 212)
            bd = QColor(245, 197, 66, 160)
            fg = QColor("#ffe7a8")
        else:
            badge_txt = tr["playable"]
            bg = QColor(14, 76, 54, 210)
            bd = QColor(74, 222, 128, 165)
            fg = QColor("#a7f3d0")

        bfont = QFont("DejaVu Sans", 7, QFont.Weight.Bold)
        p.setFont(bfont)
        bfm = QFontMetrics(bfont)
        bw = min(float(w - 28), bfm.horizontalAdvance(badge_txt) + 14.0)
        brect = QRectF(12.0, pill_rect.bottom() + 6.0, bw, 19.0)
        p.setPen(QPen(bd, 1.0))
        p.setBrush(bg)
        p.drawRoundedRect(brect, 9.5, 9.5)
        p.setPen(fg)
        p.drawText(brect, Qt.AlignmentFlag.AlignCenter, badge_txt)
        if second_badge is not None:
            s_txt, s_bg, s_bd, s_fg = second_badge
            sbw = bfm.horizontalAdvance(s_txt) + 14.0
            sx2 = brect.right() + 5.0
            if sx2 + sbw <= float(w - 12):
                srect2 = QRectF(sx2, brect.top(), sbw, 19.0)
            else:
                srect2 = QRectF(12.0, brect.bottom() + 4.0, min(float(w - 28), sbw), 19.0)
            p.setPen(QPen(s_bd, 1.0))
            p.setBrush(s_bg)
            p.drawRoundedRect(srect2, 9.5, 9.5)
            p.setPen(s_fg)
            p.drawText(srect2, Qt.AlignmentFlag.AlignCenter, s_txt)
            last_badge_rect = srect2
        else:
            last_badge_rect = brect
        if inst_mode_pill is not None and not inst_mode_drawn_top:
            m_txt, m_bg, m_bd, m_fg = inst_mode_pill
            mw = bfm.horizontalAdvance(m_txt) + 14.0
            mx = last_badge_rect.right() + 5.0
            if mx + mw <= float(w - 12):
                mrect = QRectF(mx, last_badge_rect.top(), mw, 19.0)
            else:
                mrect = QRectF(12.0, last_badge_rect.bottom() + 4.0, min(float(w - 28), mw), 19.0)
            p.setPen(QPen(m_bd, 1.0))
            p.setBrush(m_bg)
            p.drawRoundedRect(mrect, 9.5, 9.5)
            p.setPen(m_fg)
            p.drawText(mrect, Qt.AlignmentFlag.AlignCenter, m_txt)

        # ── Bottom Compact Floating Frosted Glass Footer Bar (~58-72px) ───────
        footer_h = max(56.0, min(72.0, float(h) * 0.16))
        margin = 10.0 if not self.compact else 8.0
        tray = QRectF(margin, float(h) - footer_h - margin, float(w) - 2.0 * margin, footer_h)

        glass = QLinearGradient(tray.topLeft(), tray.bottomLeft())
        glass.setColorAt(0.0, QColor(10, 14, 24, 218))
        glass.setColorAt(1.0, QColor(6, 9, 16, 240))
        p.setPen(QPen(QColor(255, 255, 255, 42), 1.0))
        p.setBrush(glass)
        p.drawRoundedRect(tray, 12.0, 12.0)

        cta_w = min(tray.width() * 0.41, 108.0 if not self.compact else 88.0)
        cta_h = min(34.0, tray.height() - 18.0)
        cta_rect = QRectF(
            tray.right() - 10.0 - cta_w,
            tray.center().y() - cta_h * 0.5,
            cta_w,
            cta_h,
        )
        self._cta_local_rect = cta_rect

        text_left = tray.left() + 11.0
        text_w = max(40.0, cta_rect.left() - text_left - 8.0)
        if self._cover_pixmap is None:
            line1 = self.port.resolution or self.port.name
            line2 = self.port.fps or "PS5 Static Recomp"
            line1_color = QColor("#eef4ff")
            line2_color = QColor("#9ab0cf")
        else:
            line1 = self.port.name
            sub_parts = [x for x in (self.port.resolution, self.port.fps) if x]
            line2 = " · ".join(sub_parts) if sub_parts else "PS5 Static Recomp"
            line1_color = QColor("#f5f8ff")
            line2_color = QColor("#9fb3d4")

        name_font = QFont("DejaVu Sans", 8 if (self.compact or self._cover_pixmap is None) else 10, QFont.Weight.Bold)
        p.setFont(name_font)
        nfm = QFontMetrics(name_font)
        p.setPen(line1_color)
        p.drawText(
            QRectF(text_left, tray.top() + 9.0, text_w, 20.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            nfm.elidedText(line1, Qt.TextElideMode.ElideRight, int(text_w)),
        )

        sub_font = QFont("DejaVu Sans", 7 if self.compact else 8, QFont.Weight.Normal)
        p.setFont(sub_font)
        sub_fm = QFontMetrics(sub_font)
        p.setPen(line2_color)
        p.drawText(
            QRectF(text_left, tray.top() + 30.0, text_w, 18.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            sub_fm.elidedText(line2, Qt.TextElideMode.ElideRight, int(text_w)),
        )

        # Attribution pill directly above the footer tray (Official by Cloudiny vs Community by @author)
        if not self.compact:
            if self.port.is_community:
                orig_txt = f"◆ Community · @{self.port.author}"
                orig_bg = QColor(13, 148, 136, 215)
                orig_bd = QColor(45, 212, 191, 220)
                orig_fg = QColor("#ccfbf1")
            else:
                orig_txt = "★ Official · Cloudiny"
                orig_bg = QColor(12, 18, 32, 200)
                orig_bd = QColor(245, 197, 66, 125)
                orig_fg = QColor("#fde68a")
            orig_font = QFont("DejaVu Sans", 7, QFont.Weight.Bold)
            p.setFont(orig_font)
            ofm = QFontMetrics(orig_font)
            max_ow = max(60.0, tray.width() - 12.0)
            elided_orig = ofm.elidedText(orig_txt, Qt.TextElideMode.ElideRight, int(max_ow - 14.0))
            ow = min(max_ow, ofm.horizontalAdvance(elided_orig) + 14.0)
            oh = 17.0
            orect = QRectF(tray.left() + 2.0, tray.top() - oh - 5.0, ow, oh)
            p.setPen(QPen(orig_bd, 0.9))
            p.setBrush(orig_bg)
            p.drawRoundedRect(orect, 8.5, 8.5)
            p.setPen(orig_fg)
            p.drawText(orect, Qt.AlignmentFlag.AlignCenter, elided_orig)

        # CTA pill button on right
        if self.port.release_soon or not self.port.repo:
            p.setPen(QPen(QColor(255, 255, 255, 36), 1.0))
            p.setBrush(QColor(255, 255, 255, 18))
            p.drawRoundedRect(cta_rect, 9.0, 9.0)
            cfont = QFont("DejaVu Sans", 8, QFont.Weight.DemiBold)
            p.setFont(cfont)
            p.setPen(QColor("#8c9bb8"))
            p.drawText(cta_rect, Qt.AlignmentFlag.AlignCenter, tr["release_soon"])
        else:
            grad = QLinearGradient(cta_rect.topLeft(), cta_rect.topRight())
            if self._cta_hovered:
                grad.setColorAt(0.0, accent.lighter(118))
                grad.setColorAt(1.0, accent2.lighter(112))
            else:
                grad.setColorAt(0.0, accent)
                grad.setColorAt(1.0, _blend(accent, accent2, 0.5))
            p.setPen(QPen(QColor(255, 255, 255, 76 if self._cta_hovered else 42), 1.0))
            p.setBrush(grad)
            p.drawRoundedRect(cta_rect, 9.0, 9.0)
            cfont = QFont("DejaVu Sans", 8 if self.compact else 9, QFont.Weight.Bold)
            p.setFont(cfont)
            p.setPen(QColor("#ffffff"))
            p.drawText(cta_rect, Qt.AlignmentFlag.AlignCenter, tr["launch"])

        # ── Center Editorial Title & Optional 16:9 Gameplay Preview Tile ─────
        if self._cover_pixmap is None:
            center_top = brect.bottom() + 8.0
            center_bottom = tray.top() - 10.0
            avail_h = max(60.0, center_bottom - center_top)

            has_video_tile = (
                bool(self.port.youtube_id)
                and not self.compact
                and avail_h >= 155.0
            )
            if has_video_tile:
                tile_w = float(w) - 28.0
                tile_h = min(tile_w * 9.0 / 16.0, avail_h * 0.48)
                tile_w = tile_h * 16.0 / 9.0
                tile_x = (float(w) - tile_w) * 0.5
                tile_y = center_bottom - tile_h - 2.0
                title_area_h = max(56.0, tile_y - center_top - 8.0)
                title_top = center_top + 4.0
            else:
                tile_w = tile_h = tile_x = tile_y = 0.0
                title_area_h = min(avail_h, 150.0)
                title_top = center_top + (avail_h - title_area_h) * 0.5

            # Bold crisp game title (centered cleanly without genre eyebrow)
            t_pt = max(11, min(18, int(round(13.8 * scale))))
            if len(self.port.name) > 28:
                t_pt = max(10, t_pt - 2)
            tfont = QFont("DejaVu Sans", t_pt, QFont.Weight.Black)
            p.setFont(tfont)
            p.setPen(QColor("#f8faff"))
            tfm = QFontMetrics(tfont)
            max_title_w = float(w) - 32.0
            bound = tfm.boundingRect(
                0,
                0,
                int(max_title_w),
                int(max(36.0, title_area_h - 18.0)),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                self.port.name,
            )
            block_h = float(bound.height()) + 16.0
            title_y = title_top + max(0.0, (title_area_h - block_h) * 0.5)
            title_box = QRectF(16.0, title_y, max_title_w, float(bound.height()) + 6.0)
            p.drawText(
                title_box,
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                self.port.name,
            )

            # Delicate accent divider below title
            div_y = title_box.bottom() + 6.0
            cx_d = float(w) * 0.5
            div_c = QColor(accent2)
            div_c.setAlpha(155)
            p.setPen(QPen(div_c, 1.0))
            p.drawLine(QPointF(cx_d - 38.0, div_y), QPointF(cx_d - 8.0, div_y))
            p.drawLine(QPointF(cx_d + 8.0, div_y), QPointF(cx_d + 38.0, div_y))
            p.save()
            p.translate(cx_d, div_y)
            p.rotate(45.0)
            p.drawRect(QRectF(-3.0, -3.0, 6.0, 6.0))
            p.restore()

            # Rounded 16:9 gameplay preview tile (shown on all cards with youtube_id)
            if has_video_tile:
                tile_r = QRectF(tile_x, tile_y, tile_w, tile_h)
                self._video_tile_local_rect = tile_r
                p.save()
                tclip = QPainterPath()
                tclip.addRoundedRect(tile_r, 10.0, 10.0)
                p.setClipPath(tclip)

                if self._video_thumb_pixmap is not None and not self._video_thumb_pixmap.isNull():
                    tpix = self._video_thumb_pixmap.scaled(
                        max(1, int(round(tile_w * dpr))),
                        max(1, int(round(tile_h * dpr))),
                        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    tx0 = max(0, (tpix.width() - int(round(tile_w * dpr))) // 2)
                    ty0 = max(0, (tpix.height() - int(round(tile_h * dpr))) // 2)
                    p.drawPixmap(
                        tile_r,
                        tpix,
                        QRectF(float(tx0), float(ty0), tile_w * dpr, tile_h * dpr),
                    )
                else:
                    tgrad = QLinearGradient(tile_r.topLeft(), tile_r.bottomRight())
                    tgrad.setColorAt(0.0, _blend(QColor("#0d1526"), accent, 0.34))
                    tgrad.setColorAt(1.0, _blend(QColor("#070b14"), accent2, 0.18))
                    p.fillRect(tile_r, tgrad)

                tvig = QLinearGradient(tile_r.topLeft(), tile_r.bottomLeft())
                tvig.setColorAt(0.0, QColor(6, 10, 18, 24))
                tvig.setColorAt(1.0, QColor(6, 10, 18, 165))
                p.fillRect(tile_r, tvig)

                # Centered ▶ circle
                play_rad = 15.0
                play_c = tile_r.center()
                p.setPen(QPen(QColor(255, 255, 255, 195), 1.4))
                p.setBrush(QColor(10, 14, 24, 190))
                p.drawEllipse(play_c, play_rad, play_rad)
                tri = QPolygonF(
                    [
                        QPointF(play_c.x() - 4.0, play_c.y() - 6.0),
                        QPointF(play_c.x() + 7.0, play_c.y()),
                        QPointF(play_c.x() - 4.0, play_c.y() + 6.0),
                    ]
                )
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor("#ffffff"))
                p.drawPolygon(tri)

                # Bottom-left PS5 Hardware Capture pill
                cap_txt = "PS5 Hardware Capture"
                cap_font = QFont("DejaVu Sans", 7, QFont.Weight.Bold)
                p.setFont(cap_font)
                cap_fm = QFontMetrics(cap_font)
                cap_w = cap_fm.horizontalAdvance(cap_txt) + 20.0
                cap_r = QRectF(tile_r.left() + 7.0, tile_r.bottom() - 23.0, cap_w, 16.0)
                p.setPen(QPen(QColor(255, 255, 255, 48), 0.8))
                p.setBrush(QColor(8, 12, 22, 215))
                p.drawRoundedRect(cap_r, 8.0, 8.0)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor("#ef4444"))
                p.drawEllipse(QPointF(cap_r.left() + 8.0, cap_r.center().y()), 2.6, 2.6)
                p.setPen(QColor("#e8f0ff"))
                p.drawText(
                    cap_r.adjusted(13.0, 0.0, -4.0, 0.0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    cap_txt,
                )
                p.restore()

                p.setPen(QPen(QColor(255, 255, 255, 68), 1.0))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(tile_r, 10.0, 10.0)

        p.end()
        self._fg_cache = pm
        self._fg_cache_key = key
        return pm

    def _ensure_glare_sprite(self) -> QPixmap:
        if self._glare_sprite is not None:
            return self._glare_sprite
        sz = 96
        pm = QPixmap(sz, sz)
        pm.fill(Qt.GlobalColor.transparent)
        gp = QPainter(pm)
        g = QRadialGradient(QPointF(sz * 0.5, sz * 0.5), sz * 0.5)
        g.setColorAt(0.0, QColor(255, 252, 240, 82))
        g.setColorAt(0.45, QColor(255, 245, 210, 28))
        g.setColorAt(1.0, QColor(255, 255, 255, 0))
        gp.fillRect(0, 0, sz, sz, g)
        gp.end()
        self._glare_sprite = pm
        return pm

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
            | QPainter.RenderHint.TextAntialiasing
        )

        card = self._card_rect()
        radius = 16.0 if not self.compact else 13.0
        accent = _color(self.port.accent, "#1a75ff")
        accent2 = _color(self.port.accent2, "#f5c542")
        # Cap raster cache DPR on large 1440p/4K cards so 3D projective warp stays buttery on CPU.
        raw_dpr = max(1.0, float(self.devicePixelRatioF()))
        dpr = 1.0 if card.height() >= 440.0 else min(1.5, raw_dpr)

        # 3D perspective transform around card center (±12° yaw/pitch + 1.02x hover pop)
        tf = QTransform()
        cx, cy = card.center().x(), card.center().y()
        tf.translate(cx, cy)
        tf.scale(self._cur_scale, self._cur_scale)
        if abs(self._cur_yaw) > 0.01:
            tf.rotate(self._cur_yaw, Qt.Axis.YAxis)
        if abs(self._cur_pitch) > 0.01:
            tf.rotate(self._cur_pitch, Qt.Axis.XAxis)
        tf.translate(-cx, -cy)
        self._last_tf = QTransform(tf)
        p.setTransform(tf)

        # Layer 0: Lightweight 2-pass feathered 3D-tilting ambient outer glow (fast CPU raster)
        if self._focused or self._hovered:
            glow_boost = 1.25 if (self._focused and self._hovered) else (1.0 if self._focused else 0.65)
            for spread, base_a in ((18.0, 22), (7.0, 50)):
                c_glow = _blend(accent, accent2, 0.35)
                c_glow.setAlpha(int(min(255, base_a * glow_boost)))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(c_glow)
                p.drawRoundedRect(
                    card.adjusted(-spread, -spread, spread, spread),
                    radius + spread * 0.4,
                    radius + spread * 0.4,
                )

        # Layer 1: Blit pre-rounded cached art backdrop (avoids slow projective QPainterPath clip!)
        art_pm = self._ensure_art_cache(card, dpr, accent, accent2)
        p.drawPixmap(card, art_pm, QRectF(art_pm.rect()))

        # Layer 2: Fast pre-rendered radial glare sprite (100x faster than projective QRadialGradient)
        if self._glare_alpha > 0.01:
            g_sprite = self._ensure_glare_sprite()
            gx = cx + self._mouse_nx * (card.width() * 0.32)
            gy = cy + self._mouse_ny * (card.height() * 0.32)
            gr = min(card.width(), card.height()) * 0.48
            p.save()
            p.setOpacity(min(1.0, self._glare_alpha))
            p.drawPixmap(QRectF(gx - gr, gy - gr, gr * 2.0, gr * 2.0), g_sprite, QRectF(g_sprite.rect()))
            p.restore()

        if self._sheen_active:
            clip = QPainterPath()
            clip.addRoundedRect(card, radius, radius)
            p.save()
            p.setClipPath(clip)
            sx = card.left() + self._sheen_pos * card.width()
            beam = QLinearGradient(sx - 90.0, card.top(), sx + 90.0, card.bottom())
            beam.setColorAt(0.0, QColor(255, 255, 255, 0))
            beam.setColorAt(0.5, QColor(255, 252, 240, 76))
            beam.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(card, beam)
            p.restore()

        # Layer 3: Blit cached foreground HUD with subtle forward parallax
        fg_pm = self._ensure_fg_cache(card, dpr, accent, accent2)
        par_x = self._cur_yaw * 0.65
        par_y = -self._cur_pitch * 0.65
        self._last_par = QPointF(par_x, par_y)
        fg_dest = card.translated(par_x, par_y)
        p.drawPixmap(fg_dest, fg_pm, QRectF(fg_pm.rect()))

        self._cta_btn_rect = self._cta_local_rect.translated(card.topLeft())
        self._cover_btn_rect = QRectF()
        self._video_tile_rect = (
            self._video_tile_local_rect.translated(card.topLeft())
            if not self._video_tile_local_rect.isNull()
            else QRectF()
        )

        # Dynamic busy progress bar overlay (only when launching/downloading)
        if self._busy_pct is not None and not self._cta_local_rect.isNull():
            cta_r = self._cta_local_rect.translated(card.left() + par_x, card.top() + par_y)
            p.setPen(QPen(accent, 1.2))
            p.setBrush(QColor(12, 18, 30, 242))
            p.drawRoundedRect(cta_r, 9.0, 9.0)
            fill_w = max(8.0, cta_r.width() * max(0, min(100, self._busy_pct)) / 100.0)
            fill_rect = QRectF(cta_r.left(), cta_r.top(), fill_w, cta_r.height())
            fg = QLinearGradient(fill_rect.topLeft(), fill_rect.topRight())
            fg.setColorAt(0.0, accent)
            fg.setColorAt(1.0, accent2)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fg)
            p.drawRoundedRect(fill_rect, 9.0, 9.0)
            bfont = QFont("DejaVu Sans", 8, QFont.Weight.Bold)
            p.setFont(bfont)
            p.setPen(QColor("#ffffff"))
            label = self._busy_text or f"{self._busy_pct}%"
            p.drawText(
                cta_r.adjusted(6.0, 0.0, -6.0, 0.0),
                Qt.AlignmentFlag.AlignCenter,
                QFontMetrics(bfont).elidedText(label, Qt.TextElideMode.ElideRight, int(cta_r.width() - 12)),
            )

        # Subtle side-card dimming when unfocused (pre-rounded, no projective clip)
        if not self._focused and not self.compact:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(6, 10, 18, 86))
            p.drawRoundedRect(card, radius, radius)

        # Crisp luminous metallic border around card
        border_grad = QLinearGradient(card.topLeft(), card.bottomRight())
        if self._focused or self._hovered:
            border_grad.setColorAt(0.0, accent2)
            border_grad.setColorAt(0.5, accent)
            border_grad.setColorAt(1.0, accent2.lighter(118))
            pen_w = 2.2 if self._focused else 1.6
        else:
            border_grad.setColorAt(0.0, QColor(255, 255, 255, 55))
            border_grad.setColorAt(1.0, QColor(255, 255, 255, 22))
            pen_w = 1.2
        p.setPen(QPen(QBrush(border_grad), pen_w))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(card, radius, radius)

        p.end()


class CarouselStage(QWidget):
    """3D Cover-Flow Carousel Stage hosting active + flanking 2:3 TiltCardWidgets."""

    index_changed = pyqtSignal(int)
    launch_requested = pyqtSignal(object)
    video_requested = pyqtSignal(object)
    cover_changed = pyqtSignal(str)

    def __init__(self, *, lang: str = "es", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.lang = lang
        self._ports: list[PortEntry] = []
        self._cards: list[TiltCardWidget] = []
        self._index = 0
        self._drag_start_x: float | None = None
        self._drag_moved = False
        self.setMinimumHeight(340)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._prev_btn = QPushButton("‹", self)
        self._next_btn = QPushButton("›", self)
        for btn in (self._prev_btn, self._next_btn):
            btn.setFixedSize(44, 44)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                """
                QPushButton {
                    background: rgba(14, 20, 34, 195);
                    color: #e6eefc;
                    border: 1px solid rgba(255, 255, 255, 42);
                    border-radius: 22px;
                    font-size: 22px;
                    font-weight: 600;
                    padding-bottom: 3px;
                }
                QPushButton:hover {
                    background: rgba(34, 52, 86, 230);
                    border-color: rgba(245, 197, 66, 170);
                    color: #ffffff;
                }
                """
            )
        self._prev_btn.clicked.connect(lambda: self.step(-1))
        self._next_btn.clicked.connect(lambda: self.step(1))

        self._empty_label = QLabel("", self)
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setStyleSheet("color: #8b9bb8; font-size: 15px;")
        self._empty_label.hide()

        self._scroll_pos = 0.0
        self._slide_anim = QVariantAnimation(self)
        self._slide_anim.setDuration(300)
        self._slide_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._slide_anim.valueChanged.connect(self._on_slide_value)
        self._slide_anim.finished.connect(self._on_slide_finished)

    def _on_slide_value(self, val: Any) -> None:
        self._scroll_pos = float(val)
        self._layout_cards()

    def _on_slide_finished(self) -> None:
        for card in self._cards:
            if card._sliding:
                card._sliding = False
                if card.isVisible():
                    card.update()

    def _click_card_at(self, stage_pos: QPointF) -> bool:
        """Hit-test visible cards front-to-back using actual visible card_rect (ignoring glow_pad)."""
        if not self._cards:
            return False
        n = len(self._cards)
        cur = self._scroll_pos % n
        candidates: list[tuple[float, int, TiltCardWidget]] = []
        for idx, card in enumerate(self._cards):
            if not card.isVisible():
                continue
            rel = idx - cur
            if n > 2:
                if rel > n * 0.5:
                    rel -= n
                elif rel < -n * 0.5:
                    rel += n
            candidates.append((abs(rel), idx, card))
        for _dist, idx, card in sorted(candidates, key=lambda item: item[0]):
            local_pos = card.mapFromParent(stage_pos)
            card_pos = card._to_card_base_pos(local_pos)
            if card._card_rect().contains(card_pos):
                if idx != self._index:
                    self.set_index(idx, animate=True)
                return True
        return False

    def set_lang(self, lang: str) -> None:
        self.lang = "en"
        for card in self._cards:
            card.set_lang("en")
        self._empty_label.setText(STRINGS["no_matches"])

    def set_ports(self, ports: list[PortEntry], keep_id: str | None = None) -> None:
        self._slide_anim.stop()
        for card in self._cards:
            card.deleteLater()
        self._cards.clear()
        self._ports = list(ports)
        self._index = 0
        if keep_id:
            for i, item in enumerate(self._ports):
                if item.id == keep_id:
                    self._index = i
                    break
        self._scroll_pos = float(self._index)
        for idx, port in enumerate(self._ports):
            card = TiltCardWidget(port, lang=self.lang, compact=False, parent=self)
            card.clicked.connect(lambda _p, i=idx: self._on_card_clicked(i))
            card.launch_requested.connect(self.launch_requested.emit)
            card.video_requested.connect(self.video_requested.emit)
            card.cover_changed.connect(self.cover_changed.emit)
            self._cards.append(card)
        self._layout_cards()
        self.index_changed.emit(self._index)

    def active_port(self) -> PortEntry | None:
        if 0 <= self._index < len(self._ports):
            return self._ports[self._index]
        return None

    def active_card(self) -> TiltCardWidget | None:
        if 0 <= self._index < len(self._cards):
            return self._cards[self._index]
        return None

    def card_for_port(self, port_id: str) -> TiltCardWidget | None:
        for c in self._cards:
            if c.port.id == port_id:
                return c
        return None

    def set_index(self, idx: int, *, animate: bool = True) -> None:
        if not self._ports:
            return
        n = len(self._ports)
        target_mod = idx % n
        if target_mod == self._index:
            return
        delta = target_mod - (self._scroll_pos % n)
        if delta > n / 2.0:
            delta -= n
        elif delta < -n / 2.0:
            delta += n
        self._index = target_mod
        if animate:
            self._slide_anim.stop()
            for card in self._cards:
                card._sliding = True
            self._slide_anim.setStartValue(self._scroll_pos)
            self._slide_anim.setEndValue(self._scroll_pos + delta)
            self._slide_anim.start()
        else:
            self._slide_anim.stop()
            for card in self._cards:
                card._sliding = False
            self._scroll_pos = float(self._index)
            self._layout_cards()
        self.index_changed.emit(self._index)

    def step(self, delta: int) -> None:
        if self._ports:
            self.set_index(self._index + delta, animate=True)

    def _on_card_clicked(self, idx: int) -> None:
        if self._drag_moved:
            return
        if idx != self._index:
            self.set_index(idx, animate=True)

    def _tick(self) -> None:
        for card in self._cards:
            if card.isVisible():
                card.tick_animation()

    def resizeEvent(self, event) -> None:
        self._layout_cards()
        super().resizeEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y() or event.angleDelta().x()
        if delta < 0:
            self.step(1)
        elif delta > 0:
            self.step(-1)
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_x = event.position().x()
            self._drag_moved = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_start_x is not None:
            dx = event.position().x() - self._drag_start_x
            if abs(dx) > 48.0:
                self._drag_moved = True
                self._drag_start_x = None
                self.step(-1 if dx > 0 else 1)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_start_x = None
        super().mouseReleaseEvent(event)

    def _layout_cards(self) -> None:
        w, h = self.width(), self.height()
        self._prev_btn.move(22, (h - self._prev_btn.height()) // 2)
        self._next_btn.move(w - 22 - self._next_btn.width(), (h - self._next_btn.height()) // 2)
        self._prev_btn.raise_()
        self._next_btn.raise_()

        if not self._cards:
            self._prev_btn.hide()
            self._next_btn.hide()
            self._empty_label.setText(STRINGS["no_matches"])
            self._empty_label.setGeometry(0, 0, w, h)
            self._empty_label.show()
            return

        self._empty_label.hide()
        show_arrows = len(self._cards) > 1
        self._prev_btn.setVisible(show_arrows)
        self._next_btn.setVisible(show_arrows)

        cx = w * 0.5
        cy = h * 0.5
        n = len(self._cards)
        cur = self._scroll_pos % n

        # True 2:3 box-art proportions with generous glow_pad so ±12° tilt + 26px glow never clips
        show_five = (w >= 1400 and n >= 5)
        max_dist = 2.35 if show_five else 1.45
        s1 = 0.87
        s2 = 0.70
        gap = max(18.0, min(30.0, float(w) * 0.016))

        est_pad = max(66.0, float(h) * 0.135)
        inner_h = max(210.0, float(h) - 2.0 * est_pad - 4.0)
        inner_w = inner_h * (2.0 / 3.0)
        if show_five:
            # Uniform visual gap between 0 <-> ±1 and ±1 <-> ±2 inside arrow margins across all resolutions.
            max_half = max(320.0, (float(w) * 0.5) - 78.0)
            max_inner_w = max(135.0, (max_half - 2.0 * gap) / (0.5 + s1 + s2))
        else:
            max_inner_w = max(150.0, (float(w) - 130.0) / 3.15)
        if inner_w > max_inner_w:
            inner_w = max_inner_w
            inner_h = inner_w * 1.5
        pad = max(66.0, inner_h * (0.135 / (1.0 - 2.0 * 0.135)))
        center_w = inner_w + 2.0 * pad
        center_h = inner_h + 2.0 * pad
        x1 = (inner_w * 0.5) + gap + (inner_w * s1 * 0.5)
        x2 = x1 + (inner_w * s1 * 0.5) + gap + (inner_w * s2 * 0.5)

        positioned: list[tuple[float, float, int, TiltCardWidget]] = []
        for idx, card in enumerate(self._cards):
            rel = idx - cur
            if n > 2:
                if rel > n * 0.5:
                    rel -= n
                elif rel < -n * 0.5:
                    rel += n
            positioned.append((abs(rel), rel, idx, card))

        for dist, rel, idx, card in sorted(positioned, key=lambda item: -item[0]):
            if dist > max_dist:
                if card.isVisible():
                    card.hide()
                # Release off-screen pixmap caches to keep RAM low.
                if card._art_cache is not None or card._fg_cache is not None:
                    card._art_cache = None
                    card._fg_cache = None
                continue
            sign = 1.0 if rel >= 0.0 else -1.0
            if dist <= 1.0:
                scale_f = 1.0 - (1.0 - s1) * dist
                dx = sign * (x1 * dist)
            else:
                t2 = min(1.35, dist - 1.0)
                scale_f = max(s2, s1 - (s1 - s2) * min(1.0, t2))
                dx = sign * (x1 + (x2 - x1) * t2)
            cw = int(round(center_w * scale_f))
            ch = int(round(center_h * scale_f))
            dy = int(round(min(dist, 2.0) * 12.0))
            focused = (idx == self._index and dist < 0.35)
            # Subtle Cover-Flow inward angle on flanking cards (stronger on outer ±2 edge cards).
            if focused:
                yaw = 0.0
            elif dist <= 1.1:
                yaw = -rel * 9.0
            else:
                yaw = -sign * 16.0

            card.set_carousel_pose(focused=focused, base_yaw=yaw, size=QSize(cw, ch))
            card.move(int(cx + dx - cw * 0.5), int(cy + dy - ch * 0.5))
            card.show()
            card.raise_()

        self._prev_btn.raise_()
        self._next_btn.raise_()


class VideoPreviewWidget(QWidget):
    """Clickable 16:9 YouTube gameplay capture preview card with play circle & live badge."""

    clicked = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._thumb: QPixmap | None = None
        self._scaled_thumb: QPixmap | None = None
        self._scaled_thumb_key: tuple[int, int, float] | None = None
        self._accent = QColor("#1a75ff")
        self._accent2 = QColor("#f5c542")
        self._hovered = False
        self.setFixedSize(208, 117)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def set_preview(self, port: PortEntry | None, thumb_path: Path | None) -> None:
        if port is not None:
            self._accent = _color(port.accent, "#1a75ff")
            self._accent2 = _color(port.accent2, "#f5c542")
        pm: QPixmap | None = None
        if thumb_path is not None and thumb_path.is_file():
            loaded = QPixmap(str(thumb_path))
            if not loaded.isNull():
                pm = loaded
        self._thumb = pm
        self._scaled_thumb = None
        self._scaled_thumb_key = None
        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
            | QPainter.RenderHint.TextAntialiasing
        )
        r = QRectF(0.5, 0.5, float(self.width()) - 1.0, float(self.height()) - 1.0)
        clip = QPainterPath()
        clip.addRoundedRect(r, 10.0, 10.0)
        p.save()
        p.setClipPath(clip)

        if self._thumb is not None and not self._thumb.isNull():
            dpr = max(1.0, float(self.devicePixelRatioF()))
            tw = max(1, int(round(r.width() * dpr)))
            th = max(1, int(round(r.height() * dpr)))
            key = (tw, th, round(dpr, 2))
            if self._scaled_thumb is None or self._scaled_thumb_key != key:
                scaled = self._thumb.scaled(
                    tw,
                    th,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                sx = max(0, (scaled.width() - tw) // 2)
                sy = max(0, (scaled.height() - th) // 2)
                self._scaled_thumb = scaled.copy(sx, sy, tw, th)
                self._scaled_thumb_key = key
            p.drawPixmap(r, self._scaled_thumb, QRectF(self._scaled_thumb.rect()))
        else:
            grad = QLinearGradient(r.topLeft(), r.bottomRight())
            grad.setColorAt(0.0, _blend(QColor("#0d1526"), self._accent, 0.35))
            grad.setColorAt(1.0, _blend(QColor("#070b14"), self._accent2, 0.18))
            p.fillRect(r, grad)

        vig = QLinearGradient(r.topLeft(), r.bottomLeft())
        vig.setColorAt(0.0, QColor(6, 10, 18, 35))
        vig.setColorAt(1.0, QColor(6, 10, 18, 175))
        p.fillRect(r, vig)

        # Centered glowing ▶ circle
        play_rad = 19.0 if self._hovered else 17.0
        play_c = QPointF(r.center().x(), r.center().y() - 5.0)
        ring_c = QColor(self._accent2 if self._hovered else QColor(255, 255, 255, 210))
        p.setPen(QPen(ring_c, 1.6))
        p.setBrush(QColor(12, 16, 28, 220 if self._hovered else 190))
        p.drawEllipse(play_c, play_rad, play_rad)
        tri = QPolygonF(
            [
                QPointF(play_c.x() - 4.5, play_c.y() - 7.0),
                QPointF(play_c.x() + 8.0, play_c.y()),
                QPointF(play_c.x() - 4.5, play_c.y() + 7.0),
            ]
        )
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ffffff"))
        p.drawPolygon(tri)

        # Bottom-left dark PS5 Hardware Capture pill
        cap_txt = "PS5 Hardware Capture"
        cap_font = QFont("DejaVu Sans", 7, QFont.Weight.Bold)
        p.setFont(cap_font)
        cap_fm = QFontMetrics(cap_font)
        cap_w = cap_fm.horizontalAdvance(cap_txt) + 20.0
        cap_r = QRectF(r.left() + 7.0, r.bottom() - 22.0, cap_w, 16.0)
        p.setPen(QPen(QColor(255, 255, 255, 50), 0.8))
        p.setBrush(QColor(8, 12, 22, 220))
        p.drawRoundedRect(cap_r, 8.0, 8.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ef4444"))
        p.drawEllipse(QPointF(cap_r.left() + 8.0, cap_r.center().y()), 2.5, 2.5)
        p.setPen(QColor("#eef4ff"))
        p.drawText(
            cap_r.adjusted(13.0, 0.0, -4.0, 0.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            cap_txt,
        )
        p.restore()

        p.setPen(QPen(QColor(245, 197, 66, 175) if self._hovered else QColor(255, 255, 255, 52), 1.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r, 10.0, 10.0)
        p.end()


def engine_location_supported() -> bool:
    """The build engine is a relocatable WSL2 disk only on Windows."""
    return sys.platform == "win32"


class PS5RecompHubWindow(QMainWindow):
    """Main Window for Cloudiny PS5RecompHub (Universal Windows Runner)."""

    def __init__(self, *, offline_preview: bool = False) -> None:
        super().__init__()
        self._prefs = load_prefs()
        self.lang = "en"
        self._view_mode = str(self._prefs.get("view_mode", "carousel"))
        self._tier_filter: str = "all"
        self._all_ports: list[PortEntry] = []
        self._filtered_ports: list[PortEntry] = []
        self._grid_cards: list[TiltCardWidget] = []
        self._active_worker: QThread | None = None
        self._bg_accent = QColor("#1a75ff")
        self._bg_accent2 = QColor("#f5c542")
        self._bg_cache_pm: QPixmap | None = None
        self._bg_cache_key: tuple[int, int, int, int] | None = None
        self._target_accent = QColor("#1a75ff")
        self._target_accent2 = QColor("#f5c542")
        self._runtime_status: RuntimeStatus | None = None
        self._update_info: HubUpdateInfo | None = None
        self._manual_update_check = False
        self._cat_loader: CatalogLoaderThread | None = None
        self._status_probe: StatusProbeThread | None = None
        self._update_check: UpdateCheckThread | None = None
        self._stars_loader: StarsLoaderThread | None = None
        self._thumbs_loader: ThumbsLoaderThread | None = None
        self._ps5_probe_thread: PS5ProbeThread | None = None
        self._port_updates_probe: PortUpdatesProbeThread | None = None
        _cached_upds = self._prefs.get("port_updates_cache")
        self._port_updates: dict[str, dict[str, str]] = (
            dict(_cached_upds) if isinstance(_cached_upds, dict) else {}
        )
        self._ps5_installed_versions: dict[str, str] = {}
        self._ps5_installed_modes: dict[str, str] = {}
        self._audio = HubAudioController(self, enabled=bool(self._prefs.get("audio_enabled", True)))
        self._bg_threads: list[QThread] = []
        self._stars_by_repo: dict[str, int] = cached_repo_stars()
        self._thumbs_by_port: dict[str, Path] = {}
        self._offline_preview = offline_preview
        self._child_procs: list[subprocess.Popen] = []
        self._ps5_cfg: PS5ConnectionConfig = load_ps5_config()
        self._ps5_connected: bool = False
        self._drag_window_pos: QPointF | None = None

        self.setWindowTitle(f"{APP_TITLE} — v{__version__}")
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.resize(1320, 820)
        self.setMinimumSize(980, 680)
        self._load_window_icon()

        central = QWidget(self)
        central.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCentralWidget(central)

        outer_root = QVBoxLayout(central)
        outer_root.setContentsMargins(0, 0, 0, 0)
        outer_root.setSpacing(0)

        self._root_stack = QStackedWidget(central)
        self._root_stack.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        outer_root.addWidget(self._root_stack, 1)

        self._home_page = QWidget(self._root_stack)
        self._home_page.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._root_stack.addWidget(self._home_page)

        root = QVBoxLayout(self._home_page)
        root.setContentsMargins(24, 14, 24, 12)
        root.setSpacing(8)

        # ── Top Frosted Header Bar ───────────────────────────────────────────
        top = QHBoxLayout()
        top.setSpacing(12)

        brand_box = QVBoxLayout()
        brand_box.setSpacing(1)
        brand_title_row = QHBoxLayout()
        brand_title_row.setSpacing(8)
        brand_title_row.setContentsMargins(0, 0, 0, 0)
        self._brand_title = QLabel("PS5RecompHub")
        self._brand_title.setStyleSheet(
            "color: #f5f8ff; font-size: 18px; font-weight: 800; letter-spacing: 0.6px;"
        )
        self._version_btn = QPushButton(f"v{__version__}")
        self._version_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._version_btn.setStyleSheet(self._version_pill_css(available=False))
        self._version_btn.setToolTip(f"PS5RecompHub v{__version__}")
        self._version_btn.clicked.connect(self._on_version_btn_clicked)
        brand_title_row.addWidget(self._brand_title)
        brand_title_row.addWidget(self._version_btn)
        brand_title_row.addStretch(1)
        self._brand_sub = QLabel("Universal PS5 Recomp Hub")
        self._brand_sub.setStyleSheet("color: #889ab8; font-size: 11px; font-weight: 600;")
        brand_box.addLayout(brand_title_row)
        brand_box.addWidget(self._brand_sub)
        top.addLayout(brand_box)

        top.addSpacing(14)

        self._search = QLineEdit()
        self._search.setMinimumWidth(220)
        self._search.setMaximumWidth(420)
        self._search.setClearButtonEnabled(True)
        self._search.setStyleSheet(
            """
            QLineEdit {
                background: rgba(13, 19, 32, 215);
                color: #f2f6ff;
                border: 1px solid rgba(255, 255, 255, 36);
                border-radius: 18px;
                padding: 8px 16px;
                font-size: 12.5px;
            }
            QLineEdit:focus {
                border-color: rgba(245, 197, 66, 180);
                background: rgba(16, 24, 42, 240);
            }
            """
        )
        self._search.textChanged.connect(self._apply_filter)
        top.addWidget(self._search, 1)

        top.addStretch(1)

        # Centered tier filter pills: All · Official · Community
        tier_wrap = QWidget()
        tier_lay = QHBoxLayout(tier_wrap)
        tier_lay.setContentsMargins(0, 0, 0, 0)
        tier_lay.setSpacing(5)
        self._tier_btns: dict[str, QPushButton] = {}
        for tier_key, i18n_key in (("all", "filter_all"), ("official", "filter_official"), ("community", "filter_community")):
            tb = QPushButton(t(i18n_key))
            tb.setProperty("_hub_no_click_sfx", True)
            tb.setCursor(Qt.CursorShape.PointingHandCursor)
            tb.setObjectName(f"tierFilter_{tier_key}")
            tb.clicked.connect(lambda _chk=False, k=tier_key: self._set_tier_filter(k))
            tier_lay.addWidget(tb)
            self._tier_btns[tier_key] = tb
        top.addWidget(tier_wrap)

        top.addStretch(1)

        self._mirror_btn = QPushButton("")
        self._mirror_btn.setObjectName("fallbackMirrorBadge")
        self._mirror_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mirror_btn.setStyleSheet(
            "QPushButton {"
            "  background: rgba(245, 158, 11, 34); color: #fde68a;"
            "  border: 1px solid rgba(251, 191, 36, 180); border-radius: 15px;"
            "  padding: 5px 11px; font-size: 11px; font-weight: 700;"
            "}"
            "QPushButton:hover {"
            "  background: rgba(245, 158, 11, 64); color: #ffffff; border-color: #fbbf24;"
            "}"
        )
        self._mirror_btn.clicked.connect(lambda: webbrowser.open(CODEBERG_PROFILE_URL))
        self._mirror_btn.setVisible(False)
        top.addWidget(self._mirror_btn)

        self._view_btn = QPushButton()
        self._view_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._view_btn.setStyleSheet(self._pill_btn_css())
        self._view_btn.clicked.connect(self._toggle_view_mode)
        top.addWidget(self._view_btn)

        self._wsl_btn = QPushButton("● Kit")
        self._wsl_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._wsl_btn.setStyleSheet(self._pill_btn_css())
        self._wsl_btn.clicked.connect(self._on_wsl_badge_clicked)
        top.addWidget(self._wsl_btn)

        self._ps5_btn = QPushButton("● PS5")
        self._ps5_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ps5_btn.clicked.connect(self._on_ps5_btn_clicked)
        top.addWidget(self._ps5_btn)

        # Compact PS5 free-space bar (blue >30%, orange 10-30%, red <10%) shown when PS5 reports space.
        self._ps5_space_wrap = QWidget()
        self._ps5_space_wrap.setVisible(False)
        sp_lay = QHBoxLayout(self._ps5_space_wrap)
        sp_lay.setContentsMargins(4, 0, 4, 0)
        sp_lay.setSpacing(6)
        self._ps5_space_bar = QProgressBar()
        self._ps5_space_bar.setRange(0, 100)
        self._ps5_space_bar.setValue(0)
        self._ps5_space_bar.setTextVisible(False)
        self._ps5_space_bar.setFixedSize(72, 8)
        self._ps5_space_lbl = QLabel("")
        self._ps5_space_lbl.setStyleSheet("color: #cbd5e1; font-size: 10.5px; font-weight: 700;")
        sp_lay.addWidget(self._ps5_space_bar)
        sp_lay.addWidget(self._ps5_space_lbl)
        top.addWidget(self._ps5_space_wrap)

        icon_pill_css = (
            "QPushButton {"
            "  background: rgba(15, 22, 38, 210); color: #dce7fa;"
            "  border: 1px solid rgba(255,255,255,36); border-radius: 16px;"
            "  padding: 0px; font-size: 13px; font-weight: 700;"
            "}"
            "QPushButton:hover {"
            "  background: rgba(28, 40, 66, 230); border-color: rgba(245,197,66,145); color: #ffffff;"
            "}"
        )
        self._audio_btn = QPushButton("🔊" if self._audio.enabled else "🔇")
        self._audio_btn.setProperty("_hub_no_click_sfx", True)
        self._audio_btn.setFixedSize(34, 32)
        self._audio_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._audio_btn.setStyleSheet(icon_pill_css)
        self._audio_btn.setToolTip("Obsidian Cosmic ambient audio & UI SFX (Click to mute/unmute)")
        self._audio_btn.clicked.connect(self._toggle_audio)
        top.addWidget(self._audio_btn)

        # "⋮" overflow menu (Windows only: the build engine lives in a WSL2 disk there).
        self._menu_btn = QPushButton("⋮")
        self._menu_btn.setFixedSize(34, 32)
        self._menu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._menu_btn.setStyleSheet(icon_pill_css + "QPushButton::menu-indicator { image: none; width: 0px; }")
        self._menu_btn.setToolTip("More options")
        self._overflow_menu = QMenu(self)
        self._engine_location_action = self._overflow_menu.addAction("Build Engine Location...")
        self._engine_location_action.triggered.connect(self._open_engine_location)
        self._menu_btn.setMenu(self._overflow_menu)
        self._menu_btn.setVisible(engine_location_supported())
        top.addWidget(self._menu_btn)

        self._minimize_btn = QPushButton("─")
        self._minimize_btn.setFixedSize(34, 32)
        self._minimize_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._minimize_btn.setStyleSheet(icon_pill_css)
        self._minimize_btn.setToolTip(t("minimize_tip"))
        self._minimize_btn.clicked.connect(self.showMinimized)
        top.addWidget(self._minimize_btn)

        self._fullscreen_btn = QPushButton("⛶")
        self._fullscreen_btn.setFixedSize(34, 32)
        self._fullscreen_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._fullscreen_btn.setStyleSheet(icon_pill_css)
        self._fullscreen_btn.setToolTip(t("fullscreen_tip"))
        self._fullscreen_btn.clicked.connect(self._toggle_fullscreen)
        top.addWidget(self._fullscreen_btn)

        self._close_btn = QPushButton("✕")
        self._close_btn.setFixedSize(34, 32)
        self._close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_btn.setStyleSheet(icon_pill_css)
        self._close_btn.setToolTip(t("close_tip"))
        self._close_btn.clicked.connect(self.close)
        top.addWidget(self._close_btn)

        root.addLayout(top)

        # ── Hero Eyebrow + Headline ──────────────────────────────────────────
        hero_hdr = QVBoxLayout()
        hero_hdr.setSpacing(1)
        self._eyebrow = QLabel()
        self._eyebrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._eyebrow.setStyleSheet(
            "color: #d9b86c; font-size: 10.5px; font-weight: 700; letter-spacing: 2.2px;"
        )
        self._headline = QLabel()
        self._headline.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._headline.setStyleSheet(
            "color: #f6f8ff; font-size: 24px; font-weight: 700; letter-spacing: 0.4px;"
        )
        hero_hdr.addWidget(self._eyebrow)
        hero_hdr.addWidget(self._headline)
        root.addLayout(hero_hdr)

        # ── Stacked Stage: 3D Carousel (0) / Grid View (1) ───────────────────
        self._stack = QStackedWidget()
        self._stack.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._carousel = CarouselStage(lang=self.lang, parent=self)
        self._carousel.index_changed.connect(self._on_carousel_index_changed)
        self._carousel.launch_requested.connect(self.open_port_workspace)
        self._carousel.cover_changed.connect(self._on_port_cover_changed)
        self._carousel.video_requested.connect(lambda port: self._open_gameplay_video(port))
        self._stack.addWidget(self._carousel)

        self._grid_scroll = QScrollArea()
        self._grid_scroll.setWidgetResizable(True)
        self._grid_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._grid_scroll.setStyleSheet(
            """
            QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }
            QScrollBar:vertical {
                background: rgba(10, 15, 26, 120);
                width: 8px;
                border-radius: 4px;
                margin: 4px 2px;
            }
            QScrollBar::handle:vertical {
                background: rgba(245, 197, 66, 130);
                border-radius: 4px;
                min-height: 28px;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
            """
        )
        self._grid_container = QWidget()
        self._grid_layout = QGridLayout(self._grid_container)
        self._grid_layout.setHorizontalSpacing(18)
        self._grid_layout.setVerticalSpacing(20)
        self._grid_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self._grid_layout.setContentsMargins(16, 14, 16, 20)
        self._grid_scroll.setWidget(self._grid_container)
        self._stack.addWidget(self._grid_scroll)

        root.addWidget(self._stack, 1)

        # ── Editorial Showcase Strip (Carousel Mode Only) ────────────────────
        self._info_strip = QFrame(self)
        self._info_strip.setObjectName("EditorialInfoStrip")
        self._info_strip.setStyleSheet(
            """
            QFrame#EditorialInfoStrip {
                background: rgba(11, 16, 28, 224);
                border: 1px solid rgba(255, 255, 255, 34);
                border-radius: 16px;
            }
            """
        )
        strip_lay = QHBoxLayout(self._info_strip)
        strip_lay.setContentsMargins(14, 11, 14, 11)
        strip_lay.setSpacing(16)

        # Zone 1: Clickable 16:9 YouTube Gameplay Preview
        self._video_preview = VideoPreviewWidget(self._info_strip)
        self._video_preview.clicked.connect(self._open_active_video)
        strip_lay.addWidget(self._video_preview, 0, Qt.AlignmentFlag.AlignVCenter)

        # Zone 2: Title + Stars + Spec Pills + Summary
        center_col = QVBoxLayout()
        center_col.setSpacing(5)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title_row.setContentsMargins(0, 0, 0, 0)

        self._strip_title = QLabel()
        self._strip_title.setStyleSheet("color: #f6f8ff; font-size: 15px; font-weight: 800;")
        title_row.addWidget(self._strip_title)

        self._strip_stars_lbl = QLabel()
        self._strip_stars_lbl.setStyleSheet(
            "background: rgba(245, 197, 66, 36); color: #fde68a;"
            "border: 1px solid rgba(245, 197, 66, 155); border-radius: 9px;"
            "padding: 2px 8px; font-size: 11px; font-weight: 700;"
        )
        self._strip_stars_lbl.hide()
        title_row.addWidget(self._strip_stars_lbl)

        self._strip_origin_lbl = QLabel()
        self._strip_origin_lbl.setObjectName("stripOriginBadge")
        title_row.addWidget(self._strip_origin_lbl)
        title_row.addStretch(1)
        center_col.addLayout(title_row)

        specs_row = QHBoxLayout()
        specs_row.setSpacing(6)
        specs_row.setContentsMargins(0, 0, 0, 0)
        spec_css = (
            "background: rgba(45, 108, 223, 38); color: #d8e6ff;"
            "border: 1px solid rgba(90, 145, 255, 105); border-radius: 8px;"
            "padding: 2px 8px; font-size: 10.5px; font-weight: 700;"
        )
        self._strip_res_pill = QLabel()
        self._strip_res_pill.setStyleSheet(spec_css)
        self._strip_fps_pill = QLabel()
        self._strip_fps_pill.setStyleSheet(spec_css)
        self._strip_pkg_pill = QLabel(".ffpkg UFS2")
        self._strip_pkg_pill.setStyleSheet(spec_css)
        specs_row.addWidget(self._strip_res_pill)
        specs_row.addWidget(self._strip_fps_pill)
        specs_row.addWidget(self._strip_pkg_pill)
        specs_row.addStretch(1)
        center_col.addLayout(specs_row)

        self._strip_summary = QLabel()
        self._strip_summary.setWordWrap(True)
        self._strip_summary.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._strip_summary.setStyleSheet("color: #b7c8e3; font-size: 12px;")
        center_col.addWidget(self._strip_summary, 1)
        strip_lay.addLayout(center_col, 3)

        # Zone 3: Gold-dot Highlights + Video / Repository Action Buttons
        right_col = QVBoxLayout()
        right_col.setSpacing(3)
        self._strip_hl_rows: list[tuple[QWidget, QLabel]] = []
        for _ in range(4):
            hl_row_w = QWidget(self._info_strip)
            hl_row_lay = QHBoxLayout(hl_row_w)
            hl_row_lay.setContentsMargins(0, 0, 0, 0)
            hl_row_lay.setSpacing(6)
            dot_lbl = QLabel("●")
            dot_lbl.setStyleSheet("color: #f5c542; font-size: 9px;")
            dot_lbl.setFixedWidth(10)
            txt_lbl = QLabel()
            txt_lbl.setStyleSheet("color: #d6e2f5; font-size: 11px;")
            hl_row_lay.addWidget(dot_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            hl_row_lay.addWidget(txt_lbl, 1)
            right_col.addWidget(hl_row_w)
            self._strip_hl_rows.append((hl_row_w, txt_lbl))

        right_col.addStretch(1)
        actions_row = QHBoxLayout()
        actions_row.setSpacing(8)
        actions_row.addStretch(1)

        self._strip_video_btn = QPushButton("▶ PS5 Gameplay")
        self._strip_video_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._strip_video_btn.setStyleSheet(
            """
            QPushButton {
                background: rgba(220, 38, 38, 48);
                color: #fecaca;
                border: 1px solid rgba(239, 68, 68, 165);
                border-radius: 12px;
                padding: 5px 12px;
                font-size: 11.5px;
                font-weight: 700;
            }
            QPushButton:hover {
                background: rgba(220, 38, 38, 92);
                color: #ffffff;
                border-color: #f87171;
            }
            """
        )
        self._strip_video_btn.clicked.connect(self._open_active_video)
        actions_row.addWidget(self._strip_video_btn)

        self._strip_repo_btn = QPushButton("Repository ↗")
        self._strip_repo_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._strip_repo_btn.setStyleSheet(
            """
            QPushButton {
                background: rgba(255, 255, 255, 16);
                color: #dce7fa;
                border: 1px solid rgba(255, 255, 255, 42);
                border-radius: 12px;
                padding: 5px 12px;
                font-size: 11.5px;
                font-weight: 600;
            }
            QPushButton:hover {
                background: rgba(255, 255, 255, 32);
                border-color: rgba(245, 197, 66, 160);
                color: #ffffff;
            }
            """
        )
        self._strip_repo_btn.clicked.connect(self._open_active_repo)
        actions_row.addWidget(self._strip_repo_btn)
        right_col.addLayout(actions_row)
        strip_lay.addLayout(right_col, 2)

        root.addWidget(self._info_strip)

        # ── Pagination Dots ──────────────────────────────────────────────────
        dots_row = QHBoxLayout()
        dots_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dots_row.setSpacing(7)
        self._dots_layout = dots_row
        self._dots: list[QPushButton] = []
        root.addLayout(dots_row)

        # ── Bottom Status & Credit Bar ───────────────────────────────────────
        bottom = QHBoxLayout()
        bottom.setSpacing(10)

        self._status_label = QLabel()
        self._status_label.setStyleSheet("color: #9bb0cf; font-size: 11.5px;")
        self._status_label.setMinimumWidth(120)
        bottom.addWidget(self._status_label, 1)

        self._credit_lbl = QLabel("Developed by Cloudiny")
        self._credit_lbl.setStyleSheet("color: #889ab8; font-size: 11.5px; font-weight: 600;")
        bottom.addWidget(self._credit_lbl)

        self._site_btn = QPushButton("GitHub ↗")
        self._site_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._site_btn.setToolTip(GITHUB_PROFILE_URL)
        self._site_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #f5c542; border: none; font-size: 11.5px; font-weight: 700; }"
            "QPushButton:hover { color: #ffe082; text-decoration: underline; }"
        )
        self._site_btn.clicked.connect(lambda: webbrowser.open(active_profile_url()))
        bottom.addWidget(self._site_btn)

        self._coffee_btn = QPushButton("Buy Me a Coffee ↗")
        self._coffee_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._coffee_btn.setToolTip(SUPPORT_URL)
        self._coffee_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #ffdd00; border: none; font-size: 11.5px; font-weight: 700; }"
            "QPushButton:hover { color: #fff176; text-decoration: underline; }"
        )
        self._coffee_btn.clicked.connect(lambda: webbrowser.open(SUPPORT_URL))
        bottom.addWidget(self._coffee_btn)

        self._doctor_btn = QPushButton(t("doctor_btn"))
        self._doctor_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._doctor_btn.setToolTip(t("doctor_intro"))
        self._doctor_btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,0.06); color: #cbd5e1; border: 1px solid rgba(255,255,255,0.14); border-radius: 6px; padding: 2px 9px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(56,189,248,0.16); color: #e0f2fe; border-color: rgba(56,189,248,0.45); }"
        )
        self._doctor_btn.clicked.connect(self._open_doctor_dialog)
        bottom.addWidget(self._doctor_btn)

        self._lang_btn = QPushButton(get_language().upper())
        self._lang_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._lang_btn.setToolTip(t("lang_toggle_tooltip"))
        self._lang_btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,0.06); color: #94a3b8; border: 1px solid rgba(255,255,255,0.14); border-radius: 6px; padding: 2px 7px; font-size: 10.5px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(245,197,66,0.16); color: #fde68a; border-color: rgba(245,197,66,0.45); }"
        )
        self._lang_btn.clicked.connect(self._toggle_language)
        bottom.addWidget(self._lang_btn)

        root.addLayout(bottom)

        self._workspace = GameWorkspaceWidget(offline_preview=offline_preview, parent=self._root_stack)
        self._root_stack.addWidget(self._workspace)
        self._workspace.back_requested.connect(self.return_home)
        self._workspace.classic_builder_requested.connect(lambda p: self._launch_port_classic(p))
        self._workspace.cover_updated.connect(self._on_port_cover_changed)
        self._workspace.fullscreen_toggle_requested.connect(self._toggle_fullscreen)
        self._workspace.minimize_requested.connect(self.showMinimized)
        self._workspace.close_requested.connect(self.close)
        self._workspace.ps5_config_changed.connect(self._on_ps5_config_updated)
        self._workspace.ps5_version_deployed.connect(self._on_ps5_version_deployed)
        self._workspace.operation_started.connect(self._audio.play_start)
        self._workspace.operation_completed.connect(self._audio.play_complete)
        self._workspace.popup_opened.connect(self._audio.play_open)
        self._workspace.tab_switched.connect(self._audio.play_step)
        self._workspace.hints_changed.connect(self._on_workspace_hints_changed)
        self._workspace.engine_location_requested.connect(self._open_engine_location)

        # Smooth ambient glow interpolation timer (runs only while transitioning, 0% CPU idle!)
        self._bg_timer = QTimer(self)
        self._bg_timer.setInterval(16)
        self._bg_timer.timeout.connect(self._tick_ambient_bg)

        # Load bundled catalog immediately so first paint is instant
        entries, _ = load_catalog(prefer_live=False)
        self._set_catalog(entries)
        self._apply_translations()
        self._apply_view_mode()
        self._render_ps5_badge(self._ps5_cfg, connected=None)

        if not offline_preview:
            if self._ps5_cfg.host:
                self._start_ps5_probe(self._ps5_cfg)
            self._cat_loader = CatalogLoaderThread(self)
            self._track_bg_thread(self._cat_loader)
            self._cat_loader.loaded.connect(self._on_live_catalog)
            self._cat_loader.start()

            self._status_probe = StatusProbeThread(self)
            self._track_bg_thread(self._status_probe)
            self._status_probe.probed.connect(self._on_runtime_probed)
            self._status_probe.start()

            self._update_check = UpdateCheckThread(self)
            self._track_bg_thread(self._update_check)
            self._update_check.found.connect(self._on_update_found)
            self._update_check.start()

            self._stars_loader = StarsLoaderThread(self)
            self._track_bg_thread(self._stars_loader)
            self._stars_loader.loaded.connect(self._on_stars_loaded)
            self._stars_loader.start()

            self._port_updates_probe = PortUpdatesProbeThread(self._all_ports, self)
            self._track_bg_thread(self._port_updates_probe)
            self._port_updates_probe.probed.connect(self._on_port_updates_loaded)
            self._port_updates_probe.start()

            if (
                not self._ps5_cfg.host
                and not self._prefs.get("ps5_prompted")
                and not os.environ.get("PYTEST_CURRENT_TEST")
            ):
                QTimer.singleShot(450, self._prompt_ps5_first_run)
        else:
            self._on_runtime_probed(
                RuntimeStatus(
                    is_windows=True,
                    wsl_installed=True,
                    distro_ready=True,
                    sdk_ready=True,
                    rootfs_bundled=True,
                    sdk_bundled=True,
                    detail=f"{DISTRO} + ps5-kit-v1 ready",
                )
            )

    def _track_bg_thread(self, thread: Any) -> None:
        if not isinstance(thread, QThread):
            return
        if thread not in self._bg_threads:
            self._bg_threads.append(thread)
        thread.finished.connect(lambda t=thread: self._on_bg_thread_finished(t))

    def _on_bg_thread_finished(self, thread: QThread) -> None:
        if thread in self._bg_threads:
            self._bg_threads.remove(thread)

    def _load_window_icon(self) -> None:
        icon_p = Path(__file__).resolve().parent.parent / "assets" / "hub-icon.png"
        if icon_p.is_file():
            self.setWindowIcon(QIcon(str(icon_p)))

    @staticmethod
    def _version_pill_css(*, available: bool = False) -> str:
        if available:
            return (
                "QPushButton {"
                "  background: rgba(245, 197, 66, 38); color: #ffe082;"
                "  border: 1px solid rgba(245, 197, 66, 175); border-radius: 10px;"
                "  padding: 2px 10px; font-size: 11px; font-weight: 700;"
                "}"
                "QPushButton:hover {"
                "  background: rgba(245, 197, 66, 68); color: #ffffff; border-color: #f5c542;"
                "}"
            )
        return (
            "QPushButton {"
            "  background: rgba(255, 255, 255, 18); color: #a8bbd8;"
            "  border: 1px solid rgba(255, 255, 255, 34); border-radius: 10px;"
            "  padding: 2px 9px; font-size: 11px; font-weight: 700;"
            "}"
            "QPushButton:hover {"
            "  background: rgba(255, 255, 255, 32); color: #f5f8ff; border-color: rgba(245, 197, 66, 130);"
            "}"
        )

    @staticmethod
    def _pill_btn_css(*, accent: bool = False) -> str:
        if accent:
            return (
                "QPushButton {"
                "  background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #1d5cff, stop:1 #2f8cff);"
                "  color: #ffffff; border: 1px solid rgba(255,255,255,55);"
                "  border-radius: 16px; padding: 7px 14px; font-size: 12px; font-weight: 700;"
                "}"
                "QPushButton:hover {"
                "  background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #2c6bff, stop:1 #459eff);"
                "}"
            )
        return (
            "QPushButton {"
            "  background: rgba(15, 22, 38, 210); color: #dce7fa;"
            "  border: 1px solid rgba(255,255,255,36); border-radius: 16px;"
            "  padding: 7px 13px; font-size: 12px; font-weight: 600;"
            "}"
            "QPushButton:hover {"
            "  background: rgba(28, 40, 66, 230); border-color: rgba(245,197,66,145); color: #ffffff;"
            "}"
        )

    def _apply_translations(self) -> None:
        self._eyebrow.setText(t("eyebrow"))
        self._headline.setText(t("headline"))
        self._search.setPlaceholderText(t("search_placeholder"))
        self._status_label.setText(t("footer_ready"))
        self._view_btn.setText(t("view_grid") if self._view_mode == "carousel" else t("view_carousel"))
        if hasattr(self, "_minimize_btn"):
            self._minimize_btn.setToolTip(t("minimize_tip"))
        self._fullscreen_btn.setToolTip(t("fullscreen_tip"))
        self._close_btn.setToolTip(t("close_tip"))
        self._carousel.set_lang("en")
        for card in self._grid_cards:
            card.set_lang("en")
        self._update_active_summary()
        if self._runtime_status is not None:
            self._render_wsl_badge(self._runtime_status)
        self._refresh_mirror_badge()
        self._update_tier_buttons()
        if hasattr(self, "_workspace") and hasattr(self._workspace, "apply_language"):
            self._workspace.apply_language()

    def _set_tier_filter(self, tier: str) -> None:
        norm = tier if tier in ("all", "official", "community") else "all"
        if self._tier_filter == norm:
            return
        self._tier_filter = norm
        self._audio.play_step()
        self._apply_filter()

    def _update_tier_buttons(self) -> None:
        if not hasattr(self, "_tier_btns"):
            return
        off_cnt = sum(1 for p in self._all_ports if not p.is_community)
        com_cnt = sum(1 for p in self._all_ports if p.is_community)
        labels = {
            "all": f"{t('filter_all')} ({len(self._all_ports)})" if self._all_ports else t("filter_all"),
            "official": f"{t('filter_official')} ({off_cnt})" if off_cnt else t("filter_official"),
            "community": f"{t('filter_community')} ({com_cnt})",
        }
        for key, btn in self._tier_btns.items():
            btn.setText(labels[key])
            active = key == self._tier_filter
            if active:
                accent_bd = "#2dd4bf" if key == "community" else "#f5c542"
                accent_fg = "#ccfbf1" if key == "community" else "#fde68a"
                accent_bg = "rgba(20, 184, 166, 48)" if key == "community" else "rgba(245, 197, 66, 36)"
                btn.setStyleSheet(
                    f"QPushButton {{ background: {accent_bg}; color: {accent_fg}; "
                    f"border: 1px solid {accent_bd}; border-radius: 13px; "
                    f"padding: 5px 10px; font-size: 11px; font-weight: 800; }}"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton { background: rgba(15, 22, 38, 190); color: #9fb3d4; "
                    "border: 1px solid rgba(255,255,255,28); border-radius: 13px; "
                    "padding: 5px 10px; font-size: 11px; font-weight: 700; }"
                    "QPushButton:hover { color: #ffffff; border-color: rgba(255,255,255,75); }"
                )

    def _refresh_mirror_badge(self) -> None:
        mirror = get_fallback_mirror()
        if mirror:
            self._mirror_btn.setText(t("fallback_mirror_badge", mirror=mirror))
            self._mirror_btn.setToolTip(t("fallback_mirror_tip", mirror=mirror))
            self._mirror_btn.setVisible(True)
            self._site_btn.setText(f"{mirror} ↗")
            self._site_btn.setToolTip(CODEBERG_PROFILE_URL)
        else:
            self._mirror_btn.setVisible(False)
            self._site_btn.setText("GitHub ↗")
            self._site_btn.setToolTip(GITHUB_PROFILE_URL)
        if hasattr(self, "_workspace") and hasattr(self._workspace, "refresh_mirror_badge"):
            self._workspace.refresh_mirror_badge()

    def _prompt_ps5_first_run(self) -> None:
        if self._ps5_cfg.host or self._offline_preview:
            return
        save_prefs(ps5_prompted=True)
        self._prefs["ps5_prompted"] = True
        self._on_ps5_btn_clicked()

    def _apply_view_mode(self) -> None:
        is_grid = self._view_mode == "grid"
        self._stack.setCurrentIndex(1 if is_grid else 0)
        self._info_strip.setVisible(not is_grid)
        for dot in self._dots:
            dot.setVisible(not is_grid)
        if is_grid and self._filtered_ports:
            self._rebuild_grid()
        elif not is_grid:
            for c in self._grid_cards:
                c._art_cache = None
                c._fg_cache = None
        self._apply_translations()

    def _toggle_audio(self) -> None:
        new_state = not self._audio.enabled
        self._audio.set_enabled(new_state)
        self._audio_btn.setText("🔊" if new_state else "🔇")
        save_prefs(audio_enabled=new_state)
        if new_state:
            self._audio.play_step()

    def _toggle_view_mode(self) -> None:
        self._view_mode = "grid" if self._view_mode == "carousel" else "carousel"
        save_prefs(view_mode=self._view_mode)
        self._apply_view_mode()
        self._audio.play_step()

    def _load_cached_thumbs(self) -> None:
        for port in self._all_ports:
            if not port.youtube_id:
                continue
            p = youtube_thumb_cache_path(port.youtube_id)
            if p is not None and p.is_file():
                self._thumbs_by_port[port.id] = p

    def _sync_card_metadata(self, card: TiltCardWidget) -> None:
        stars = self._stars_by_repo.get(card.port.repo.lower()) if card.port.repo else None
        card.set_star_count(stars)
        thumb = self._thumbs_by_port.get(card.port.id)
        if thumb is not None:
            card.set_video_thumb(thumb)
        upd = self._port_updates.get(card.port.id)
        ps5_ver = self._ps5_installed_versions.get(card.port.title_id)
        ps5_mode = self._ps5_installed_modes.get(card.port.title_id)
        if upd and upd.get("is_newer") == "1":
            card.set_update_info(
                upd.get("tag"),
                upd.get("mode", "unknown"),
                latest_tag=upd.get("tag"),
                ps5_version=ps5_ver,
                ps5_install_mode=ps5_mode,
            )
        elif upd and upd.get("tag"):
            card.set_update_info(
                None,
                upd.get("mode", "unknown"),
                latest_tag=upd.get("tag"),
                ps5_version=ps5_ver,
                ps5_install_mode=ps5_mode,
            )
        else:
            card.set_update_info(
                None,
                "unknown",
                latest_tag=None,
                ps5_version=ps5_ver,
                ps5_install_mode=ps5_mode,
            )

    def _effective_update_info(self, port: PortEntry | None) -> dict[str, str] | None:
        if port is None:
            return None
        upd = self._port_updates.get(port.id)
        if not upd or not upd.get("tag"):
            return None
        merged = dict(upd)
        latest = merged["tag"]
        ps5_ver = self._ps5_installed_versions.get(port.title_id)
        if ps5_ver == "installed" or (ps5_ver and is_newer_version(latest, ps5_ver)):
            merged["is_newer"] = "1"
        elif ps5_ver and not is_newer_version(latest, ps5_ver):
            merged["is_newer"] = "0"
        return merged

    def _on_port_updates_loaded(self, updates: dict) -> None:
        self._refresh_mirror_badge()
        if not updates:
            return
        self._port_updates.update(updates)
        self._sync_all_cards_metadata()
        # Update active workspace banner immediately if a port is open.
        try:
            cur_port = self._workspace._port
            if cur_port is not None:
                self._workspace.set_port_update_info(self._effective_update_info(cur_port))
        except Exception:
            pass

    def _sync_all_cards_metadata(self) -> None:
        for card in self._carousel._cards:
            self._sync_card_metadata(card)
        for card in self._grid_cards:
            self._sync_card_metadata(card)

    def _on_stars_loaded(self, stars: dict[str, int]) -> None:
        self._refresh_mirror_badge()
        if not stars:
            return
        self._stars_by_repo.update({str(k).lower(): int(v) for k, v in stars.items()})
        self._sync_all_cards_metadata()
        self._update_active_summary()

    def _on_thumb_ready(self, port_id: str, path: object) -> None:
        if not isinstance(path, Path):
            return
        self._thumbs_by_port[port_id] = path
        c = self._carousel.card_for_port(port_id)
        if c is not None:
            c.set_video_thumb(path)
        for gc in self._grid_cards:
            if gc.port.id == port_id:
                gc.set_video_thumb(path)
        active = self._carousel.active_port()
        if active is not None and active.id == port_id:
            self._update_active_summary()

    def _on_live_catalog(self, entries: list[PortEntry], is_live: bool) -> None:
        self._refresh_mirror_badge()
        if entries and is_live:
            active = self._carousel.active_port()
            self._set_catalog(entries, keep_id=active.id if active else None)

    def _set_catalog(self, entries: list[PortEntry], keep_id: str | None = None) -> None:
        self._all_ports = list(entries)
        self._load_cached_thumbs()
        self._apply_filter(keep_id=keep_id)
        if not self._offline_preview:
            if self._thumbs_loader is not None and self._thumbs_loader.isRunning():
                self._thumbs_loader.requestInterruption()
                self._thumbs_loader.wait(500)
            self._thumbs_loader = ThumbsLoaderThread(self._all_ports, self)
            self._track_bg_thread(self._thumbs_loader)
            self._thumbs_loader.thumb_ready.connect(self._on_thumb_ready)
            self._thumbs_loader.start()

    def _apply_filter(self, _text: str = "", *, keep_id: str | None = None) -> None:
        self._filtered_ports = filter_ports(self._all_ports, self._search.text(), tier=self._tier_filter)
        self._update_tier_buttons()
        self._carousel.set_ports(self._filtered_ports, keep_id=keep_id)
        self._rebuild_grid()
        self._sync_all_cards_metadata()
        self._rebuild_dots()
        self._update_active_summary()

    def _rebuild_grid(self) -> None:
        for card in self._grid_cards:
            card.deleteLater()
        self._grid_cards.clear()
        vp_w = self._grid_scroll.viewport().width() if self._grid_scroll.viewport() is not None else 0
        avail_w = max(vp_w, self.width() - 32, 960)
        if avail_w >= 1400:
            cols = 5
        elif avail_w >= 1080:
            cols = 4
        else:
            cols = 3
        spacing = 10
        card_w = max(255, min(480, (avail_w - (cols - 1) * spacing - 36) // cols))
        card_h = int(round(card_w * 1.32))
        self._grid_layout.setHorizontalSpacing(spacing)
        self._grid_layout.setVerticalSpacing(14)
        for idx, port in enumerate(self._filtered_ports):
            card = TiltCardWidget(
                port, lang=self.lang, compact=False, grid_mode=True, parent=self._grid_container
            )
            card.setFixedSize(card_w, card_h)
            card.launch_requested.connect(self.open_port_workspace)
            card.clicked.connect(lambda p: self.open_port_workspace(p))
            card.cover_changed.connect(self._on_port_cover_changed)
            self._sync_card_metadata(card)
            self._grid_layout.addWidget(card, idx // cols, idx % cols, Qt.AlignmentFlag.AlignCenter)
            self._grid_cards.append(card)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._view_mode == "grid" and self._filtered_ports:
            self._rebuild_grid()

    def _rebuild_dots(self) -> None:
        for dot in self._dots:
            self._dots_layout.removeWidget(dot)
            dot.deleteLater()
        self._dots.clear()
        for idx in range(len(self._filtered_ports)):
            btn = QPushButton()
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, i=idx: self._carousel.set_index(i))
            self._dots_layout.addWidget(btn)
            self._dots.append(btn)
        self._style_dots()

    def _style_dots(self) -> None:
        active_idx = self._carousel._index if self._filtered_ports else -1
        for idx, dot in enumerate(self._dots):
            if idx == active_idx:
                dot.setFixedSize(28, 7)
                dot.setStyleSheet(
                    "QPushButton { background: #f5c542; border: none; border-radius: 3.5px; }"
                )
            else:
                dot.setFixedSize(8, 7)
                dot.setStyleSheet(
                    "QPushButton { background: rgba(255,255,255,58); border: none; border-radius: 3.5px; }"
                    "QPushButton:hover { background: rgba(255,255,255,140); }"
                )
            dot.setVisible(self._view_mode == "carousel")

    def _on_carousel_index_changed(self, _idx: int) -> None:
        self._style_dots()
        self._update_active_summary()
        if self.isVisible():
            self._audio.play_step()

    def _update_active_summary(self) -> None:
        port = self._carousel.active_port()
        if port is None:
            self._video_preview.setVisible(False)
            self._strip_title.setText(
                t("community_empty") if self._tier_filter == "community" and not self._search.text().strip() else STRINGS["no_matches"]
            )
            self._strip_stars_lbl.setVisible(False)
            self._strip_origin_lbl.setVisible(False)
            self._strip_res_pill.setVisible(False)
            self._strip_fps_pill.setVisible(False)
            self._strip_pkg_pill.setVisible(False)
            self._strip_summary.setText("")
            for row_w, _ in self._strip_hl_rows:
                row_w.setVisible(False)
            self._strip_video_btn.setVisible(False)
            self._strip_repo_btn.setVisible(False)
            return

        self._target_accent = _color(port.accent, "#1a75ff")
        self._target_accent2 = _color(port.accent2, "#f5c542")
        if not self._bg_timer.isActive():
            self._bg_timer.start()

        has_yt = bool(port.youtube_id)
        self._video_preview.set_preview(port, self._thumbs_by_port.get(port.id))
        self._video_preview.setVisible(has_yt)
        self._strip_video_btn.setVisible(has_yt)
        self._strip_repo_btn.setVisible(bool(port.repo))

        self._strip_title.setText(port.name)
        stars = self._stars_by_repo.get(port.repo.lower()) if port.repo else None
        if stars is not None:
            self._strip_stars_lbl.setText(f"★ {stars}")
            self._strip_stars_lbl.setVisible(True)
        else:
            self._strip_stars_lbl.setVisible(False)

        if port.is_community:
            self._strip_origin_lbl.setText(f"◆ {t('origin_community', author=port.author)}")
            self._strip_origin_lbl.setStyleSheet(
                "background: rgba(20, 184, 166, 38); color: #5eead4;"
                "border: 1px solid rgba(45, 212, 191, 165); border-radius: 9px;"
                "padding: 2px 9px; font-size: 11px; font-weight: 700;"
            )
        else:
            self._strip_origin_lbl.setText(f"★ {t('origin_official')}")
            self._strip_origin_lbl.setStyleSheet(
                "background: rgba(245, 197, 66, 24); color: #fde68a;"
                "border: 1px solid rgba(245, 197, 66, 120); border-radius: 9px;"
                "padding: 2px 9px; font-size: 11px; font-weight: 700;"
            )
        self._strip_origin_lbl.setVisible(True)

        self._strip_res_pill.setText(port.resolution)
        self._strip_res_pill.setVisible(bool(port.resolution))
        self._strip_fps_pill.setText(port.fps)
        self._strip_fps_pill.setVisible(bool(port.fps))
        self._strip_pkg_pill.setVisible("ffpkg" in port.badges)
        self._strip_summary.setText(port.summary_en or port.summary_es)

        highlights = port.highlights_en or port.highlights_es
        for idx, (row_w, txt_lbl) in enumerate(self._strip_hl_rows):
            if idx < len(highlights):
                txt_lbl.setText(highlights[idx])
                txt_lbl.setToolTip(highlights[idx])
                row_w.setVisible(True)
            else:
                row_w.setVisible(False)

    def _open_active_video(self) -> None:
        port = self._carousel.active_port()
        if port is not None:
            self._open_gameplay_video(port)

    def _open_active_repo(self) -> None:
        port = self._carousel.active_port()
        if port is not None and port.repo:
            if port.is_community:
                if get_fallback_mirror() == "Codeberg" and port.fallback_repo:
                    webbrowser.open(f"{CODEBERG_BASE_URL}/{port.fallback_repo}")
                else:
                    webbrowser.open(f"https://github.com/{port.repo}")
            else:
                webbrowser.open(active_repo_url(port.repo))

    def _open_gameplay_video(self, port: PortEntry) -> None:
        yt_id = (port.youtube_id or "").strip()
        if not yt_id or youtube_thumb_cache_path(yt_id) is None:
            return
        watch_url = f"https://www.youtube.com/watch?v={yt_id}"
        try:
            from PyQt6.QtCore import QUrl
            from PyQt6.QtWebEngineWidgets import QWebEngineView
        except ImportError:
            webbrowser.open(watch_url)
            return

        dlg = QDialog(self)
        dlg.setProperty("_hub_no_open_sfx", True)
        dlg.setWindowTitle(f"{port.name} — PS5 Hardware Capture")
        dlg.resize(920, 560)
        dlg.setStyleSheet("QDialog { background: #070b14; color: #f5f8ff; }")
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        lbl = QLabel(f"{port.name} ({port.title_id}) — PS5 Gameplay")
        lbl.setStyleSheet("color: #f5f8ff; font-size: 13px; font-weight: 700;")
        open_yt = QPushButton("Open in YouTube ↗")
        open_yt.setCursor(Qt.CursorShape.PointingHandCursor)
        open_yt.setStyleSheet(self._pill_btn_css())
        open_yt.clicked.connect(lambda: webbrowser.open(watch_url))
        hdr.addWidget(lbl, 1)
        hdr.addWidget(open_yt)
        lay.addLayout(hdr)

        view = QWebEngineView(dlg)
        view.setUrl(QUrl(f"https://www.youtube.com/embed/{yt_id}?autoplay=1&rel=0"))
        lay.addWidget(view, 1)
        self._audio.set_video_paused(True)
        try:
            dlg.exec()
        finally:
            self._audio.set_video_paused(False)

    def _tick_ambient_bg(self) -> None:
        # Smoothly blend window backdrop glow towards active card's palette, then stop timer
        if (
            abs(self._bg_accent.red() - self._target_accent.red()) <= 1
            and abs(self._bg_accent.green() - self._target_accent.green()) <= 1
            and abs(self._bg_accent.blue() - self._target_accent.blue()) <= 1
            and abs(self._bg_accent2.red() - self._target_accent2.red()) <= 1
            and abs(self._bg_accent2.green() - self._target_accent2.green()) <= 1
            and abs(self._bg_accent2.blue() - self._target_accent2.blue()) <= 1
        ):
            self._bg_accent = QColor(self._target_accent)
            self._bg_accent2 = QColor(self._target_accent2)
            self._bg_timer.stop()
            return
        self._bg_accent = _blend(self._bg_accent, self._target_accent, 0.16)
        self._bg_accent2 = _blend(self._bg_accent2, self._target_accent2, 0.16)
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        rect = self.rect()
        rw, rh = max(1, rect.width()), max(1, rect.height())
        # Cache ambient radial gradient at half-res so 3D card hover repaints stay instant & low-CPU.
        bg_key = (rw // 2, rh // 2, self._bg_accent.rgb(), self._bg_accent2.rgb())
        if self._bg_cache_pm is None or self._bg_cache_key != bg_key:
            bw, bh = max(64, rw // 2), max(64, rh // 2)
            pm = QPixmap(bw, bh)
            pm.fill(QColor("#060912"))
            bp = QPainter(pm)
            cx = bw * 0.5
            cy = bh * 0.44
            rad = max(bw, bh) * 0.58
            g1 = QRadialGradient(QPointF(cx, cy), rad)
            c1 = QColor(self._bg_accent)
            c1.setAlpha(64)
            c2 = QColor(self._bg_accent2)
            c2.setAlpha(24)
            g1.setColorAt(0.0, c1)
            g1.setColorAt(0.42, c2)
            g1.setColorAt(1.0, QColor(6, 9, 18, 0))
            bp.fillRect(0, 0, bw, bh, g1)
            bp.end()
            self._bg_cache_pm = pm
            self._bg_cache_key = bg_key

        p.drawPixmap(rect, self._bg_cache_pm)

        # Subtle top header hairline separator
        p.setPen(QPen(QColor(255, 255, 255, 18), 1.0))
        p.drawLine(0, 72, rw, 72)
        p.end()

    def _on_runtime_probed(self, status: RuntimeStatus) -> None:
        self._runtime_status = status
        self._render_wsl_badge(status)
        self._workspace.set_runtime_status(status)

    def _render_wsl_badge(self, status: RuntimeStatus) -> None:
        if not status.is_windows:
            if status.sdk_ready:
                dot, bg, bd = "#38d39f", "rgba(56, 211, 159, 26)", "rgba(56, 211, 159, 145)"
            else:
                dot, bg, bd = "#f5c542", "rgba(245, 197, 66, 22)", "rgba(245, 197, 66, 135)"
        elif status.distro_ready and status.sdk_ready:
            dot, bg, bd = "#38d39f", "rgba(56, 211, 159, 26)", "rgba(56, 211, 159, 145)"
        elif status.wsl_installed:
            dot, bg, bd = "#f5c542", "rgba(245, 197, 66, 22)", "rgba(245, 197, 66, 135)"
        else:
            dot, bg, bd = "#ff6b6b", "rgba(255, 107, 107, 22)", "rgba(255, 107, 107, 135)"
        self._wsl_btn.setText("● Kit")
        self._wsl_btn.setToolTip(status.detail)
        self._wsl_btn.setStyleSheet(
            f"QPushButton {{"
            f"  background: {bg}; color: {dot};"
            f"  border: 1px solid {bd}; border-radius: 14px;"
            f"  padding: 5px 10px; font-size: 11px; font-weight: 800;"
            f"}}"
            f"QPushButton:hover {{ background: rgba(24, 34, 56, 235); border-color: {dot}; }}"
        )

    def _on_wsl_badge_clicked(self) -> None:
        if self._runtime_status is None:
            return
        if self._active_worker is not None and self._active_worker.isRunning():
            return
        if self._runtime_status.distro_ready and self._runtime_status.sdk_ready:
            if engine_location_supported():
                box = QMessageBox(self)
                box.setWindowTitle(APP_NAME)
                box.setText(self._runtime_status.detail)
                box.setIcon(QMessageBox.Icon.Information)
                change_btn = box.addButton("Change Engine Drive...", QMessageBox.ButtonRole.ActionRole)
                box.addButton(QMessageBox.StandardButton.Ok)
                box.exec()
                if box.clickedButton() == change_btn:
                    self._open_engine_location()
                return
            QMessageBox.information(self, APP_NAME, self._runtime_status.detail)
            return
        tr = STRINGS
        if self._runtime_status.is_windows:
            if engine_location_supported():
                box = QMessageBox(self)
                box.setWindowTitle(tr["prepare_wsl_title"])
                box.setText(tr["prepare_wsl_msg"])
                box.setIcon(QMessageBox.Icon.Question)
                change_btn = box.addButton("Change Engine Drive...", QMessageBox.ButtonRole.ActionRole)
                yes_btn = box.addButton(QMessageBox.StandardButton.Yes)
                box.addButton(QMessageBox.StandardButton.No)
                box.exec()
                if box.clickedButton() == change_btn:
                    self._open_engine_location()
                    return
                if box.clickedButton() != yes_btn:
                    return
            else:
                reply = QMessageBox.question(self, tr["prepare_wsl_title"], tr["prepare_wsl_msg"])
                if reply != QMessageBox.StandardButton.Yes:
                    return
        else:
            title, msg = tr["prepare_linux_sdk_title"], tr["prepare_linux_sdk_msg"]
            reply = QMessageBox.question(self, title, msg)
            if reply != QMessageBox.StandardButton.Yes:
                return
        worker = PrepareRuntimeWorker(self)
        worker.progress.connect(lambda p, m: self._status_label.setText(f"[{p}%] {m}"))
        worker.finished_ok.connect(self._on_runtime_prepared)
        worker.failed.connect(lambda err: self._on_launch_error(None, err))
        self._active_worker = worker
        worker.start()

    def _engine_build_running(self) -> bool:
        if self._workspace.is_write_busy():
            return True
        return self._active_worker is not None and self._active_worker.isRunning()

    def _toggle_language(self) -> None:
        nxt = "es" if get_language() == "en" else "en"
        set_language(nxt)
        self._lang_btn.setText(nxt.upper())
        self._lang_btn.setToolTip(t("lang_toggle_tooltip"))
        self._doctor_btn.setText(t("doctor_btn"))
        self._doctor_btn.setToolTip(t("doctor_intro"))
        self._apply_translations()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and not self.isFullScreen()
            and event.position().y() <= 72.0
        ):
            wh = self.windowHandle()
            if wh is not None and wh.startSystemMove():
                event.accept()
                return
            self._drag_window_pos = event.globalPosition() - QPointF(self.frameGeometry().topLeft())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_window_pos is not None and not self.isFullScreen():
            delta = event.globalPosition() - self._drag_window_pos
            self.move(int(delta.x()), int(delta.y()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_window_pos = None
        super().mouseReleaseEvent(event)

    def _open_doctor_dialog(self) -> None:
        from PyQt6.QtWidgets import QDialog, QTextBrowser

        self._audio.play_popup()
        dlg = QDialog(self)
        dlg.setWindowTitle(t("doctor_title"))
        dlg.resize(560, 400)
        dlg.setStyleSheet(
            "QDialog { background: #0b101b; color: #e2e8f0; }"
            "QLabel { color: #cbd5e1; }"
            "QTextBrowser { background: #101827; color: #e2e8f0; border: 1px solid rgba(255,255,255,0.10); border-radius: 8px; padding: 10px; font-size: 12.5px; }"
            "QPushButton { background: #1e293b; color: #f1f5f9; border: 1px solid rgba(255,255,255,0.16); border-radius: 7px; padding: 6px 14px; font-weight: 700; }"
            "QPushButton:hover { background: #334155; }"
        )
        lay = QVBoxLayout(dlg)
        intro = QLabel(t("doctor_intro"))
        intro.setWordWrap(True)
        lay.addWidget(intro)

        view = QTextBrowser()
        lay.addWidget(view, 1)

        latest_md: list[str] = [""]

        def _populate() -> None:
            ps5_host = ""
            ps5_port = 2121
            try:
                cfg = self._workspace.ps5_config()
                ps5_host = cfg.host
                ps5_port = cfg.port
            except Exception:
                pass
            report = run_environment_doctor(
                ps5_host=ps5_host,
                ps5_port=ps5_port,
                check_ps5_ftp=bool(ps5_host),
            )
            latest_md[0] = report.to_markdown()
            color_map = {"ok": "#34d399", "warn": "#fbbf24", "fail": "#f87171"}
            rows = []
            for it in report.items:
                col = color_map.get(it.status, "#cbd5e1")
                hint = f"<br><span style='color:#94a3b8;'>→ {it.fix_hint}</span>" if it.fix_hint else ""
                rows.append(
                    f"<p style='margin:6px 0;'><b style='color:{col};'>[{it.status.upper()}]</b> "
                    f"<b>{it.label}:</b> {it.detail}{hint}</p>"
                )
            view.setHtml("".join(rows))

        btns = QHBoxLayout()
        refresh_btn = QPushButton(t("doctor_refresh"))
        copy_btn = QPushButton(t("doctor_copy"))
        close_btn = QPushButton(t("close"))
        refresh_btn.clicked.connect(_populate)

        def _copy() -> None:
            app = QApplication.instance()
            if app is not None and latest_md[0]:
                app.clipboard().setText(latest_md[0])
                copy_btn.setText(t("doctor_copied"))

        copy_btn.clicked.connect(_copy)
        close_btn.clicked.connect(dlg.accept)
        btns.addWidget(refresh_btn)
        btns.addWidget(copy_btn)
        btns.addStretch(1)
        btns.addWidget(close_btn)
        lay.addLayout(btns)

        _populate()
        dlg.exec()

    def _open_engine_location(self) -> None:
        """Show the Windows-only "Build Engine Location..." dialog (move the WSL disk)."""
        if not engine_location_supported():
            return
        from hub.engine_location import EngineLocationDialog

        self._audio.play_popup()
        dlg = EngineLocationDialog(self, is_build_running=self._engine_build_running)
        dlg.exec()
        self._on_runtime_prepared(self._status_label.text())
        try:
            self._workspace._refresh_preflight_estimate()
        except Exception:
            pass

    def _on_runtime_prepared(self, msg: str) -> None:
        self._status_label.setText(msg)
        self._status_probe = StatusProbeThread(self)
        self._track_bg_thread(self._status_probe)
        self._status_probe.probed.connect(self._on_runtime_probed)
        self._status_probe.start()

    def _pick_local_appimage(self) -> None:
        self._audio.play_open()
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Linux PS5 Builder .AppImage",
            str(Path.home()),
            "Linux AppImage (*.AppImage *.appimage);;All Files (*)",
        )
        if path:
            self._start_launch_worker(port=None, local_appimage=Path(path))

    def _show_wip_port_dialog(self, port: PortEntry) -> None:
        """Show a styled modal notice for ports still marked as Release Soon (WIP)."""
        msg = f"{port.name} ({port.title_id or 'PS5'}) is currently Work in Progress (Release Soon)."
        self._status_label.setText(msg)
        self._audio.play_popup()
        from PyQt6.QtWidgets import QDialog

        a = _color(port.accent, "#38bdf8")
        a2 = _color(port.accent2, "#f5c542")
        dlg = QDialog(self)
        dlg.setWindowTitle(f"{port.name} — Work in Progress")
        dlg.setModal(True)
        dlg.setFixedWidth(440)
        dlg.setStyleSheet(
            f"QDialog {{ background: #0c1222; border: 1.5px solid rgba({a2.red()}, {a2.green()}, {a2.blue()}, 190); "
            "border-radius: 14px; color: #eef4ff; }}"
        )
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(24, 22, 24, 20)
        lay.setSpacing(12)

        badge_row = QHBoxLayout()
        badge_row.setSpacing(8)
        if port.title_id:
            tid_lbl = QLabel(port.title_id, dlg)
            tid_lbl.setStyleSheet(
                "background: rgba(15, 23, 42, 235); color: #e2e8f0; "
                "border: 1px solid rgba(255,255,255,45); border-radius: 9px; "
                "padding: 3px 10px; font-family: 'DejaVu Sans Mono', monospace; font-size: 11px; font-weight: 800;"
            )
            badge_row.addWidget(tid_lbl)
        wip_lbl = QLabel("WIP · RELEASE SOON", dlg)
        wip_lbl.setStyleSheet(
            "background: rgba(120, 86, 20, 230); color: #fef08a; "
            "border: 1px solid rgba(245, 197, 66, 200); border-radius: 9px; "
            "padding: 3px 10px; font-size: 11px; font-weight: 800;"
        )
        badge_row.addWidget(wip_lbl)
        badge_row.addStretch(1)
        lay.addLayout(badge_row)

        title_lbl = QLabel(port.name, dlg)
        title_lbl.setWordWrap(True)
        title_lbl.setStyleSheet("color: #ffffff; font-size: 18px; font-weight: 800; background: transparent;")
        lay.addWidget(title_lbl)

        body_lbl = QLabel(
            "This PlayStation 5 static recompilation is currently <b>Work in Progress</b> "
            "and does not have a public release yet.<br><br>"
            "As soon as the port is ready and published, it will unlock automatically right here "
            "in <b>PS5RecompHub</b>.",
            dlg,
        )
        body_lbl.setWordWrap(True)
        body_lbl.setStyleSheet("color: #cbd5e1; font-size: 12.5px; line-height: 1.45; background: transparent;")
        lay.addWidget(body_lbl)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        ok_btn = QPushButton("Got it", dlg)
        ok_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ok_btn.setStyleSheet(
            f"QPushButton {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {a.name()}, stop:1 {a2.name()}); "
            "color: #080d18; border: none; border-radius: 10px; padding: 8px 22px; font-size: 12.5px; font-weight: 800; }"
            "QPushButton:hover { border: 1px solid #ffffff; }"
        )
        ok_btn.clicked.connect(dlg.accept)
        btn_row.addWidget(ok_btn)
        lay.addLayout(btn_row)
        if os.environ.get("PYTEST_CURRENT_TEST"):
            dlg.close()
            return
        dlg.exec()

    def _confirm_community_port_dialog(self, port: PortEntry) -> bool:
        """Show a one-time third-party disclaimer before opening a Community Port."""
        if is_community_port_acknowledged(port.id):
            return True
        self._audio.play_popup()
        from PyQt6.QtWidgets import QDialog

        dlg = QDialog(self)
        dlg.setObjectName("communityNoticeDialog")
        dlg.setWindowTitle(f"{port.name} — {t('community_notice_title')}")
        dlg.setModal(True)
        dlg.setFixedWidth(480)
        dlg.setStyleSheet(
            "QDialog { background: #0c1220; color: #f5f8ff; border: 1px solid rgba(45, 212, 191, 140); border-radius: 14px; }"
            "QLabel { color: #d6e2f5; background: transparent; }"
        )
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)

        badge = QLabel(f"◆  {t('origin_community', author=port.author).upper()}")
        badge.setStyleSheet(
            "background: rgba(20, 184, 166, 44); color: #5eead4;"
            "border: 1px solid rgba(45, 212, 191, 180); border-radius: 10px;"
            "padding: 4px 10px; font-size: 11px; font-weight: 800; letter-spacing: 0.7px;"
        )
        badge.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        lay.addWidget(badge)

        body = QLabel(
            t(
                "community_notice_body",
                name=port.name,
                title_id=port.title_id or "PS5",
                author=port.author,
                repo=port.repo or "",
            )
        )
        body.setWordWrap(True)
        body.setStyleSheet("color: #cbd5e1; font-size: 12.5px; line-height: 1.45;")
        lay.addWidget(body)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.setStyleSheet(
            "QPushButton { background: rgba(30, 41, 59, 220); color: #cbd5e1; border: 1px solid rgba(255,255,255,40); "
            "border-radius: 9px; padding: 8px 16px; font-size: 12px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(51, 65, 85, 240); color: #ffffff; }"
        )
        cancel_btn.clicked.connect(dlg.reject)
        accept_btn = QPushButton(t("community_notice_accept"))
        accept_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        accept_btn.setStyleSheet(
            "QPushButton { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #0d9488, stop:1 #2dd4bf); "
            "color: #041214; border: none; border-radius: 9px; padding: 8px 18px; font-size: 12px; font-weight: 800; }"
            "QPushButton:hover { border: 1px solid #ffffff; }"
        )
        accept_btn.clicked.connect(dlg.accept)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(accept_btn)
        lay.addLayout(btn_row)

        accepted = dlg.exec() == int(QDialog.DialogCode.Accepted)
        if accepted:
            acknowledge_community_port(port.id)
        return accepted

    def open_port_workspace(self, port: PortEntry) -> None:
        """Transition into the unified GameWorkspaceWidget for the selected port."""
        if port is None:
            return
        if port.release_soon or not port.repo:
            self._show_wip_port_dialog(port)
            return
        if port.is_community and not self._confirm_community_port_dialog(port):
            return
        if self._workspace.is_write_busy():
            msg = "Workspace build or transfer in progress — please wait or cancel before switching ports."
            self._status_label.setText(msg)
            self._workspace.show_busy_notice(msg)
            return
        self._workspace.set_ps5_config(load_ps5_config())
        self._workspace.set_ps5_connected(self._ps5_connected)
        self._workspace.set_port(port)
        self._workspace.set_ps5_installed_version(
            self._ps5_installed_versions.get(port.title_id),
            install_mode=self._ps5_installed_modes.get(port.title_id),
        )
        self._workspace.set_port_update_info(self._effective_update_info(port))
        self._refresh_mirror_badge()
        self._audio.play_open()
        self._root_stack.setCurrentIndex(1)
        self._workspace.setFocus()

    _open_workspace = open_port_workspace

    def return_home(self) -> None:
        """Return cleanly from GameWorkspaceWidget to the Home Carousel/Grid view."""
        if self._workspace.is_write_busy():
            msg = "Workspace build or transfer in progress — please wait or cancel before returning home."
            self._status_label.setText(msg)
            self._workspace.show_busy_notice(msg)
            return
        self._workspace._mods_browser.shutdown_workers()
        self._workspace.clear_busy_notice()
        if self._root_stack.currentIndex() != 0:
            self._audio.play_back()
        self._root_stack.setCurrentIndex(0)
        self._refresh_mirror_badge()
        self._update_active_summary()
        self.setFocus()

    _return_home = return_home

    def _on_workspace_hints_changed(self, _hints: list[tuple[str, str]]) -> None:
        pass

    def _on_port_cover_changed(self, port_id: str) -> None:
        c = self._carousel.card_for_port(port_id)
        if c is not None:
            c.reload_cover()
        for gc in self._grid_cards:
            if gc.port.id == port_id:
                gc.reload_cover()

    def _toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
            self._fullscreen_btn.setToolTip("Toggle Fullscreen (F11)")
        else:
            self.showFullScreen()
            self._fullscreen_btn.setToolTip("Exit Fullscreen (F11)")

    def _render_ps5_badge(
        self,
        cfg: PS5ConnectionConfig,
        *,
        connected: bool | None = None,
        roots: list[str] | None = None,
        error: str = "",
    ) -> None:
        storage_desc = "M.2 Expansion SSD (/mnt/ext1)" if cfg.storage_root == "/mnt/ext1" else "Internal SSD (/data)"
        if not cfg.host:
            dot, bg, bd = "#8ea4c8", "rgba(15, 22, 38, 200)", "rgba(255, 255, 255, 42)"
            tip = f"Connect PS5 — click to configure PlayStation 5 FTP · Target storage: {storage_desc}"
        elif connected is True:
            dot, bg, bd = "#38d39f", "rgba(56, 211, 159, 26)", "rgba(56, 211, 159, 145)"
            extra = f" · detected: {', '.join(roots)}" if roots else ""
            tip = f"PS5 FTP connected at {cfg.host}:{cfg.port} · Target: {storage_desc}{extra}"
        elif connected is False:
            dot, bg, bd = "#f5c542", "rgba(245, 197, 66, 22)", "rgba(245, 197, 66, 135)"
            tip = f"PS5 FTP unreachable at {cfg.host}:{cfg.port} · Target: {storage_desc} · {error}"
        else:
            dot, bg, bd = "#38d39f", "rgba(56, 211, 159, 18)", "rgba(56, 211, 159, 115)"
            tip = f"Configured PS5 FTP: {cfg.host}:{cfg.port} · Target: {storage_desc} (click to configure or test)"
        self._ps5_btn.setText("● PS5")
        self._ps5_btn.setToolTip(tip)
        self._ps5_btn.setStyleSheet(
            f"QPushButton {{"
            f"  background: {bg}; color: {dot};"
            f"  border: 1px solid {bd}; border-radius: 14px;"
            f"  padding: 5px 10px; font-size: 11px; font-weight: 800;"
            f"}}"
            f"QPushButton:hover {{ background: rgba(24, 34, 56, 235); border-color: {dot}; }}"
        )

    def _start_ps5_probe(self, cfg: PS5ConnectionConfig) -> None:
        if self._offline_preview or not cfg.host:
            return
        if self._ps5_probe_thread is not None and self._ps5_probe_thread.isRunning():
            return
        title_ids = [p.title_id for p in self._all_ports if p.title_id]
        thr = PS5ProbeThread(cfg, self, title_ids=title_ids)
        self._ps5_probe_thread = thr
        self._track_bg_thread(thr)
        thr.probed.connect(self._on_ps5_probed)
        thr.space_probed.connect(self._on_ps5_space_probed)
        thr.titles_probed.connect(self._on_ps5_titles_probed)
        thr.start()

    def _on_ps5_titles_probed(self, cfg: PS5ConnectionConfig, titles: dict) -> None:
        if cfg.host != self._ps5_cfg.host or cfg.port != self._ps5_cfg.port:
            return
        vers: dict[str, str] = {}
        modes: dict[str, str] = {}
        for tid, info in (titles or {}).items():
            if isinstance(info, dict):
                v = str(info.get("version") or "").strip()
                m = str(info.get("mode") or "").strip()
                if v:
                    vers[tid] = v
                if m:
                    modes[tid] = m
        self._ps5_installed_versions = vers
        self._ps5_installed_modes = modes
        self._sync_all_cards_metadata()
        try:
            cur_port = self._workspace._port
            if cur_port is not None:
                self._workspace.set_ps5_installed_version(
                    self._ps5_installed_versions.get(cur_port.title_id),
                    install_mode=self._ps5_installed_modes.get(cur_port.title_id),
                )
                self._workspace.set_port_update_info(self._effective_update_info(cur_port))
        except Exception:
            pass

    def _on_ps5_versions_probed(self, cfg: PS5ConnectionConfig, versions: dict) -> None:
        if cfg.host != self._ps5_cfg.host or cfg.port != self._ps5_cfg.port:
            return
        self._ps5_installed_versions = dict(versions or {})
        self._sync_all_cards_metadata()
        try:
            cur_port = self._workspace._port
            if cur_port is not None:
                self._workspace.set_ps5_installed_version(
                    self._ps5_installed_versions.get(cur_port.title_id),
                    install_mode=self._ps5_installed_modes.get(cur_port.title_id),
                )
                self._workspace.set_port_update_info(self._effective_update_info(cur_port))
        except Exception:
            pass

    def _on_ps5_version_deployed(self, title_id: str, tag: str, mode: str = "") -> None:
        if not title_id or not tag:
            return
        self._ps5_installed_versions[title_id] = tag
        if mode:
            self._ps5_installed_modes[title_id] = mode
        self._sync_all_cards_metadata()
        try:
            cur_port = self._workspace._port
            if cur_port is not None and cur_port.title_id == title_id:
                self._workspace.set_ps5_installed_version(
                    tag,
                    install_mode=self._ps5_installed_modes.get(title_id),
                )
                self._workspace.set_port_update_info(self._effective_update_info(cur_port))
        except Exception:
            pass

    def _on_ps5_space_probed(self, cfg: PS5ConnectionConfig, free_b: object, total_b: object) -> None:
        if cfg.host != self._ps5_cfg.host or cfg.port != self._ps5_cfg.port:
            return
        if not isinstance(free_b, int) or free_b < 0:
            self._ps5_space_wrap.setVisible(False)
            self._ps5_btn.setToolTip(
                f"PS5 FTP connected ({cfg.host}:{cfg.port}). "
                "Free disk space is not reported by ftpsrv (502 on AVBL/SITE FREE)."
            )
            return
        free_gib = free_b / float(1024 ** 3)
        if isinstance(total_b, int) and total_b > 0:
            free_pct = max(0.0, min(100.0, (free_b / float(total_b)) * 100.0))
            used_pct = int(round(100.0 - free_pct))
            col = storage_bar_color(free_pct)
            self._ps5_space_bar.setValue(used_pct)
            self._ps5_space_lbl.setText(f"PS5 {free_gib:.0f} GB free ({free_pct:.0f}%)")
        else:
            col = "#38bdf8"
            self._ps5_space_bar.setValue(0)
            self._ps5_space_lbl.setText(f"PS5 {free_gib:.0f} GB free")
        self._ps5_space_bar.setStyleSheet(
            "QProgressBar { background: rgba(255,255,255,0.12); border-radius: 4px; border: none; }"
            f"QProgressBar::chunk {{ background: {col}; border-radius: 4px; }}"
        )
        self._ps5_space_wrap.setVisible(True)

    def _on_ps5_probed(self, cfg: PS5ConnectionConfig, roots: list[str], error: str) -> None:
        if cfg.host == self._ps5_cfg.host and cfg.port == self._ps5_cfg.port:
            self._ps5_connected = not bool(error)
            self._render_ps5_badge(cfg, connected=(not error), roots=roots, error=error)
            try:
                self._workspace.set_ps5_connected(self._ps5_connected)
            except Exception:
                pass

    def _on_ps5_config_updated(self, cfg: PS5ConnectionConfig) -> None:
        self._ps5_cfg = cfg
        self._workspace.set_ps5_config(cfg)
        self._render_ps5_badge(cfg, connected=None)

    def _on_ps5_btn_clicked(self) -> None:
        self._audio.play_popup()
        dlg = PS5ConnectionDialog(config=load_ps5_config(), parent=self)
        if dlg.exec():
            cfg = dlg.connection_config()
            save_ps5_config(cfg)
            self._on_ps5_config_updated(cfg)
            self._start_ps5_probe(cfg)

    def _launch_port_classic(self, port: PortEntry) -> None:
        if port.release_soon or not port.repo:
            return
        self._start_launch_worker(port=port, local_appimage=None)

    _launch_port = _launch_port_classic

    def _start_launch_worker(self, *, port: PortEntry | None, local_appimage: Path | None) -> None:
        if self._active_worker is not None and self._active_worker.isRunning():
            return
        pid = port.id if port else None
        worker = LaunchPortWorker(port, local_appimage, parent=self)
        worker.progress.connect(lambda pct, msg, p=pid: self._on_launch_progress(p, pct, msg))
        worker.ready_to_spawn.connect(lambda info, p=pid: self._on_ready_to_spawn(p, info))
        worker.failed.connect(lambda err, p=pid: self._on_launch_error(p, err))
        self._active_worker = worker
        if pid:
            self._set_port_busy(pid, 4, STRINGS["launching"])
        else:
            self._status_label.setText(STRINGS["launching"])
        worker.start()

    def _set_port_busy(self, port_id: str | None, pct: int | None, msg: str = "") -> None:
        if not port_id:
            return
        c = self._carousel.card_for_port(port_id)
        if c is not None:
            c.set_busy(pct, msg)
        for gc in self._grid_cards:
            if gc.port.id == port_id:
                gc.set_busy(pct, msg)

    def _on_launch_progress(self, port_id: str | None, pct: int, msg: str) -> None:
        self._status_label.setText(f"[{pct}%] {msg}")
        self._set_port_busy(port_id, pct, msg)

    def _on_ready_to_spawn(self, port_id: str | None, info: dict[str, Any]) -> None:
        self._set_port_busy(port_id, None)
        mode = info.get("mode")
        env = os.environ.copy()
        if mode == "windows_bridge":
            cmd = [
                sys.executable,
                "-m",
                "hub.launch_port",
                "--win-root",
                str(info["win_root"]),
                "--linux-root",
                str(info["linux_root"]),
            ]
        else:
            cmd = [str(info["appimage"])]
            raw_kit = info.get("ps5_kit")
            kit_dir = Path(raw_kit) if raw_kit else linux_ps5_kit_dir()
            if (kit_dir / "tools" / "bin" / "clang").is_file():
                env["PS5_SDK_SRC"] = str(kit_dir)
            # Clear parent AppImage env vars so child port AppImages mount cleanly
            for k in ("APPIMAGE", "APPDIR", "ARGV0", "OWD", "PYTHONPATH", "PS5_RECOMP_HUB_ROOT"):
                env.pop(k, None)

        try:
            proc = subprocess.Popen(cmd, env=env, shell=False)
        except OSError as exc:
            self._on_launch_error(port_id, f"Failed to launch builder process: {exc}")
            return
        self._child_procs.append(proc)
        if port_id:
            c = self._carousel.card_for_port(port_id)
            if c is not None:
                c.refresh_cached_state()
            for gc in self._grid_cards:
                if gc.port.id == port_id:
                    gc.refresh_cached_state()
        self._status_label.setText(f"Launched {Path(info['appimage']).name} ({info.get('tag', '')})")
        # Refresh WSL badge after successful first-time provisioning
        self._status_probe = StatusProbeThread(self)
        self._track_bg_thread(self._status_probe)
        self._status_probe.probed.connect(self._on_runtime_probed)
        self._status_probe.start()

    def changeEvent(self, event) -> None:
        if event is not None and event.type() == QEvent.Type.WindowStateChange:
            # Keep ambient music flowing across modal popups and unfocused monitors; only pause when minimized.
            self._audio.set_window_active(not self.isMinimized())
        super().changeEvent(event)

    def closeEvent(self, event) -> None:
        if self._active_worker is not None and self._active_worker.isRunning():
            self._status_label.setText("Operation in progress — please wait before closing.")
            event.ignore()
            return
        if self._workspace.is_busy():
            msg = "Workspace operation in progress — please wait or cancel before closing."
            self._status_label.setText(msg)
            self._workspace.show_busy_notice(msg)
            event.ignore()
            return

        self._workspace.shutdown_workers()
        self._audio.shutdown()

        seen: set[int] = set()
        threads: list[QThread] = []
        named = [
            getattr(self, attr, None)
            for attr in (
                "_thumbs_loader",
                "_stars_loader",
                "_cat_loader",
                "_update_check",
                "_status_probe",
                "_ps5_probe_thread",
            )
        ]
        for thr in (*self._bg_threads, *named):
            if isinstance(thr, QThread) and id(thr) not in seen:
                seen.add(id(thr))
                threads.append(thr)

        for thr in threads:
            if not thr.isRunning():
                continue
            thr.requestInterruption()
            if not thr.wait(250):
                for sig_name in ("loaded", "probed", "thumb_ready", "found", "finished"):
                    sig = getattr(thr, sig_name, None)
                    if sig is not None:
                        try:
                            sig.disconnect()
                        except TypeError:
                            pass
                thr.setParent(None)
                _DETACHED_BG_THREADS.add(thr)
                thr.finished.connect(lambda t=thr: _DETACHED_BG_THREADS.discard(t))
        super().closeEvent(event)

    def _on_launch_error(self, port_id: str | None, err: str) -> None:
        self._set_port_busy(port_id, None)
        self._status_label.setText(f"Error: {err}")
        QMessageBox.critical(self, STRINGS["error_title"], err)

    def _show_hub_update_dialog(self, info: HubUpdateInfo) -> str:
        """Show a styled What's New dialog for a Hub release and return 'update' | 'open' | 'later'."""
        from PyQt6.QtWidgets import QDialog, QTextBrowser

        self._audio.play_popup()
        dlg = QDialog(self)
        dlg.setObjectName("hubWhatsNewDialog")
        dlg.setWindowTitle(t("hub_whats_new_title", tag=info.tag))
        dlg.setModal(True)
        dlg.resize(560, 440)
        dlg.setStyleSheet(
            "QDialog { background: #0b1120; color: #f5f8ff; border: 1px solid rgba(245, 197, 66, 150); border-radius: 14px; }"
            "QLabel { color: #d6e2f5; background: transparent; }"
            "QTextBrowser { background: #0f172a; color: #e2e8f0; border: 1px solid rgba(255,255,255,26); "
            "border-radius: 10px; padding: 12px; font-size: 12.5px; }"
        )
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        ver_badge = QLabel(f"↑ {info.tag}")
        ver_badge.setStyleSheet(
            "background: rgba(245, 197, 66, 36); color: #fde68a; "
            "border: 1px solid rgba(245, 197, 66, 180); border-radius: 9px; "
            "padding: 3px 10px; font-size: 11.5px; font-weight: 800;"
        )
        hdr.addWidget(ver_badge)
        sub_lbl = QLabel(t("hub_whats_new_sub", cur=f"v{info.current_version}", new=f"v{info.latest_version}"))
        sub_lbl.setStyleSheet("color: #f8fafc; font-size: 13px; font-weight: 700;")
        hdr.addWidget(sub_lbl, 1)
        lay.addLayout(hdr)

        if info.mirror == "Codeberg":
            mir_lbl = QLabel(f"⚠ {t('hub_whats_new_mirror')}")
            mir_lbl.setStyleSheet("color: #fcd34d; font-size: 11px; font-weight: 700;")
            lay.addWidget(mir_lbl)

        notes_browser = QTextBrowser(dlg)
        notes_browser.setOpenExternalLinks(True)
        cleaned = strip_support_from_notes(info.notes or "")
        notes_browser.setMarkdown(cleaned if cleaned else t("hub_whats_new_empty"))
        lay.addWidget(notes_browser, 1)

        can_auto = (
            info.update_kind != "manual_release"
            and bool(info.asset_url)
            and bool(info.sha256_url)
            and bool(info.asset_name)
        )
        choice = ["later"]

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        open_btn = QPushButton(t("hub_update_open_rel"), dlg)
        open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_btn.setStyleSheet(
            "QPushButton { background: rgba(30, 41, 59, 220); color: #cbd5e1; border: 1px solid rgba(255,255,255,36); "
            "border-radius: 9px; padding: 7px 14px; font-size: 12px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(51, 65, 85, 240); color: #ffffff; }"
        )
        open_btn.clicked.connect(lambda: (choice.__setitem__(0, "open"), dlg.accept()))
        btn_row.addWidget(open_btn)
        btn_row.addStretch(1)

        later_btn = QPushButton(t("hub_update_later"), dlg)
        later_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        later_btn.setStyleSheet(
            "QPushButton { background: rgba(30, 41, 59, 220); color: #cbd5e1; border: 1px solid rgba(255,255,255,36); "
            "border-radius: 9px; padding: 7px 14px; font-size: 12px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(51, 65, 85, 240); color: #ffffff; }"
        )
        later_btn.clicked.connect(dlg.reject)
        btn_row.addWidget(later_btn)

        if can_auto:
            upd_btn = QPushButton(t("hub_update_now"), dlg)
            upd_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            upd_btn.setStyleSheet(
                "QPushButton { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #1d5cff, stop:1 #f5c542); "
                "color: #070b14; border: none; border-radius: 9px; padding: 7px 18px; font-size: 12px; font-weight: 800; }"
                "QPushButton:hover { border: 1px solid #ffffff; }"
            )
            upd_btn.clicked.connect(lambda: (choice.__setitem__(0, "update"), dlg.accept()))
            btn_row.addWidget(upd_btn)

        lay.addLayout(btn_row)
        dlg.exec()
        return choice[0]

    def _start_hub_update(self, info: HubUpdateInfo) -> None:
        if info.update_kind == "manual_release" or not info.asset_url or not info.sha256_url or not info.asset_name:
            webbrowser.open(info.release_url)
            return
        self._version_btn.setEnabled(False)
        self._version_btn.setText("Updating...")
        worker = HubUpdateWorker(info, self)
        worker.progress.connect(lambda pct, msg: self._status_label.setText(f"[{pct}%] {msg}"))
        worker.finished_ok.connect(self._on_hub_update_finished)
        worker.failed.connect(self._on_hub_update_failed)
        self._active_worker = worker
        worker.start()

    def _on_update_found(self, info: HubUpdateInfo | None) -> None:
        self._refresh_mirror_badge()
        was_manual = self._manual_update_check
        self._manual_update_check = False
        if info is None:
            if was_manual:
                self._status_label.setText(f"{APP_NAME} v{__version__} is up to date.")
            return
        self._update_info = info
        self._version_btn.setText(f"↑ Update v{info.latest_version}")
        self._version_btn.setStyleSheet(self._version_pill_css(available=True))
        self._version_btn.setToolTip(f"Update available: v{info.latest_version} — click to see What's New & update")
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        seen_tag = str(load_prefs().get("seen_hub_update_tag") or "").strip()
        if was_manual or seen_tag != info.tag:
            save_prefs(seen_hub_update_tag=info.tag)
            action = self._show_hub_update_dialog(info)
            if action == "update":
                self._start_hub_update(info)
            elif action == "open":
                webbrowser.open(info.release_url)

    def _on_version_btn_clicked(self) -> None:
        if self._active_worker is not None and self._active_worker.isRunning():
            return
        info = self._update_info
        if info is None:
            if not self._offline_preview and (
                self._update_check is None or not self._update_check.isRunning()
            ):
                self._manual_update_check = True
                self._status_label.setText("Checking for Hub updates...")
                self._update_check = UpdateCheckThread(self)
                self._track_bg_thread(self._update_check)
                self._update_check.found.connect(self._on_update_found)
                self._update_check.start()
            return
        if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("PS5_HUB_TEST_WHATS_NEW"):
            self._start_hub_update(info)
            return
        action = self._show_hub_update_dialog(info)
        if action == "update":
            self._start_hub_update(info)
        elif action == "open":
            webbrowser.open(info.release_url)

    def _on_hub_update_finished(self, info: HubUpdateInfo) -> None:
        self._status_label.setText(f"Updated to v{info.latest_version}. Restarting...")
        QApplication.processEvents()
        try:
            relaunch_hub()
        except Exception as exc:
            self._on_hub_update_failed(f"Update applied, but automatic restart failed: {exc}")

    def _on_hub_update_failed(self, err: str) -> None:
        self._version_btn.setEnabled(True)
        if self._update_info is not None:
            self._version_btn.setText(f"↑ Update v{self._update_info.latest_version}")
        else:
            self._version_btn.setText(f"v{__version__}")
        self._status_label.setText(f"Update failed: {err}")
        QMessageBox.critical(self, "Hub Update Failed", err)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_F11:
            self._toggle_fullscreen()
            return
        if self._root_stack.currentIndex() == 1:
            super().keyPressEvent(event)
            return
        if self._search.hasFocus():
            if event.key() == Qt.Key.Key_Escape:
                self._search.clearFocus()
            else:
                super().keyPressEvent(event)
            return
        if event.key() == Qt.Key.Key_Left and self._view_mode == "carousel":
            self._carousel.step(-1)
        elif event.key() == Qt.Key.Key_Right and self._view_mode == "carousel":
            self._carousel.step(1)
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._view_mode == "carousel":
            port = self._carousel.active_port()
            if port is not None:
                self.open_port_workspace(port)
        elif event.key() == Qt.Key.Key_G:
            self._toggle_view_mode()
        elif event.key() == Qt.Key.Key_F and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._search.setFocus()
        else:
            super().keyPressEvent(event)


def _parse_launch_flags(argv: list[str] | None) -> tuple[bool | None, list[str]]:
    """Parse --fullscreen / --windowed flags and return (fullscreen_override, qt_argv)."""
    raw = list(sys.argv if argv is None else argv)
    if raw and not raw[0].startswith("-"):
        prog = raw[0]
        to_parse = raw[1:]
    else:
        prog = "ps5-recomp-hub"
        to_parse = raw

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--fullscreen", action="store_true", default=False)
    parser.add_argument("--windowed", action="store_true", default=False)
    ns, unknown = parser.parse_known_args(to_parse)

    override: bool | None = None
    if ns.windowed:
        override = False
    elif ns.fullscreen:
        override = True
    return override, [prog, *unknown]


def launch_hub(argv: list[str] | None = None, *, offline_preview: bool = False) -> int:
    fs_override, qt_argv = _parse_launch_flags(argv)
    app = QApplication.instance() or QApplication(qt_argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    win = PS5RecompHubWindow(offline_preview=offline_preview)
    if fs_override is not None:
        use_fullscreen = fs_override
    else:
        use_fullscreen = False if offline_preview else get_start_fullscreen()
    if use_fullscreen:
        win.showFullScreen()
        QTimer.singleShot(0, win.showFullScreen)
    else:
        win.show()
    return int(app.exec())
