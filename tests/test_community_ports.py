# ps5-recomp-windows — Unit tests for Community Ports catalog, filters, and third-party notice.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify community_ports.json loading, collision protection, tier filtering, and one-time modal."""

from __future__ import annotations

import sys
import urllib.error
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import hub  # noqa: E402
from hub import catalog  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    hub.reset_fallback_mirror()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    yield
    hub.reset_fallback_mirror()


def _sample_official() -> list[dict[str, Any]]:
    return [
        {
            "id": "dkb",
            "title_id": "PPSA99200",
            "name": "Donkey Kong Bananza",
            "series": "3D Platformer",
            "repo": "Cloudiny/dkb-ps5-recomp",
            "status": "playable",
            "resolution": "1440p",
            "fps": "60 FPS",
            "accent": "#eab308",
            "accent2": "#22c55e",
        }
    ]


def _sample_community() -> list[dict[str, Any]]:
    return [
        {
            "id": "mtf",
            "title_id": "PPSA99501",
            "name": "Mario Tennis Fever",
            "series": "Sports",
            "author": "@NikoruDev",
            "repo": "NikoruDev/mtf-ps5-recomp",
            "fallback_repo": "NikoruDev/mtf-ps5-recomp",
            "status": "playable",
            "resolution": "1440p",
            "fps": "60 FPS",
            "accent": "#22c55e",
            "accent2": "#facc15",
            "has_gui": False,
        },
        # Colliding ID and Title ID must be dropped automatically!
        {
            "id": "dkb",
            "title_id": "PPSA99999",
            "name": "Spoofed DKB",
            "series": "Spoof",
            "author": "BadActor",
            "repo": "BadActor/dkb-spoof",
            "status": "playable",
        },
        {
            "id": "tid_collision",
            "title_id": "PPSA99200",
            "name": "Spoofed TID",
            "series": "Spoof",
            "author": "BadActor",
            "repo": "BadActor/tid-spoof",
            "status": "playable",
        },
    ]


def test_load_catalog_merges_community_ports_and_blocks_collisions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_get_json(url: str, *, timeout: float = 10.0) -> Any:
        if url == hub.CATALOG_URL:
            return _sample_official()
        if url == hub.COMMUNITY_CATALOG_URL:
            return _sample_community()
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(catalog, "_http_get_json", fake_get_json)
    entries, is_live = catalog.load_catalog(prefer_live=True, timeout=2.0)

    assert is_live is True
    assert [e.id for e in entries] == ["dkb", "mtf"]
    assert entries[0].is_community is False
    assert entries[0].author == "Cloudiny"
    assert entries[1].is_community is True
    assert entries[1].author == "NikoruDev"


