# ps5-recomp-windows — Unit tests & offscreen PyQt6 rendering verification.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Automated tests for PS5RecompHub catalog, universal WSL2 bridge, rootfs verification & GUI."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hub import DISTRO, MARKER, MARKER_PATH, WSL_USER  # noqa: E402
from hub.catalog import (  # noqa: E402
    PortEntry,
    ReleaseAsset,
    filter_ports,
    load_catalog,
)
from hub.wsl_runtime import decode_wsl, resolve_bundled_rootfs, resolve_bundled_sdk  # noqa: E402
from scripts.make_windows_hub import verify_rootfs_marker  # noqa: E402


def test_fallback_catalog_loads_all_ports() -> None:
    entries, is_live = load_catalog(prefer_live=False)
    assert is_live is False
    assert len(entries) >= 8
    by_tid = {e.title_id: e for e in entries}
    assert "PPSA99206" in by_tid
    assert "Fire Emblem" in by_tid["PPSA99206"].name
    assert by_tid["PPSA99206"].repo == "Cloudiny/fefw-ps5-recomp"
    assert "PPSA89208" in by_tid


def test_filter_ports_matches_title_id_and_name() -> None:
    entries, _ = load_catalog(prefer_live=False)
    res_tid = filter_ports(entries, "ppsa99206")
    assert len(res_tid) == 1
    assert res_tid[0].title_id == "PPSA99206"

    res_name = filter_ports(entries, "bayonetta")
    assert len(res_name) >= 2
    assert all("bayonetta" in e.name.lower() for e in res_name)


def test_decode_wsl_handles_utf8_and_utf16le() -> None:
    assert decode_wsl("PS5RecompHub-v2\n".encode("utf-8")) == "PS5RecompHub-v2"
    assert decode_wsl("PS5RecompHub-v2\r\n".encode("utf-16-le")) == "PS5RecompHub-v2"
    assert decode_wsl("\ufeffPS5RecompHub-v2\r\n".encode("utf-16")) == "PS5RecompHub-v2"


def test_resolve_bundled_paths_finds_project_subdir(tmp_path: Path) -> None:
    proj = tmp_path / "project"
    proj.mkdir()
    (proj / "wsl-rootfs.tar").write_bytes(b"tar")
    (proj / "wsl-rootfs.tar.sha256").write_text("0" * 64 + "\n", encoding="ascii")
    (proj / "ps5-kit-v1.tar.zst").write_bytes(b"zst")

    img, chk = resolve_bundled_rootfs(tmp_path)
    assert img == proj / "wsl-rootfs.tar"
    assert chk == proj / "wsl-rootfs.tar.sha256"

    arc, _ = resolve_bundled_sdk(tmp_path)
    assert arc == proj / "ps5-kit-v1.tar.zst"


def test_verify_rootfs_marker_accepts_valid_and_rejects_mismatch(tmp_path: Path) -> None:
    good = tmp_path / "good.tar"
    with tarfile.open(good, "w") as tf:
        data = (MARKER + "\n").encode("ascii")
        info = tarfile.TarInfo(name=MARKER_PATH.lstrip("/"))
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    assert verify_rootfs_marker(good) == MARKER

    bad = tmp_path / "bad.tar"
    with tarfile.open(bad, "w") as tf:
        data = b"dkb-builder-image-v2\n"
        info = tarfile.TarInfo(name="etc/dkb-builder-image")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    with pytest.raises(ValueError):
        verify_rootfs_marker(bad)


def test_wsl_entry_bridge_patches_real_fefw_modules(tmp_path: Path) -> None:
    fefw_root = Path("/home/saul/Projects/fefw-ps5-recomp")
    if not (fefw_root / "builder" / "wsl_entry.py").is_file():
        pytest.skip("fefw-ps5-recomp repo not present locally")

    fake_marker = tmp_path / "marker"
    fake_marker.write_text(f"{MARKER}\n", encoding="ascii")

    probe = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "from hub import wsl_entry_bridge\n"
        f"wsl_entry_bridge._prepare_port_env(__import__('pathlib').Path({str(fefw_root)!r}))\n"
        "wb, we = wsl_entry_bridge._patch_port_modules()\n"
        "print(json.dumps({'marker': we.MARKER, 'marker_path': str(we.IMAGE_MARKER_PATH)}))\n"
    )
    env = os.environ.copy()
    env["PS5_UNIVERSAL_WSL_MARKER"] = MARKER
    env["PS5_UNIVERSAL_WSL_MARKER_PATH"] = str(fake_marker)
    res = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(fefw_root),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(res.stdout.strip().splitlines()[-1])
    assert data["marker"] == MARKER
    assert data["marker_path"] == str(fake_marker)


def test_gui_renders_offscreen_3d_carousel_and_grid(tmp_path: Path) -> None:
    """Instantiate the real PyQt6 3D-Tilt Carousel Hub offscreen and render screenshots."""
    script = (
        "import os, sys\n"
        "os.environ['QT_QPA_PLATFORM'] = 'offscreen'\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "from PyQt6.QtWidgets import QApplication\n"
        "from hub.gui import PS5RecompHubWindow\n"
        "app = QApplication(['ps5-recomp-hub-test'])\n"
        "win = PS5RecompHubWindow(offline_preview=True)\n"
        "win.resize(1360, 820)\n"
        "win.show()\n"
        "# Focus Fire Emblem: Fortune's Weave card\n"
        "for i, p in enumerate(win._filtered_ports):\n"
        "    if p.title_id == 'PPSA99206':\n"
        "        win._carousel.set_index(i)\n"
        "        break\n"
        "for _ in range(30):\n"
        "    win._carousel._tick()\n"
        "    win._tick_ambient_bg()\n"
        "    app.processEvents()\n"
        f"assert win.grab().save({str(tmp_path / 'carousel.png')!r})\n"
        "win._toggle_view_mode()\n"
        "app.processEvents()\n"
        f"assert win.grab().save({str(tmp_path / 'grid.png')!r})\n"
        "win.close()\n"
    )
    env = os.environ.copy()
    env["XDG_CONFIG_HOME"] = str(tmp_path / "cfg")
    env["XDG_DATA_HOME"] = str(tmp_path / "data")
    subprocess.run([sys.executable, "-c", script], env=env, check=True)
    assert (tmp_path / "carousel.png").stat().st_size > 15_000
    assert (tmp_path / "grid.png").stat().st_size > 15_000


