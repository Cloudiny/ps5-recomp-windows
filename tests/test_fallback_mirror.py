# ps5-recomp-windows — Unit tests for automatic GitHub -> Codeberg fallback mirror.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify every Hub network path and UI indicator falls back seamlessly to Codeberg."""

from __future__ import annotations

import hashlib
import io
import json
import sys
import urllib.error
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import hub  # noqa: E402
from hub import (  # noqa: E402
    CODEBERG_API_BASE,
    CODEBERG_BASE_URL,
    CODEBERG_PROFILE_URL,
    GITHUB_PROFILE_URL,
    active_profile_url,
    active_repo_url,
    bug_report,
    catalog,
    codeberg_release_asset_url,
    get_fallback_mirror,
    mark_mirror_source,
    reset_fallback_mirror,
    updater,
    wsl_runtime,
)


class _FakeHTTPResponse:
    def __init__(self, body: bytes, headers: dict[str, str] | None = None) -> None:
        self._buf = io.BytesIO(body)
        self.headers = headers or {"Content-Length": str(len(body))}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None


@pytest.fixture(autouse=True)
def _clean_mirror_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    reset_fallback_mirror()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    yield
    reset_fallback_mirror()


def test_mirror_state_helpers_and_url_rewriting() -> None:
    assert get_fallback_mirror() is None
    assert active_profile_url() == GITHUB_PROFILE_URL
    assert active_repo_url("Cloudiny/dkb-ps5-recomp") == "https://github.com/Cloudiny/dkb-ps5-recomp"

    mark_mirror_source("catalog", "Codeberg")
    assert get_fallback_mirror() == "Codeberg"
    assert active_profile_url() == CODEBERG_PROFILE_URL
    assert active_repo_url("Cloudiny/dkb-ps5-recomp") == f"{CODEBERG_BASE_URL}/Cloudiny/dkb-ps5-recomp"

    # Primary success on a different channel must NOT clear another active fallback channel.
    mark_mirror_source("stars", None)
    assert get_fallback_mirror() == "Codeberg"

    mark_mirror_source("catalog", None)
    assert get_fallback_mirror() is None

    rewritten = codeberg_release_asset_url(
        "https://github.com/Cloudiny/dkb-ps5-recomp/releases/download/v0.5.3/dkb-linux-x64.AppImage"
    )
    assert rewritten == (
        "https://codeberg.org/Cloudiny/dkb-ps5-recomp/releases/download/v0.5.3/dkb-linux-x64.AppImage"
    )
    assert codeberg_release_asset_url("https://example.invalid/foo.zip") is None