def test_community_catalog_falls_back_to_codeberg(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_get_json(url: str, *, timeout: float = 10.0) -> Any:
        if "cloudiny.github.io" in url:
            raise urllib.error.URLError("Connection refused")
        if url == hub.CATALOG_FALLBACK_URL:
            return _sample_official()
        if url == hub.COMMUNITY_CATALOG_FALLBACK_URL:
            return [_sample_community()[0]]
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(catalog, "_http_get_json", fake_get_json)
    entries, is_live = catalog.load_catalog(prefer_live=True, timeout=2.0)

    assert is_live is True
    assert [e.id for e in entries] == ["dkb", "mtf"]
    assert hub.get_fallback_mirror() == "Codeberg"


def test_filter_ports_by_tier_and_author() -> None:
    off = catalog.PortEntry.from_dict({**_sample_official()[0], "tier": "official", "author": "Cloudiny"})
    com = catalog.PortEntry.from_dict({**_sample_community()[0], "tier": "community"})
    entries = [off, com]

    assert [e.id for e in catalog.filter_ports(entries, "", tier="all")] == ["dkb", "mtf"]
    assert [e.id for e in catalog.filter_ports(entries, "", tier="official")] == ["dkb"]
    assert [e.id for e in catalog.filter_ports(entries, "", tier="community")] == ["mtf"]
    assert [e.id for e in catalog.filter_ports(entries, "nikoru", tier="all")] == ["mtf"]


def test_resolve_latest_appimage_community_respects_fallback_repo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def fake_get_json(url: str, *, timeout: float = 10.0) -> Any:
        seen.append(url)
        if "api.github.com" in url:
            raise urllib.error.URLError("Blocked")
        if url.startswith(hub.CODEBERG_API_BASE):
            return {
                "tag_name": "v0.1.0",
                "assets": [
                    {
                        "name": "MTF-v0.1.0-linux-x64.AppImage",
                        "browser_download_url": "https://codeberg.org/NikoruDev/mtf-ps5-recomp/releases/download/v0.1.0/MTF-v0.1.0-linux-x64.AppImage",
                        "size": 1024,
                    }
                ],
            }
        raise AssertionError(url)

    monkeypatch.setattr(catalog, "_http_get_json", fake_get_json)

    # Without fallback_repo, external repo should NOT probe nonexistent Codeberg mirror.
    with pytest.raises(urllib.error.URLError):
        catalog.resolve_latest_appimage("SomeDev/no-mirror-port", timeout=2.0)
    assert seen == ["https://api.github.com/repos/SomeDev/no-mirror-port/releases/latest"]

    seen.clear()
    asset = catalog.resolve_latest_appimage(
        "NikoruDev/mtf-ps5-recomp",
        fallback_repo="NikoruDev/mtf-ps5-recomp",
        timeout=2.0,
    )
    assert asset.tag == "v0.1.0"
    assert hub.get_fallback_mirror() == "Codeberg"


def test_gui_tier_filters_origin_badges_and_third_party_disclaimer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PyQt6.QtWidgets import QApplication, QDialog

    _app = QApplication.instance() or QApplication([])
    from hub import gui

    win = gui.PS5RecompHubWindow(offline_preview=True)
    try:
        off = catalog.PortEntry.from_dict({**_sample_official()[0], "tier": "official", "author": "Cloudiny"})
        com = catalog.PortEntry.from_dict({**_sample_community()[0], "tier": "community"})
        win._set_catalog([off, com])

        assert len(win._filtered_ports) == 2
        assert "Official" in win._strip_origin_lbl.text()

        win._set_tier_filter("community")
        assert [p.id for p in win._filtered_ports] == ["mtf"]
        assert "Community" in win._strip_origin_lbl.text()
        assert "NikoruDev" in win._strip_origin_lbl.text()

        # Declining the one-time notice blocks opening the community workspace
        monkeypatch.setattr(QDialog, "exec", lambda _self: int(QDialog.DialogCode.Rejected))
        win.open_port_workspace(com)
        assert win._root_stack.currentIndex() == 0
        assert catalog.is_community_port_acknowledged("mtf") is False

        # Accepting acknowledges permanently and opens the workspace with Community badge
        exec_calls = []

        def _accept(_self: Any) -> int:
            exec_calls.append(1)
            return int(QDialog.DialogCode.Accepted)

        monkeypatch.setattr(QDialog, "exec", _accept)
        win.open_port_workspace(com)
        assert len(exec_calls) == 1
        assert win._root_stack.currentIndex() == 1
        assert catalog.is_community_port_acknowledged("mtf") is True
        assert "NikoruDev" in win._workspace._origin_chip_lbl.text()

        # Opening a second time skips the modal completely
        win.return_home()
        win.open_port_workspace(com)
        assert len(exec_calls) == 1
        assert win._root_stack.currentIndex() == 1
    finally:
        win.close()


def test_minimalist_status_badges_and_hub_whats_new_dialog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PyQt6.QtWidgets import QApplication, QDialog, QPushButton, QTextBrowser

    _app = QApplication.instance() or QApplication([])
    from hub import gui
    from hub.ps5_ftp import PS5ConnectionConfig
    from hub.updater import HubUpdateInfo
    from hub.wsl_runtime import RuntimeStatus

    win = gui.PS5RecompHubWindow(offline_preview=True)
    try:
        # Minimalist green Kit & PS5 indicators keep full details in tooltips
        win._render_wsl_badge(
            RuntimeStatus(
                is_windows=False,
                wsl_installed=False,
                distro_ready=True,
                sdk_ready=True,
                rootfs_bundled=False,
                sdk_bundled=False,
                detail="Native Linux + ps5-kit ready (/home/user/ps5-kit)",
            )
        )
        assert win._wsl_btn.text() == "● Kit"
        assert "ps5-kit ready" in win._wsl_btn.toolTip()
        assert "#38d39f" in win._wsl_btn.styleSheet()

        win._render_ps5_badge(
            PS5ConnectionConfig(host="10.0.0.195", port=2121, storage_root="/mnt/ext1"),
            connected=True,
        )
        assert win._ps5_btn.text() == "● PS5"
        assert "10.0.0.195" in win._ps5_btn.toolTip()
        assert "#38d39f" in win._ps5_btn.styleSheet()

        # Centered tier buttons exist and avoid double SFX
        for key in ("all", "official", "community"):
            assert key in win._tier_btns
            assert win._tier_btns[key].property("_hub_no_click_sfx") is True

        # Hub Update What's New dialog renders release notes and returns chosen action
        captured: dict[str, Any] = {}

        def _fake_exec(dlg: QDialog) -> int:
            browsers = dlg.findChildren(QTextBrowser)
            btns = [b.text() for b in dlg.findChildren(QPushButton)]
            captured["markdown"] = browsers[0].toPlainText() if browsers else ""
            captured["buttons"] = btns
            # Simulate clicking Update Now
            for b in dlg.findChildren(QPushButton):
                if "Update" in b.text() or "Actualizar" in b.text():
                    b.click()
                    break
            return int(QDialog.DialogCode.Accepted)

        monkeypatch.setattr(QDialog, "exec", _fake_exec)
        info = HubUpdateInfo(
            current_version="0.4.2",
            latest_version="0.4.3",
            tag="v0.4.3",
            update_kind="linux_appimage",
            release_url="https://codeberg.org/Cloudiny/ps5-recomp-windows/releases/tag/v0.4.3",
            asset_name="PS5RecompHub-v0.4.3-linux-x64.AppImage",
            asset_url="https://codeberg.org/Cloudiny/ps5-recomp-windows/releases/download/v0.4.3/PS5RecompHub-v0.4.3-linux-x64.AppImage",
            sha256_url="https://codeberg.org/Cloudiny/ps5-recomp-windows/releases/download/v0.4.3/PS5RecompHub-v0.4.3-linux-x64.AppImage.sha256",
            notes="### Highlights\n- Automatic Codeberg fallback mirror\n- Community Ports support",
            mirror="Codeberg",
        )
        action = win._show_hub_update_dialog(info)
        assert action == "update"
        assert "Codeberg fallback mirror" in captured["markdown"]
        assert any("Update" in b or "Actualizar" in b for b in captured["buttons"])
    finally:
        win.close()


def test_bug_report_routes_community_issues_to_author_or_hub_and_safe_codeberg_fallback(
    tmp_path: Path,
) -> None:
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
    from hub import bug_report, game_workspace
    from hub.ps5_ftp import PS5ConnectionConfig

    com_no_cb = catalog.PortEntry.from_dict(
        {**_sample_community()[0], "tier": "community", "fallback_repo": ""}
    )
    com_with_cb = catalog.PortEntry.from_dict(
        {**_sample_community()[0], "tier": "community", "fallback_repo": "NikoruDev/mtf-cb"}
    )

    # Default target routes to the community author's repo
    res_port = bug_report.create_bug_report_bundle(
        com_no_cb,
        PS5ConnectionConfig(host=""),
        data_slug="mtf-ps5",
        issue_title="Crash in tournament",
        out_dir=tmp_path / "r1",
    )
    assert res_port.issue_url.startswith("https://github.com/NikoruDev/mtf-ps5-recomp/issues/new?")

    # Explicit Hub target routes to Cloudiny/ps5-recomp-windows
    res_hub = bug_report.create_bug_report_bundle(
        com_no_cb,
        PS5ConnectionConfig(host=""),
        data_slug="mtf-ps5",
        issue_title="FTP dialog freeze",
        out_dir=tmp_path / "r2",
        target_repo=hub.GITHUB_REPO,
    )
    assert res_hub.issue_url.startswith(f"https://github.com/{hub.GITHUB_REPO}/issues/new?")

    # Under Codeberg fallback, community port WITHOUT fallback_repo stays on author's GitHub;
    # WITH fallback_repo routes to author's Codeberg mirror; Hub target routes to Cloudiny Codeberg.
    hub.mark_mirror_source("catalog", "Codeberg")
    url_no_cb = bug_report.build_github_issue_url(
        com_no_cb.repo, "Bug", "Body", is_community=True, fallback_repo=None
    )
    assert url_no_cb.startswith("https://github.com/NikoruDev/mtf-ps5-recomp/issues/new?")
    url_with_cb = bug_report.build_github_issue_url(
        com_with_cb.repo, "Bug", "Body", is_community=True, fallback_repo=com_with_cb.fallback_repo
    )
    assert url_with_cb.startswith("https://codeberg.org/NikoruDev/mtf-cb/issues/new?")
    url_hub_cb = bug_report.build_github_issue_url(hub.GITHUB_REPO, "Bug", "Body", is_community=False)
    assert url_hub_cb.startswith(f"https://codeberg.org/{hub.GITHUB_REPO}/issues/new?")

    # Workspace selector defaults to port author repo and can switch to Hub repo
    ws = game_workspace.GameWorkspaceWidget(offline_preview=True)
    try:
        ws.set_port(com_no_cb)
        assert "NikoruDev/mtf-ps5-recomp" in ws._issue_target_combo.itemText(0)
        assert hub.GITHUB_REPO in ws._issue_target_combo.itemText(1)
        assert ws._selected_issue_target_repo() is None
        ws._issue_target_combo.setCurrentIndex(1)
        assert ws._selected_issue_target_repo() == hub.GITHUB_REPO
    finally:
        ws.close()