def test_fetch_repo_stars_caches_and_falls_back_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hub.catalog as catalog

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    calls: list[str] = []

    def fake_get_json(url: str, *, timeout: float = 6.0):
        calls.append(url)
        return [
            {"full_name": "Cloudiny/fefw-ps5-recomp", "stargazers_count": 42},
            {"full_name": "Cloudiny/Bayonetta2-PS5", "stargazers_count": 17},
            {"full_name": "Cloudiny/empty-stars", "stargazers_count": None},
        ]

    monkeypatch.setattr(catalog, "_http_get_json", fake_get_json)

    stars = catalog.fetch_repo_stars("Cloudiny", timeout=3.0)
    assert calls == ["https://api.github.com/users/Cloudiny/repos?per_page=100"]
    assert stars == {
        "cloudiny/fefw-ps5-recomp": 42,
        "cloudiny/bayonetta2-ps5": 17,
        "cloudiny/empty-stars": 0,
    }
    assert catalog.cached_repo_stars() == stars

    def failing_get_json(url: str, *, timeout: float = 6.0):
        raise OSError("network down")

    monkeypatch.setattr(catalog, "_http_get_json", failing_get_json)
    fallback = catalog.fetch_repo_stars("Cloudiny")
    assert fallback == stars


def test_fetch_youtube_thumb_validates_caches_and_rejects_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import urllib.request
    import hub.catalog as catalog

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    # Invalid / traversal IDs rejected without touching network
    for bad_id in ("", "abc", "../etc/passwd", "a/b/cdef", "id with spaces", "x" * 25):
        assert catalog.youtube_thumb_cache_path(bad_id) is None
        assert catalog.fetch_youtube_thumb(bad_id) is None

    urls_seen: list[str] = []
    payload = b"\xff\xd8\xff\xe0" + b"\x00" * 64

    class _FakeResp:
        def __init__(self, data: bytes) -> None:
            self._data = data

        def read(self, n: int = -1) -> bytes:
            if n is None or n < 0:
                out, self._data = self._data, b""
                return out
            out, self._data = self._data[:n], self._data[n:]
            return out

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args) -> None:
            return None

    def fake_urlopen(req, timeout: float = 8.0):
        urls_seen.append(req.full_url)
        return _FakeResp(payload)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    vid = "dQw4w9WgXcQ"
    thumb = catalog.fetch_youtube_thumb(vid)
    expected = catalog.data_home() / "thumbs" / f"{vid}.jpg"
    assert thumb == expected
    assert expected.is_file()
    assert expected.read_bytes().startswith(b"\xff\xd8")
    assert urls_seen == [f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"]

    # Second call uses cache immediately without hitting network
    def boom_urlopen(*args, **kwargs):
        raise AssertionError("network should not be called when thumb is cached")

    monkeypatch.setattr(urllib.request, "urlopen", boom_urlopen)
    assert catalog.fetch_youtube_thumb(vid) == expected

    # Non-JPEG response is rejected and leaves no cached file
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=8.0: _FakeResp(b"<html>not a jpeg</html>"),
    )
    bad_vid = "NotAJpeg123"
    assert catalog.fetch_youtube_thumb(bad_vid) is None
    assert not (catalog.data_home() / "thumbs" / f"{bad_vid}.jpg").exists()


def test_launch_port_worker_linux_auto_installs_ps5_kit_when_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hub.gui as gui

    monkeypatch.setattr(gui.sys, "platform", "linux")

    kit_dir = tmp_path / "ps5-kit"
    appimage = tmp_path / "PortBuilder-x86_64.AppImage"
    appimage.write_bytes(b"#!/bin/sh\n")

    monkeypatch.setattr(gui, "linux_ps5_kit_dir", lambda: kit_dir)

    ensure_calls: list[bool] = []

    def fake_ensure_kit(progress=None) -> Path:
        ensure_calls.append(True)
        if progress:
            progress(50, "Downloading ps5-kit-v1...")
        clang = kit_dir / "tools" / "bin" / "clang"
        clang.parent.mkdir(parents=True, exist_ok=True)
        clang.write_bytes(b"clang")
        return kit_dir

    monkeypatch.setattr(gui, "ensure_linux_ps5_kit", fake_ensure_kit)

    worker = gui.LaunchPortWorker(port=None, local_appimage=appimage)
    progress_events: list[tuple[int, str]] = []
    ready_payloads: list[dict] = []
    failed_msgs: list[str] = []
    worker.progress.connect(lambda p, m: progress_events.append((p, m)))
    worker.ready_to_spawn.connect(lambda d: ready_payloads.append(d))
    worker.failed.connect(lambda e: failed_msgs.append(e))

    worker.run()

    assert failed_msgs == []
    assert ensure_calls == [True]
    assert any("Downloading ps5-kit-v1" in m and 52 <= p <= 96 for p, m in progress_events)
    assert len(ready_payloads) == 1
    assert ready_payloads[0]["mode"] == "linux_direct"
    assert ready_payloads[0]["ps5_kit"] == str(kit_dir)

    # Second run: clang already exists, so ensure_linux_ps5_kit must NOT be called
    ensure_calls.clear()
    ready_payloads.clear()
    worker2 = gui.LaunchPortWorker(port=None, local_appimage=appimage)
    worker2.ready_to_spawn.connect(lambda d: ready_payloads.append(d))
    worker2.failed.connect(lambda e: failed_msgs.append(e))
    worker2.run()

    assert failed_msgs == []
    assert ensure_calls == []
    assert ready_payloads[0]["ps5_kit"] == str(kit_dir)


def test_gui_header_version_pill_and_update_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PyQt6.QtWidgets import QApplication
    import hub.gui as gui
    from hub import __version__
    from hub.updater import HubUpdateInfo

    app = QApplication.instance() or QApplication(["ps5-recomp-hub-test"])
    win = gui.PS5RecompHubWindow(offline_preview=True)
    try:
        assert win._version_btn.text() == f"v{__version__}"

        info = HubUpdateInfo(
            current_version=__version__,
            latest_version="0.3.0",
            tag="v0.3.0",
            update_kind="manual_release",
            release_url="https://github.com/Cloudiny/ps5-recomp-windows/releases/tag/v0.3.0",
        )
        win._on_update_found(info)
        assert win._version_btn.text() == "↑ Update v0.3.0"

        opened_urls: list[str] = []
        monkeypatch.setattr(gui.webbrowser, "open", lambda url: opened_urls.append(url) or True)

        class _RunningWorker:
            def isRunning(self) -> bool:
                return True

        win._active_worker = _RunningWorker()  # type: ignore[assignment]
        win._version_btn.click()
        app.processEvents()
        assert opened_urls == []

        win._active_worker = None
        win._version_btn.click()
        app.processEvents()
        assert opened_urls == [info.release_url]

        # Test _on_hub_update_finished triggers relaunch_hub and _on_hub_update_failed restores pill
        relaunch_calls: list[bool] = []
        monkeypatch.setattr(gui, "relaunch_hub", lambda: relaunch_calls.append(True))
        win._on_hub_update_finished(info)
        assert relaunch_calls == [True]

        crit_calls: list[tuple[str, str]] = []
        monkeypatch.setattr(
            gui.QMessageBox,
            "critical",
            lambda parent, title, text: crit_calls.append((title, text)),
        )
        win._version_btn.setEnabled(False)
        win._on_hub_update_failed("checksum mismatch")
        assert win._version_btn.isEnabled() is True
        assert win._version_btn.text() == "↑ Update v0.3.0"
        assert crit_calls == [("Hub Update Failed", "checksum mismatch")]
    finally:
        win.close()


