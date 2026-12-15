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
    subprocess.run([sys.executable, "-c", script], check=True)
    assert (tmp_path / "carousel.png").stat().st_size > 15_000
    assert (tmp_path / "grid.png").stat().st_size > 15_000