def test_load_catalog_falls_back_to_codeberg(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_urls: list[str] = []
    sample_ports = [
        {
            "id": "dkb",
            "title_id": "PPSA99200",
            "name": "Donkey Kong Bananza",
            "repo": "Cloudiny/dkb-ps5-recomp",
            "status": "playable",
        }
    ]

    def fake_get_json(url: str, *, timeout: float = 10.0) -> Any:
        seen_urls.append(url)
        if "cloudiny.github.io" in url:
            raise urllib.error.URLError("Connection refused (0.0.0.0)")
        if url.startswith(CODEBERG_BASE_URL):
            return sample_ports
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(catalog, "_http_get_json", fake_get_json)
    entries, is_live = catalog.load_catalog(prefer_live=True, timeout=2.0)

    assert is_live is True
    assert [e.id for e in entries] == ["dkb"]
    assert get_fallback_mirror() == "Codeberg"
    assert hub.CATALOG_FALLBACK_URL in seen_urls
    assert hub.COMMUNITY_CATALOG_FALLBACK_URL in seen_urls
    # Must not waste a second timeout hitting dead cloudiny.github.io for community_ports.json
    assert hub.COMMUNITY_CATALOG_URL not in seen_urls


def test_fetch_repo_stars_falls_back_to_codeberg_and_preserves_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog.save_prefs(repo_stars={"cloudiny/dkb-ps5-recomp": 22})

    def fake_get_json(url: str, *, timeout: float = 10.0) -> Any:
        if "api.github.com" in url:
            raise urllib.error.URLError("Connection refused")
        if url.startswith(CODEBERG_API_BASE):
            return [
                {"full_name": "Cloudiny/dkb-ps5-recomp", "stars_count": 3},
                {"full_name": "Cloudiny/totk-ps5-recomp", "stars_count": 5},
            ]
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(catalog, "_http_get_json", fake_get_json)
    stars = catalog.fetch_repo_stars(timeout=2.0)

    assert get_fallback_mirror() == "Codeberg"
    assert stars["cloudiny/dkb-ps5-recomp"] == 22
    assert stars["cloudiny/totk-ps5-recomp"] == 5


def test_resolve_and_download_appimage_codeberg_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    payload = b"fake-appimage-binary-bytes-for-fallback"
    sha = hashlib.sha256(payload).hexdigest()
    cb_dl = f"{CODEBERG_BASE_URL}/Cloudiny/dkb-ps5-recomp/releases/download/v0.5.3/dkb-v0.5.3-linux-x64.AppImage"
    cb_sha = f"{cb_dl}.sha256"

    def fake_get_json(url: str, *, timeout: float = 10.0) -> Any:
        if "api.github.com" in url:
            raise urllib.error.URLError("Connection refused")
        if url == f"{CODEBERG_API_BASE}/repos/Cloudiny/dkb-ps5-recomp/releases/latest":
            return {
                "tag_name": "v0.5.3",
                "assets": [
                    {"name": "dkb-v0.5.3-linux-x64.AppImage", "browser_download_url": cb_dl, "size": len(payload)},
                    {"name": "dkb-v0.5.3-linux-x64.AppImage.sha256", "browser_download_url": cb_sha, "size": 90},
                ],
            }
        raise AssertionError(f"Unexpected URL: {url}")

    def fake_urlopen(req: Any, *, timeout: float = 15.0) -> _FakeHTTPResponse:
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if url == cb_sha:
            return _FakeHTTPResponse(f"{sha}  dkb-v0.5.3-linux-x64.AppImage\n".encode("ascii"))
        if url == cb_dl:
            return _FakeHTTPResponse(payload)
        raise urllib.error.URLError(f"Blocked URL: {url}")

    monkeypatch.setattr(catalog, "_http_get_json", fake_get_json)
    monkeypatch.setattr(catalog, "urlopen_tls", fake_urlopen)

    asset = catalog.resolve_latest_appimage("Cloudiny/dkb-ps5-recomp", timeout=2.0)
    assert asset.tag == "v0.5.3"
    assert asset.url == cb_dl
    assert get_fallback_mirror() == "Codeberg"

    dest = catalog.download_appimage("dkb", asset, dest_dir=tmp_path / "cache")
    assert dest.is_file()
    assert dest.read_bytes() == payload


def test_download_appimage_rewrites_github_asset_url_on_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    payload = b"rewritten-appimage-bytes"
    sha = hashlib.sha256(payload).hexdigest()
    gh_dl = "https://github.com/Cloudiny/orb-ps5-recomp/releases/download/v0.3.1-ps5/orb-linux-x64.AppImage"
    gh_sha = f"{gh_dl}.sha256"
    cb_dl = codeberg_release_asset_url(gh_dl)
    cb_sha = codeberg_release_asset_url(gh_sha)

    def fake_urlopen(req: Any, *, timeout: float = 15.0) -> _FakeHTTPResponse:
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "github.com" in url:
            raise urllib.error.URLError("Connection refused")
        if url == cb_sha:
            return _FakeHTTPResponse(f"{sha}  orb-linux-x64.AppImage\n".encode("ascii"))
        if url == cb_dl:
            return _FakeHTTPResponse(payload)
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(catalog, "urlopen_tls", fake_urlopen)
    asset = catalog.ReleaseAsset(
        tag="v0.3.1-ps5",
        name="orb-linux-x64.AppImage",
        url=gh_dl,
        size=len(payload),
        sha256_url=gh_sha,
    )
    dest = catalog.download_appimage("orbitals", asset, dest_dir=tmp_path / "cache")
    assert dest.read_bytes() == payload
    assert get_fallback_mirror() == "Codeberg"


def test_hub_updater_check_and_download_fall_back_to_codeberg(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    appimg = tmp_path / "PS5RecompHub.AppImage"
    appimg.write_bytes(b"old-hub")
    monkeypatch.setenv("APPIMAGE", str(appimg))

    new_bytes = b"new-hub-v9-9-9-appimage"
    new_sha = hashlib.sha256(new_bytes).hexdigest()
    cb_asset = f"{CODEBERG_BASE_URL}/Cloudiny/ps5-recomp-windows/releases/download/v9.9.9/PS5RecompHub-v9.9.9-linux-x64.AppImage"
    cb_sha = f"{cb_asset}.sha256"

    def fake_get_json(url: str, *, timeout: float = 10.0) -> Any:
        if "api.github.com" in url:
            raise urllib.error.URLError("Connection refused")
        if url == f"{CODEBERG_API_BASE}/repos/Cloudiny/ps5-recomp-windows/releases/latest":
            return {
                "tag_name": "v9.9.9",
                "html_url": f"{CODEBERG_BASE_URL}/Cloudiny/ps5-recomp-windows/releases/tag/v9.9.9",
                "body": "Fallback mirror test release",
                "assets": [
                    {
                        "name": "PS5RecompHub-v9.9.9-linux-x64.AppImage",
                        "browser_download_url": cb_asset,
                        "size": len(new_bytes),
                    },
                    {
                        "name": "PS5RecompHub-v9.9.9-linux-x64.AppImage.sha256",
                        "browser_download_url": cb_sha,
                        "size": 100,
                    },
                ],
            }
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(updater, "_http_get_json", fake_get_json)
    info = updater.check_for_hub_update(current_version="0.4.2", platform="linux")
    assert info is not None
    assert info.tag == "v9.9.9"
    assert info.mirror == "Codeberg"
    assert info.update_kind == "linux_appimage"
    assert info.asset_url == cb_asset
    assert get_fallback_mirror() == "Codeberg"

    # Also test download_verified_asset rewriting a GitHub URL to Codeberg when GitHub is blocked.
    gh_asset = "https://github.com/Cloudiny/ps5-recomp-windows/releases/download/v9.9.9/PS5RecompHub-v9.9.9-linux-x64.AppImage"
    gh_sha = f"{gh_asset}.sha256"

    def fake_urlopen(req: Any, *, timeout: float = 15.0) -> _FakeHTTPResponse:
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "github.com" in url:
            raise urllib.error.URLError("Connection refused")
        if url == cb_sha:
            return _FakeHTTPResponse(f"{new_sha}  PS5RecompHub-v9.9.9-linux-x64.AppImage\n".encode("ascii"))
        if url == cb_asset:
            return _FakeHTTPResponse(new_bytes)
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(updater, "urlopen_tls", fake_urlopen)
    out = updater.download_verified_asset(gh_asset, gh_sha, tmp_path / "dl.AppImage")
    assert out.read_bytes() == new_bytes


def test_ensure_linux_ps5_kit_falls_back_to_codeberg(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    monkeypatch.delenv("PS5_SDK_SRC", raising=False)

    fake_tar_bytes = b"fake-ps5-kit-archive"
    fake_digest = hashlib.sha256(fake_tar_bytes).hexdigest()
    monkeypatch.setattr(wsl_runtime, "SDK_DIGEST", fake_digest)

    seen_urls: list[str] = []

    def fake_urlopen(req: Any, *, timeout: float = 15.0) -> _FakeHTTPResponse:
        url = req.full_url if hasattr(req, "full_url") else str(req)
        seen_urls.append(url)
        if "github.com" in url:
            raise urllib.error.URLError("Connection refused")
        if url == hub.SDK_SHARED_FALLBACK_URL:
            return _FakeHTTPResponse(fake_tar_bytes)
        raise AssertionError(f"Unexpected URL: {url}")

    def fake_tar_run(cmd: list[str], check: bool = False, **kwargs: Any) -> Any:
        # cmd = ["tar", "--zstd", "-xf", archive, "-C", stage]
        stage = Path(cmd[-1])
        clang = stage / "ps5-kit" / "tools" / "bin" / "clang"
        clang.parent.mkdir(parents=True, exist_ok=True)
        clang.write_bytes(b"#!/bin/sh\n")
        return None

    monkeypatch.setattr(wsl_runtime, "urlopen_tls", fake_urlopen)
    monkeypatch.setattr(wsl_runtime.subprocess, "run", fake_tar_run)

    kit_dir = wsl_runtime.ensure_linux_ps5_kit()
    assert kit_dir == fake_home / "ps5-kit"
    assert (kit_dir / "tools" / "bin" / "clang").is_file()
    assert seen_urls == [hub.SDK_SHARED_URL, hub.SDK_SHARED_FALLBACK_URL]
    assert get_fallback_mirror() == "Codeberg"


def test_bug_report_issue_url_uses_codeberg_when_fallback_active() -> None:
    gh_url = bug_report.build_github_issue_url("Cloudiny/dkb-ps5-recomp", "Test", "Body")
    assert gh_url.startswith("https://github.com/Cloudiny/dkb-ps5-recomp/issues/new?")

    mark_mirror_source("catalog", "Codeberg")
    cb_url = bug_report.build_github_issue_url("Cloudiny/dkb-ps5-recomp", "Test", "Body")
    assert cb_url.startswith(f"{CODEBERG_BASE_URL}/Cloudiny/dkb-ps5-recomp/issues/new?")


def test_port_updates_probe_falls_back_to_codeberg_and_skips_dead_github(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
    from hub import gui

    ports = [
        catalog.PortEntry.from_dict(
            {"id": "dkb", "title_id": "PPSA99200", "name": "DKB", "repo": "Cloudiny/dkb-ps5-recomp", "status": "playable"}
        ),
        catalog.PortEntry.from_dict(
            {"id": "totk", "title_id": "PPSA99199", "name": "TOTK", "repo": "Cloudiny/totk-ps5-recomp", "status": "playable"}
        ),
    ]
    seen_urls: list[str] = []

    def fake_urlopen(req: Any, *, timeout: float = 15.0) -> _FakeHTTPResponse:
        url = req.full_url if hasattr(req, "full_url") else str(req)
        seen_urls.append(url)
        if "github.com" in url:
            raise urllib.error.URLError("Connection refused")
        if url.endswith("/Cloudiny/dkb-ps5-recomp/releases/latest"):
            return _FakeHTTPResponse(
                json.dumps({"tag_name": "v0.5.3", "body": "Fast Update Only"}).encode("utf-8")
            )
        if url.endswith("/Cloudiny/totk-ps5-recomp/releases/latest"):
            return _FakeHTTPResponse(
                json.dumps({"tag_name": "v0.1.15", "body": "Full Rebuild Required"}).encode("utf-8")
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(hub, "urlopen_tls", fake_urlopen)
    emitted: list[dict[str, Any]] = []
    thr = gui.PortUpdatesProbeThread(ports, force=True)
    thr.probed.connect(lambda d: emitted.append(d))
    thr.run()

    assert emitted and set(emitted[0].keys()) == {"dkb", "totk"}
    assert emitted[0]["dkb"]["tag"] == "v0.5.3"
    assert emitted[0]["dkb"]["mode"] == "fast"
    assert emitted[0]["totk"]["tag"] == "v0.1.15"
    assert emitted[0]["totk"]["mode"] == "full"
    assert get_fallback_mirror() == "Codeberg"
    # Second port must NOT waste time hitting dead GitHub again after first port marked it unreachable.
    gh_hits = [u for u in seen_urls if "github.com" in u]
    assert len(gh_hits) == 2  # 1x api.github.com + 1x releases.atom on first port only


def test_gui_displays_fallback_mirror_badge_when_codeberg_active() -> None:
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
    from hub import gui

    win = gui.PS5RecompHubWindow(offline_preview=True)
    try:
        assert win._mirror_btn.isHidden() is True
        assert win._workspace._ws_mirror_btn.isHidden() is True
        assert win._site_btn.text() == "GitHub ↗"

        mark_mirror_source("catalog", "Codeberg")
        win._refresh_mirror_badge()

        assert win._mirror_btn.isHidden() is False
        assert "Codeberg" in win._mirror_btn.text()
        assert win._workspace._ws_mirror_btn.isHidden() is False
        assert "Codeberg" in win._workspace._ws_mirror_btn.text()
        assert win._site_btn.text() == "Codeberg ↗"
        assert win._workspace._ws_github_btn.text() == "Codeberg ↗"

        reset_fallback_mirror()
        win._refresh_mirror_badge()
        assert win._mirror_btn.isHidden() is True
        assert win._workspace._ws_mirror_btn.isHidden() is True
        assert win._site_btn.text() == "GitHub ↗"
    finally:
        win.close()