def test_update_check_and_hub_update_worker_and_spawn_ps5_kit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PyQt6.QtWidgets import QApplication
    import hub.gui as gui
    from hub import __version__
    from hub.updater import HubUpdateInfo

    # 1. UpdateCheckThread emits None on exception
    monkeypatch.setattr(gui, "check_for_hub_update", lambda: (_ for _ in ()).throw(RuntimeError("offline")))
    chk = gui.UpdateCheckThread()
    found_items: list[object] = []
    chk.found.connect(lambda x: found_items.append(x))
    chk.run()
    assert found_items == [None]

    # 2. HubUpdateWorker downloads and applies linux_appimage / windows_core_zip
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    appimage_target = tmp_path / "Hub.AppImage"
    appimage_target.write_bytes(b"old")
    monkeypatch.setenv("APPIMAGE", str(appimage_target))

    dl_calls: list[tuple[str, str, Path]] = []

    def fake_download(asset_url: str, sha_url: str, dest: Path, *, progress_cb=None) -> Path:
        dl_calls.append((asset_url, sha_url, dest))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"new-binary")
        if progress_cb:
            progress_cb(50, "half")
        return dest

    applied_linux: list[tuple[Path, Path]] = []
    applied_win: list[tuple[Path, Path]] = []
    monkeypatch.setattr(gui, "download_verified_asset", fake_download)
    monkeypatch.setattr(
        gui,
        "apply_linux_appimage_update",
        lambda src, dst: applied_linux.append((src, dst)) or dst,
    )
    monkeypatch.setattr(
        gui,
        "apply_windows_core_update",
        lambda src, root: applied_win.append((src, root)) or {},
    )

    linux_info = HubUpdateInfo(
        current_version=__version__,
        latest_version="0.3.0",
        tag="v0.3.0",
        update_kind="linux_appimage",
        release_url="https://example.invalid/rel",
        asset_name="PS5RecompHub-0.3.0-linux-x64.AppImage",
        asset_url="https://example.invalid/hub.AppImage",
        sha256_url="https://example.invalid/hub.AppImage.sha256",
    )
    w_linux = gui.HubUpdateWorker(linux_info)
    ok_items: list[object] = []
    err_items: list[str] = []
    w_linux.finished_ok.connect(lambda x: ok_items.append(x))
    w_linux.failed.connect(lambda e: err_items.append(e))
    w_linux.run()
    assert err_items == []
    assert ok_items == [linux_info]
    assert len(applied_linux) == 1
    assert applied_linux[0][1] == appimage_target

    monkeypatch.setattr(gui, "hub_root", lambda: tmp_path / "win_hub")
    win_info = HubUpdateInfo(
        current_version=__version__,
        latest_version="0.3.0",
        tag="v0.3.0",
        update_kind="windows_core_zip",
        release_url="https://example.invalid/rel",
        asset_name="PS5RecompHub-0.3.0-core-update.zip",
        asset_url="https://example.invalid/core.zip",
        sha256_url="https://example.invalid/core.zip.sha256",
    )
    ok_items.clear()
    w_win = gui.HubUpdateWorker(win_info)
    w_win.finished_ok.connect(lambda x: ok_items.append(x))
    w_win.failed.connect(lambda e: err_items.append(e))
    w_win.run()
    assert err_items == []
    assert ok_items == [win_info]
    assert applied_win == [(dl_calls[-1][2], tmp_path / "win_hub")]

    # 3. _on_ready_to_spawn prefers info["ps5_kit"] for PS5_SDK_SRC
    app = QApplication.instance() or QApplication(["ps5-recomp-hub-test"])
    win = gui.PS5RecompHubWindow(offline_preview=True)
    try:
        custom_kit = tmp_path / "custom-ps5-kit"
        clang = custom_kit / "tools" / "bin" / "clang"
        clang.parent.mkdir(parents=True, exist_ok=True)
        clang.write_bytes(b"clang")

        spawned: list[tuple[list[str], dict[str, str]]] = []
        monkeypatch.setattr(
            gui.subprocess,
            "Popen",
            lambda cmd, env=None, shell=False: spawned.append((cmd, dict(env or {}))) or object(),
        )

        class _NoopProbe:
            def __init__(self, parent=None):
                self.probed = type("_Sig", (), {"connect": lambda *a, **kw: None})()

            def start(self) -> None:
                return None

        monkeypatch.setattr(gui, "StatusProbeThread", _NoopProbe)
        win._on_ready_to_spawn(
            None,
            {
                "mode": "linux_direct",
                "appimage": str(tmp_path / "Game.AppImage"),
                "tag": "v1.0.0",
                "ps5_kit": str(custom_kit),
            },
        )
        app.processEvents()
        assert len(spawned) == 1
        assert spawned[0][1]["PS5_SDK_SRC"] == str(custom_kit)
    finally:
        win.close()


def test_tilt_card_zero_corner_clipping_and_zero_paint_disk_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PyQt6.QtCore import QPointF, QRectF, QSize, Qt
    from PyQt6.QtGui import QTransform
    from PyQt6.QtWidgets import QApplication
    import hub.gui as gui

    assert gui.TiltCardWidget.MAX_TILT_DEG == 12.0

    app = QApplication.instance() or QApplication(["ps5-recomp-hub-test"])
    entries, _ = load_catalog(prefer_live=False)
    port = next(p for p in entries if p.title_id == "PPSA99206")

    for compact, w, h in ((False, 420, 620), (False, 760, 1046), (True, 300, 440)):
        card = gui.TiltCardWidget(port, compact=compact)
        card.setFixedSize(QSize(w, h))
        rect = card._card_rect()
        glow_expand = 26.0
        glow_bounds = rect.adjusted(-glow_expand, -glow_expand, glow_expand, glow_expand)
        corners = (
            glow_bounds.topLeft(),
            glow_bounds.topRight(),
            glow_bounds.bottomLeft(),
            glow_bounds.bottomRight(),
        )
        cx, cy = rect.center().x(), rect.center().y()
        for yaw in (-12.0, 12.0):
            for pitch in (-12.0, 12.0):
                xf = QTransform()
                xf.translate(cx, cy)
                xf.scale(1.02, 1.02)
                xf.rotate(yaw, Qt.Axis.YAxis)
                xf.rotate(pitch, Qt.Axis.XAxis)
                xf.translate(-cx, -cy)
                for corner in corners:
                    pt: QPointF = xf.map(corner)
                    assert 0.0 <= pt.x() <= float(w), (
                        f"x={pt.x()} clipped for compact={compact} ({w}x{h}) yaw={yaw} pitch={pitch}"
                    )
                    assert 0.0 <= pt.y() <= float(h), (
                        f"y={pt.y()} clipped for compact={compact} ({w}x{h}) yaw={yaw} pitch={pitch}"
                    )
        card.close()

    # Construct card normally, then forbid disk I/O during paintEvent
    card = gui.TiltCardWidget(port, compact=False)
    card.setFixedSize(QSize(420, 620))
    card.show()
    app.processEvents()

    def boom(*_args, **_kwargs):
        raise AssertionError("disk I/O in paintEvent")

    monkeypatch.setattr(gui, "cached_appimage_for", boom)
    monkeypatch.setattr(gui, "get_custom_cover", boom)

    for yaw, pitch in ((0.0, 0.0), (-12.0, 12.0), (12.0, -12.0)):
        card._cur_yaw = yaw
        card._cur_pitch = pitch
        card._cur_scale = 1.02
        pm = card.grab()
        assert not pm.isNull()

    assert card._art_cache is not None
    assert card._fg_cache is not None
    card.close()


def test_carousel_editorial_strip_stars_and_video_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    from PyQt6.QtWidgets import QApplication, QLabel
    import hub.gui as gui

    app = QApplication.instance() or QApplication(["ps5-recomp-hub-test"])
    win = gui.PS5RecompHubWindow(offline_preview=True)
    try:
        win.resize(1360, 860)
        win.show()
        app.processEvents()

        # Focus Fire Emblem: Fortune's Weave (PPSA99206, has youtube_id & repo)
        fefw_idx = next(i for i, p in enumerate(win._filtered_ports) if p.title_id == "PPSA99206")
        win._carousel.set_index(fefw_idx, animate=False)
        app.processEvents()

        assert win._info_strip.isVisible() is True
        strip_texts = [lbl.text() for lbl in win._info_strip.findChildren(QLabel)]
        fefw_port = win._filtered_ports[fefw_idx]
        assert any(fefw_port.summary_en[:40] in t for t in strip_texts)
        assert any(fefw_port.resolution in t for t in strip_texts)
        assert any(fefw_port.highlights_en[0][:30] in t for t in strip_texts)
        assert win._video_preview.isVisible() is True
        assert win._strip_video_btn.isVisible() is True
        assert win._strip_repo_btn.isVisible() is True

        # Clicking inside the focused card's 16:9 gameplay tile emits video_requested -> _open_gameplay_video
        fefw_card = win._carousel.card_for_port("fefw")
        assert fefw_card is not None
        assert not fefw_card._video_tile_rect.isNull()
        # Unfocused side card with youtube_id (e.g. xc3n2) also renders its 16:9 tile
        xc3_card = win._carousel.card_for_port("xc3n2")
        assert xc3_card is not None
        assert not xc3_card._video_tile_rect.isNull()

        from PyQt6.QtCore import QEvent, Qt
        from PyQt6.QtGui import QMouseEvent
        opened_videos: list[str] = []
        monkeypatch.setattr(gui.webbrowser, "open", lambda url: opened_videos.append(url) or True)
        monkeypatch.setattr(win, "_open_gameplay_video", lambda p: opened_videos.append(p.id))
        tile_center = fefw_card._video_tile_rect.center()
        ev_press = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            tile_center,
            fefw_card.mapToGlobal(tile_center.toPoint()).toPointF(),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        fefw_card.mousePressEvent(ev_press)
        assert opened_videos == ["fefw"]

        # Deliver live stars and verify both card and _info_strip reflect ★ 27
        win._on_stars_loaded({"cloudiny/fefw-ps5-recomp": 27})
        app.processEvents()
        assert fefw_card._star_count == 27
        strip_texts_after = [lbl.text() for lbl in win._info_strip.findChildren(QLabel)]
        assert any("★ 27" in t for t in strip_texts_after)

        # Focus Bayonetta 2 (no youtube_id, has repo) -> video widgets hidden, Repository ↗ visible
        bayo2_idx = next(i for i, p in enumerate(win._filtered_ports) if p.id == "bayo2")
        win._carousel.set_index(bayo2_idx, animate=False)
        app.processEvents()
        assert win._video_preview.isVisible() is False
        assert win._strip_video_btn.isVisible() is False
        assert win._strip_repo_btn.isVisible() is True

        # Toggling to grid view hides _info_strip
        win._toggle_view_mode()
        app.processEvents()
        assert win._info_strip.isVisible() is False
    finally:
        win.close()


def test_tilt_card_3d_parallax_hit_testing_and_release_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    from PyQt6.QtCore import QEvent, QPointF, QSize, Qt
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtWidgets import QApplication
    import hub.gui as gui

    app = QApplication.instance() or QApplication(["ps5-recomp-hub-test"])
    entries, _ = load_catalog(prefer_live=False)
    port = next(p for p in entries if p.title_id == "PPSA99206")

    card = gui.TiltCardWidget(port, compact=False)
    card.setFixedSize(QSize(420, 620))
    card.show()
    app.processEvents()

    launched: list[object] = []
    videos: list[object] = []
    clicked: list[object] = []
    covers: list[bool] = []
    card.launch_requested.connect(lambda p: launched.append(p))
    card.video_requested.connect(lambda p: videos.append(p))
    card.clicked.connect(lambda p: clicked.append(p))
    monkeypatch.setattr(card, "_pick_custom_cover", lambda: covers.append(True))

    def _make_ev(ev_type: QEvent.Type, pt: QPointF) -> QMouseEvent:
        return QMouseEvent(
            ev_type,
            pt,
            card.mapToGlobal(pt.toPoint()).toPointF(),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )

    for yaw in (-12.0, 12.0):
        for pitch in (-12.0, 12.0):
            card._focused = True
            card._hovered = True
            card._cur_yaw = yaw
            card._cur_pitch = pitch
            card._cur_scale = 1.02
            assert not card.grab().isNull()

            assert not card._cta_btn_rect.isNull()
            assert card._cover_btn_rect.isNull()  # Direct card cover button removed (managed in Artwork tab)
            assert not card._video_tile_rect.isNull()

            # 1. Visibly projected centers of CTA and Video tile must hit accurately
            vis_cta = card._last_tf.map(card._cta_btn_rect.center() + card._last_par)
            vis_vid = card._last_tf.map(card._video_tile_rect.center() + card._last_par)

            assert card._cta_btn_rect.contains(card._to_card_fg_pos(vis_cta))
            assert card._video_tile_rect.contains(card._to_card_fg_pos(vis_vid))

            # Pressing CTA + releasing must emit launch_requested and NOT clicked
            launched.clear()
            clicked.clear()
            card.mousePressEvent(_make_ev(QEvent.Type.MouseButtonPress, vis_cta))
            card.mouseReleaseEvent(_make_ev(QEvent.Type.MouseButtonRelease, vis_cta))
            assert len(launched) == 1
            assert clicked == []

            # Pressing Video tile + releasing must emit video_requested and NOT clicked
            videos.clear()
            clicked.clear()
            card.mousePressEvent(_make_ev(QEvent.Type.MouseButtonPress, vis_vid))
            card.mouseReleaseEvent(_make_ev(QEvent.Type.MouseButtonRelease, vis_vid))
            assert len(videos) == 1
            assert clicked == []

    # 2. mouseReleaseEvent inside card without prior mousePressEvent must NOT emit clicked
    clicked.clear()
    card._press_pos = None
    card._drag_swiped = False
    vis_body = card._last_tf.map(QPointF(card._card_rect().left() + 30.0, card._card_rect().top() + 85.0))
    card.mouseReleaseEvent(_make_ev(QEvent.Type.MouseButtonRelease, vis_body))
    assert clicked == []

    # 3. Press + release on card body DOES emit clicked
    card.mousePressEvent(_make_ev(QEvent.Type.MouseButtonPress, vis_body))
    card.mouseReleaseEvent(_make_ev(QEvent.Type.MouseButtonRelease, vis_body))
    assert len(clicked) == 1
    card.close()


def test_manual_update_check_none_updates_status_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PyQt6.QtWidgets import QApplication
    import hub.gui as gui
    from hub import APP_NAME, __version__

    app = QApplication.instance() or QApplication(["ps5-recomp-hub-test"])
    win = gui.PS5RecompHubWindow(offline_preview=True)
    try:
        initial_status = win._status_label.text()
        # Non-manual check returning None leaves status label unchanged
        win._on_update_found(None)
        assert win._status_label.text() == initial_status

        # Manual click on version pill triggers check; returning None displays "up to date"
        win._offline_preview = False

        class _ImmediateNoneThread(gui.QThread):
            found = gui.pyqtSignal(object)

            def start(self, priority=gui.QThread.Priority.InheritPriority) -> None:  # type: ignore[override]
                self.found.emit(None)

        monkeypatch.setattr(gui, "UpdateCheckThread", _ImmediateNoneThread)
        win._version_btn.click()
        app.processEvents()
        assert win._manual_update_check is False
        assert win._status_label.text() == f"{APP_NAME} v{__version__} is up to date."
    finally:
        win.close()


def test_qt_thread_lifecycle_close_event_and_defensive_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    import time
    from PyQt6.QtCore import QThread, pyqtSignal
    from PyQt6.QtWidgets import QApplication
    import hub.gui as gui
    from hub import __version__
    from hub.updater import HubUpdateInfo

    app = QApplication.instance() or QApplication(["ps5-recomp-hub-test"])

    # 1. LaunchPortWorker accepts parent and passes to QThread
    parent_win = gui.PS5RecompHubWindow(offline_preview=True)
    w = gui.LaunchPortWorker(None, parent=parent_win)
    assert w.parent() is parent_win

    # 2. closeEvent ignores close while _active_worker is running
    class _RunningWorker:
        def isRunning(self) -> bool:
            return True

    parent_win._active_worker = _RunningWorker()  # type: ignore[assignment]
    closed = parent_win.close()
    assert closed is False
    assert "wait" in parent_win._status_label.text().lower() or "progress" in parent_win._status_label.text().lower()
    parent_win._active_worker = None

    # 3. closeEvent cleanly detaches a slow/blocked background read-only thread
    class _SlowBgThread(QThread):
        loaded = pyqtSignal(dict)

        def run(self) -> None:
            time.sleep(0.4)
            self.loaded.emit({"a": 1})

    slow = _SlowBgThread(parent_win)
    received: list[dict] = []
    slow.loaded.connect(lambda d: received.append(d))
    parent_win._track_bg_thread(slow)
    slow.start()
    assert parent_win.close() is True
    assert slow.parent() is None
    slow.wait(1000)
    app.processEvents()
    assert received == []

    # 4. HubUpdateWorker rejects unsafe traversal asset_name
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    bad_info = HubUpdateInfo(
        current_version=__version__,
        latest_version="0.3.0",
        tag="v0.3.0",
        update_kind="windows_core_zip",
        release_url="https://example.invalid/rel",
        asset_name="../escape.zip",
        asset_url="https://example.invalid/core.zip",
        sha256_url="https://example.invalid/core.zip.sha256",
    )
    hw = gui.HubUpdateWorker(bad_info)
    errs: list[str] = []
    hw.failed.connect(lambda e: errs.append(e))
    hw.run()
    assert len(errs) == 1

    # 5. _open_gameplay_video rejects invalid youtube_id and _on_ready_to_spawn handles OSError + clears PS5_RECOMP_HUB_ROOT
    win2 = gui.PS5RecompHubWindow(offline_preview=True)
    try:
        opened: list[str] = []
        monkeypatch.setattr(gui.webbrowser, "open", lambda u: opened.append(u) or True)
        bad_port = PortEntry(
            id="bad",
            title_id="PPSA00000",
            name="Bad",
            series="Test",
            repo="Cloudiny/test",
            status="playable",
            resolution="1080p",
            fps="60fps",
            accent="#112233",
            accent2="#445566",
            youtube_id="../evil",
        )
        win2._open_gameplay_video(bad_port)
        assert opened == []

        monkeypatch.setenv("PS5_RECOMP_HUB_ROOT", "/stale/root")
        seen_envs: list[dict[str, str]] = []

        def _capture_popen(cmd, env=None, shell=False):
            seen_envs.append(dict(env or {}))
            raise OSError("cannot exec")

        crit_msgs: list[str] = []
        monkeypatch.setattr(gui.subprocess, "Popen", _capture_popen)
        monkeypatch.setattr(gui.QMessageBox, "critical", lambda _p, _t, msg: crit_msgs.append(msg))
        win2._on_ready_to_spawn(
            None,
            {"mode": "linux_direct", "appimage": str(tmp_path / "Missing.AppImage"), "tag": "v1.0.0"},
        )
        assert len(seen_envs) == 1
        assert "PS5_RECOMP_HUB_ROOT" not in seen_envs[0]
        assert len(crit_msgs) == 1 and "cannot exec" in crit_msgs[0]
    finally:
        win2.close()


def test_prefs_save_and_load_thread_safe_and_atomic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import hub.catalog as catalog

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    errors: list[Exception] = []

    def writer(idx: int) -> None:
        try:
            for j in range(15):
                catalog.save_prefs(**{f"k_{idx}": j})
                _ = catalog.load_prefs()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert errors == []
    final = catalog.load_prefs()
    for i in range(6):
        assert final.get(f"k_{i}") == 14
    leftover_tmps = list(catalog.prefs_path().parent.glob("*.tmp"))
    assert leftover_tmps == []


def test_ensure_wsl_7zip_skips_when_already_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    import hub.wsl_runtime as wrt

    calls: list[tuple] = []

    def fake_wsl(*args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args=["wsl.exe", *args], returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(wrt, "_wsl", fake_wsl)
    assert wrt.ensure_wsl_7zip("PS5RecompHub-v2") is True
    assert len(calls) == 1


def test_ensure_wsl_7zip_installs_when_missing_and_tolerates_offline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    import hub.wsl_runtime as wrt

    calls: list[tuple] = []

    def fake_wsl_install(*args, **kwargs):
        calls.append(args)
        rc = 1 if len(calls) == 1 else 0
        return subprocess.CompletedProcess(args=["wsl.exe", *args], returncode=rc, stdout=b"", stderr=b"")

    monkeypatch.setattr(wrt, "_wsl", fake_wsl_install)
    assert wrt.ensure_wsl_7zip("PS5RecompHub-v2") is True
    assert len(calls) == 2
    assert "root" in calls[1]
    assert any("p7zip-full" in str(a) for a in calls[1])

    def fake_wsl_offline(*args, **kwargs):
        return subprocess.CompletedProcess(args=["wsl.exe", *args], returncode=1, stdout=b"", stderr=b"offline")

    monkeypatch.setattr(wrt, "_wsl", fake_wsl_offline)
    assert wrt.ensure_wsl_7zip("PS5RecompHub-v2") is False


def test_ensure_wsl_python_deps_skips_when_present_installs_missing_and_tolerates_offline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    import hub.wsl_runtime as wrt

    # 1. Short-circuit when unicorn + capstone already import cleanly
    calls: list[tuple] = []

    def fake_wsl_ok(*args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args=["wsl.exe", *args], returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(wrt, "_wsl", fake_wsl_ok)
    assert wrt.ensure_wsl_python_deps("PS5RecompHub-v2") is True
    assert len(calls) == 1
    assert any("import unicorn, capstone" in str(a) for a in calls[0])

    # 2. Missing unicorn -> runs root pip install --break-system-packages for missing packages only
    calls.clear()

    def fake_wsl_install(*args, **kwargs):
        calls.append(args)
        rc = 1 if len(calls) == 1 else 0
        return subprocess.CompletedProcess(args=["wsl.exe", *args], returncode=rc, stdout=b"", stderr=b"")

    monkeypatch.setattr(wrt, "_wsl", fake_wsl_install)
    assert wrt.ensure_wsl_python_deps("PS5RecompHub-v2") is True
    assert len(calls) == 2
    assert "root" in calls[1]
    cmd_str = " ".join(str(a) for a in calls[1])
    assert "--break-system-packages" in cmd_str
    assert "unicorn" in cmd_str
    assert "find_spec" in cmd_str

    # 3. Offline / pip unavailable -> returns False without crashing
    def fake_wsl_offline(*args, **kwargs):
        return subprocess.CompletedProcess(args=["wsl.exe", *args], returncode=1, stdout=b"", stderr=b"offline")

    monkeypatch.setattr(wrt, "_wsl", fake_wsl_offline)
    assert wrt.ensure_wsl_python_deps("PS5RecompHub-v2") is False


def test_home_workspace_switching_conditional_mods_and_live_cover_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    from PIL import Image
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent
    from PyQt6.QtWidgets import QApplication
    import hub.gui as gui
    from hub.console_ui import ConsoleHintBar

    app = QApplication.instance() or QApplication(["ps5-recomp-hub-test"])
    win = gui.PS5RecompHubWindow(offline_preview=True)
    try:
        win.resize(1360, 840)
        win.show()
        app.processEvents()

        # Preserves all existing attributes & exposes new console shell attributes
        for attr in (
            "_carousel",
            "_stack",
            "_grid_cards",
            "_info_strip",
            "_video_preview",
            "_version_btn",
            "_wsl_btn",
            "_status_label",
            "_active_worker",
            "_root_stack",
            "_workspace",
            "_ps5_btn",
            "_fullscreen_btn",
            "_close_btn",
            "_credit_lbl",
            "_site_btn",
        ):
            assert hasattr(win, attr), f"Missing attribute {attr}"

        # Neutral branding + DMCA-safe footer (no Cloudiny in title/header, no PS5 button glyphs)
        assert "cloudiny" not in win.windowTitle().lower()
        assert "cloudiny" not in win._brand_sub.text().lower()
        assert "cloudiny" not in gui.STRINGS["eyebrow"].lower()
        assert "Developed by Cloudiny" in win._credit_lbl.text()
        assert "GitHub" in win._site_btn.text()
        assert "Buy Me a Coffee" in win._coffee_btn.text()
        assert "Buy Me a Coffee" in win._workspace._ws_coffee_btn.text()
        assert not hasattr(win, "_hint_bar")

        assert win._root_stack.currentIndex() == 0

        # open_port_workspace(fefw) -> index 1, Mods hidden
        fefw = next(p for p in win._filtered_ports if p.id == "fefw")
        win.open_port_workspace(fefw)
        app.processEvents()
        assert win._root_stack.currentIndex() == 1
        assert win._workspace.current_port() is not None
        assert win._workspace.current_port().id == "fefw"
        assert win._workspace.is_mods_tab_visible() is False

        # return_home() -> index 0
        win.return_home()
        app.processEvents()
        assert win._root_stack.currentIndex() == 0

        # Carousel launch_requested(totk) -> enters workspace with Mods tab visible
        totk = next(p for p in win._filtered_ports if p.id == "totk")
        win._carousel.launch_requested.emit(totk)
        app.processEvents()
        assert win._root_stack.currentIndex() == 1
        assert win._workspace.current_port().id == "totk"
        assert win._workspace.is_mods_tab_visible() is True

        # Esc from workspace returns home
        win._workspace.keyPressEvent(
            QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        )
        app.processEvents()
        assert win._root_stack.currentIndex() == 0

        # Enter key on focused Carousel card opens workspace
        fefw_idx = next(i for i, p in enumerate(win._filtered_ports) if p.id == "fefw")
        win._carousel.set_index(fefw_idx, animate=False)
        win.keyPressEvent(
            QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
        )
        app.processEvents()
        assert win._root_stack.currentIndex() == 1
        assert win._workspace.current_port().id == "fefw"

        # Classic Builder button inside workspace delegates to _launch_port_classic
        classic_calls: list[str] = []
        monkeypatch.setattr(win, "_launch_port_classic", lambda p: classic_calls.append(p.id))
        win._workspace._classic_btn.click()
        app.processEvents()
        assert classic_calls == ["fefw"]

        # Live cover sync: applying 1-image cover in Artwork tab updates Carousel AND Grid cards
        cover_png = tmp_path / "fefw_cover.png"
        Image.new("RGBA", (600, 900), (40, 120, 220, 255)).save(cover_png, format="PNG")
        win._workspace.set_current_tab("artwork")
        win._workspace.set_artwork_cover_path(cover_png)
        win._workspace._apply_artwork_cover()
        app.processEvents()

        carousel_card = win._carousel.card_for_port("fefw")
        grid_card = next(gc for gc in win._grid_cards if gc.port.id == "fefw")
        assert carousel_card is not None
        assert carousel_card._cover_pixmap is not None and not carousel_card._cover_pixmap.isNull()
        assert grid_card._cover_pixmap is not None and not grid_card._cover_pixmap.isNull()

        # Resetting cover clears _cover_pixmap across views
        win._workspace._reset_artwork_cover()
        app.processEvents()
        assert carousel_card._cover_pixmap is None
        assert grid_card._cover_pixmap is None
    finally:
        win.close()


def test_ps5_status_pill_and_fullscreen_cli_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent
    from PyQt6.QtWidgets import QApplication
    import hub.gui as gui
    from hub.catalog import set_start_fullscreen
    from hub.ps5_ftp import PS5ConnectionConfig

    app = QApplication.instance() or QApplication(["ps5-recomp-hub-test"])
    win = gui.PS5RecompHubWindow(offline_preview=True)
    try:
        assert win._ps5_btn.text() == "● PS5"
        assert "Connect PS5" in win._ps5_btn.toolTip()

        # Simulate saving PS5 config via PS5ConnectionDialog
        class _FakePS5Dialog:
            def __init__(self, *args, **kwargs):
                self._cfg = PS5ConnectionConfig(host="10.0.0.195", port=2121, storage_root="/mnt/ext1")

            def exec(self) -> int:
                from hub.catalog import set_ps5_prefs
                set_ps5_prefs(ip=self._cfg.host, port=self._cfg.port, storage=self._cfg.storage_root)
                return 1

            def connection_config(self) -> PS5ConnectionConfig:
                return self._cfg

        monkeypatch.setattr(gui, "PS5ConnectionDialog", _FakePS5Dialog)
        win._ps5_btn.click()
        app.processEvents()
        assert win._ps5_btn.text() == "● PS5"
        assert "10.0.0.195" in win._ps5_btn.toolTip()
        assert win._workspace.ps5_config().host == "10.0.0.195"

        # Fullscreen toggle via F11 and _fullscreen_btn
        assert win.isFullScreen() is False
        win.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F11, Qt.KeyboardModifier.NoModifier))
        app.processEvents()
        assert win.isFullScreen() is True
        win._fullscreen_btn.click()
        app.processEvents()
        assert win.isFullScreen() is False
    finally:
        win.close()

    # CLI flags: --windowed, --fullscreen, and start_fullscreen pref
    shown_modes: list[str] = []

    class _MockWin:
        def __init__(self, *, offline_preview: bool = False) -> None:
            self.offline_preview = offline_preview

        def show(self) -> None:
            shown_modes.append("windowed")

        def showFullScreen(self) -> None:
            shown_modes.append("fullscreen")

    monkeypatch.setattr(gui, "PS5RecompHubWindow", _MockWin)
    monkeypatch.setattr(app, "exec", lambda: 0)

    set_start_fullscreen(True)
    gui.launch_hub(["ps5-hub"], offline_preview=True)
    gui.launch_hub(["ps5-hub", "--fullscreen"], offline_preview=True)
    gui.launch_hub(["ps5-hub"], offline_preview=False)
    gui.launch_hub(["ps5-hub", "--windowed"], offline_preview=False)
    set_start_fullscreen(False)
    gui.launch_hub(["ps5-hub"], offline_preview=False)
    gui.launch_hub(["ps5-hub", "--fullscreen"], offline_preview=False)

    assert shown_modes == [
        "windowed",
        "fullscreen",
        "fullscreen",
        "windowed",
        "windowed",
        "fullscreen",
    ]


def test_close_event_guards_active_workspace_transfer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    from PyQt6.QtWidgets import QApplication
    import hub.gui as gui

    QApplication.instance() or QApplication(["ps5-recomp-hub-test"])
    win = gui.PS5RecompHubWindow(offline_preview=True)

    busy_flag = {"busy": True}
    shutdown_calls: list[bool] = []
    monkeypatch.setattr(win._workspace, "is_busy", lambda: busy_flag["busy"])
    orig_shutdown = win._workspace.shutdown_workers
    monkeypatch.setattr(
        win._workspace,
        "shutdown_workers",
        lambda *a, **kw: (shutdown_calls.append(True), orig_shutdown(*a, **kw))[-1],
    )

    assert win.close() is False
    assert shutdown_calls == []
    assert "workspace" in win._status_label.text().lower() or "progress" in win._status_label.text().lower()
    assert not win._workspace._busy_banner.isHidden()
    assert "progress" in win._workspace._busy_banner.text().lower() or "wait" in win._workspace._busy_banner.text().lower()

    # Switching ports or returning home is also blocked with visible notice while build/write worker is active
    fefw = next(p for p in win._filtered_ports if p.id == "fefw")
    totk = next(p for p in win._filtered_ports if p.id == "totk")
    busy_flag["busy"] = False
    win.open_port_workspace(fefw)
    assert win._root_stack.currentIndex() == 1
    assert win._workspace.current_port().id == "fefw"

    busy_flag["busy"] = True
    win.return_home()
    assert win._root_stack.currentIndex() == 1
    assert not win._workspace._busy_banner.isHidden()

    win.open_port_workspace(totk)
    assert win._workspace.current_port().id == "fefw"

    busy_flag["busy"] = False
    assert win.close() is True
    assert shutdown_calls == [True]


def test_runtime_probe_forwarded_to_workspace_and_no_double_preview_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    from PIL import Image
    from PyQt6.QtWidgets import QApplication
    import hub.gui as gui
    from hub.wsl_runtime import RuntimeStatus

    app = QApplication.instance() or QApplication(["ps5-recomp-hub-test"])
    win = gui.PS5RecompHubWindow(offline_preview=True)
    try:
        st = RuntimeStatus(
            is_windows=True,
            wsl_installed=True,
            distro_ready=True,
            sdk_ready=True,
            rootfs_bundled=True,
            sdk_bundled=True,
            detail="WSL2 + Shared SDK Synced",
        )
        win._on_runtime_probed(st)
        assert win._wsl_btn.toolTip() == "WSL2 + Shared SDK Synced"
        assert win._workspace._last_runtime_status is st

        fefw = next(p for p in win._filtered_ports if p.id == "fefw")
        win.open_port_workspace(fefw)
        cover_png = tmp_path / "cover.png"
        Image.new("RGBA", (400, 600), (40, 120, 220, 255)).save(cover_png, format="PNG")
        win._workspace.set_current_tab("artwork")
        win._workspace.set_artwork_cover_path(cover_png)

        import hub.game_workspace as gw

        render_calls = {"count": 0}
        orig_render = gw.render_preview_pixmap

        def _counting_render(*args, **kwargs):
            render_calls["count"] += 1
            return orig_render(*args, **kwargs)

        monkeypatch.setattr(gw, "render_preview_pixmap", _counting_render)
        win._workspace._apply_artwork_cover()
        app.processEvents()
        # _apply_artwork_cover emits cover_updated -> _on_port_cover_changed reloads carousel card without re-rendering preview!
        assert render_calls["count"] == 0
        card = win._carousel.card_for_port("fefw")
        assert card is not None and card._cover_pixmap is not None and not card._cover_pixmap.isNull()
    finally:
        win.close()


def _run_supervisor_with(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, supervise) -> int:
    """Run the real wsl_entry_bridge.run_supervisor against a fake builder.wsl_supervisor."""
    import types

    from hub import wsl_entry_bridge

    pkg = types.ModuleType("builder")
    fake = types.ModuleType("builder.wsl_supervisor")
    fake.supervise = supervise
    pkg.wsl_supervisor = fake
    monkeypatch.setitem(sys.modules, "builder", pkg)
    monkeypatch.setitem(sys.modules, "builder.wsl_supervisor", fake)
    monkeypatch.setattr(wsl_entry_bridge, "_prepare_port_env", lambda _root: None)
    monkeypatch.setattr(wsl_entry_bridge, "_patch_port_modules", lambda: (None, None))
    data = {"options": {}, "cancel_file": str(tmp_path / "cancel"), "action": "build"}
    return wsl_entry_bridge.run_supervisor(data, tmp_path / "bridge.py")


def test_run_supervisor_passes_action_only_when_supervisor_accepts_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, object] = {}

    def legacy(options, cancel_file, child_command):  # no action keyword
        seen["legacy"] = child_command
        return 0

    def modern(options, cancel_file, child_command, action):
        seen["modern"] = action
        return 0

    def var_kw(options, cancel_file, **kwargs):
        seen["var_kw"] = sorted(kwargs)
        return 0

    assert _run_supervisor_with(monkeypatch, tmp_path, legacy) == 0
    assert _run_supervisor_with(monkeypatch, tmp_path, modern) == 0
    assert _run_supervisor_with(monkeypatch, tmp_path, var_kw) == 0
    assert seen["legacy"] and seen["modern"] == "build" and seen["var_kw"] == ["action", "child_command"]


def test_ensure_distro_accepts_emit_and_forwards_messages(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Ports call ensure_private_distro(emit=...) with a one-argument message callback."""
    import types

    from hub import launch_port
    from hub.wsl_runtime import DISTRO

    sdk_calls: list[object] = []

    def fake_ensure_shared_sdk(progress=None, base_root=None):
        sdk_calls.append(progress)
        if progress:
            progress(28, "[SDK] ready.")
        return "x"

    monkeypatch.setattr(launch_port, "ensure_shared_sdk", fake_ensure_shared_sdk)

    wsl_backend = types.ModuleType("builder.wsl_backend")
    wsl_backend.ensure_private_distro = None
    pkg = types.ModuleType("builder")
    pkg.wsl_backend = wsl_backend
    pkg.TITLE_ID = "PPSA00000"
    monkeypatch.setitem(sys.modules, "builder", pkg)
    monkeypatch.setitem(sys.modules, "builder.wsl_backend", wsl_backend)
    monkeypatch.setattr(launch_port, "_default_output_root", lambda: tmp_path)

    extracted = types.SimpleNamespace(linux_project_root="/x")
    launch_port.patch_port_backend(extracted, bridge_linux_path="/bridge.py")
    ensure = wsl_backend.ensure_private_distro

    # TOTK caller: one-argument message callback.
    got: list[str] = []
    assert ensure(emit=got.append) == DISTRO
    assert got == ["[SDK] ready."]
    # Bayonetta ports and hub _invoke: (pct, msg) progress passed POSITIONALLY.
    pct_calls: list[tuple[int, str]] = []
    assert ensure(lambda p, m: pct_calls.append((p, m))) == DISTRO
    assert pct_calls == [(28, "[SDK] ready.")]
    assert ensure() == DISTRO


def test_ensure_backports_zstd_compat_exposes_backports_zstd(monkeypatch: pytest.MonkeyPatch) -> None:
    """Native Linux hosts without the backports.zstd wheel still satisfy `from backports import zstd`."""
    from hub import wsl_entry_bridge

    monkeypatch.delitem(sys.modules, "backports.zstd", raising=False)
    monkeypatch.delitem(sys.modules, "backports", raising=False)

    wsl_entry_bridge._ensure_backports_zstd_compat()
    from backports import zstd  # type: ignore[import-not-found]

    payload = b"hello ps5 recomp hub " * 32
    compressed = zstd.compress(payload)
    assert zstd.decompress(compressed) == payload
