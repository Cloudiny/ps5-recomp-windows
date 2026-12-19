# ps5-recomp-windows — TDD tests for v0.2.0 self-updater & core-update packaging.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Automated tests for hub.updater, version/User-Agent wiring, and --core-only packaging."""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import stat
import subprocess
import sys
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import hub  # noqa: E402
from hub import catalog, wsl_runtime  # noqa: E402


class _TestHTTPServer:
    """Minimal threaded HTTP server for real urllib requests in updater tests."""

    def __init__(self, routes: dict[str, tuple[int, bytes, str]]) -> None:
        self.routes = routes
        self.requests: list[tuple[str, str]] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                ua = self.headers.get("User-Agent", "")
                outer.requests.append((self.path, ua))
                entry = outer.routes.get(self.path)
                if entry is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                status, body, content_type = entry
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def __enter__(self) -> _TestHTTPServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


def _write_core_zip(
    path: Path,
    entries: dict[str, bytes],
    *,
    symlinks: list[tuple[str, str]] | None = None,
) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
        for link_name, target in symlinks or []:
            info = zipfile.ZipInfo(link_name)
            info.create_system = 3  # Unix
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, target.encode("utf-8"))
    return path


def test_version_abi_and_dynamic_user_agents() -> None:
    assert hub.__version__ == "0.3.7"
    assert hub.RUNTIME_ABI_VERSION == 2
    assert f"PS5RecompHub/{hub.__version__}" in catalog.USER_AGENT
    assert f"PS5RecompHub/{hub.__version__}" in wsl_runtime.USER_AGENT


def test_parse_semver_and_is_newer_version() -> None:
    from hub.updater import is_newer_version, parse_semver

    assert parse_semver("0.2.0")[:3] == (0, 2, 0)
    assert parse_semver("v0.2.1")[:3] == (0, 2, 1)
    assert parse_semver("1.10.3-beta.1") == (1, 10, 3, ("beta", 1))

    assert is_newer_version("v0.2.1", "0.2.0") is True
    assert is_newer_version("0.10.0", "0.2.0") is True
    assert is_newer_version("1.10.3", "1.10.3-beta.1") is True
    assert is_newer_version("1.10.3-beta.2", "1.10.3-beta.1") is True

    assert is_newer_version("0.2.0", "0.2.0") is False
    assert is_newer_version("v0.2.0", "0.2.0") is False
    assert is_newer_version("0.1.9", "0.2.0") is False
    assert is_newer_version("1.10.3-beta.1", "1.10.3") is False


def _release_payload(
    *,
    tag: str = "v0.2.1",
    body: str = "Bug fixes",
    assets: list[dict[str, Any]] | None = None,
) -> bytes:
    if assets is None:
        assets = [
            {
                "name": f"PS5RecompHub-{tag}-linux-x64.AppImage",
                "browser_download_url": f"https://example.invalid/PS5RecompHub-{tag}-linux-x64.AppImage",
                "size": 12345,
            },
            {
                "name": f"PS5RecompHub-{tag}-linux-x64.AppImage.sha256",
                "browser_download_url": f"https://example.invalid/PS5RecompHub-{tag}-linux-x64.AppImage.sha256",
                "size": 96,
            },
            {
                "name": f"PS5RecompHub-{tag}-windows-core-update.zip",
                "browser_download_url": f"https://example.invalid/PS5RecompHub-{tag}-windows-core-update.zip",
                "size": 5432,
            },
            {
                "name": f"PS5RecompHub-{tag}-windows-core-update.zip.sha256",
                "browser_download_url": f"https://example.invalid/PS5RecompHub-{tag}-windows-core-update.zip.sha256",
                "size": 96,
            },
        ]
    return json.dumps(
        {
            "tag_name": tag,
            "html_url": f"https://github.com/Cloudiny/ps5-recomp-windows/releases/tag/{tag}",
            "body": body,
            "assets": assets,
        }
    ).encode("utf-8")


def test_check_for_hub_update_linux_appimage_writable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hub.updater import check_for_hub_update

    appimg = tmp_path / "PS5RecompHub.AppImage"
    appimg.write_bytes(b"old-appimage")
    monkeypatch.setenv("APPIMAGE", str(appimg))

    routes = {
        "/repos/Cloudiny/ps5-recomp-windows/releases/latest": (
            200,
            _release_payload(tag="v0.2.1"),
            "application/json",
        )
    }
    with _TestHTTPServer(routes) as srv:
        info = check_for_hub_update(
            current_version="0.2.0",
            platform="linux",
            api_base=srv.base_url,
        )

    assert info is not None
    assert info.update_kind == "linux_appimage"
    assert info.latest_version == "0.2.1"
    assert info.tag == "v0.2.1"
    assert info.asset_name == "PS5RecompHub-v0.2.1-linux-x64.AppImage"
    assert info.sha256_url is not None and info.sha256_url.endswith(".AppImage.sha256")
    assert any(f"PS5RecompHub/{hub.__version__}" in ua for _, ua in srv.requests)


def test_check_for_hub_update_linux_without_appimage_falls_back_to_manual(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hub.updater import check_for_hub_update

    monkeypatch.delenv("APPIMAGE", raising=False)
    routes = {
        "/repos/Cloudiny/ps5-recomp-windows/releases/latest": (
            200,
            _release_payload(tag="v0.2.1"),
            "application/json",
        )
    }
    with _TestHTTPServer(routes) as srv:
        info = check_for_hub_update(
            current_version="0.2.0",
            platform="linux",
            api_base=srv.base_url,
        )

    assert info is not None
    assert info.update_kind == "manual_release"


def test_check_for_hub_update_windows_core_zip_and_reinstall_marker(tmp_path: Path) -> None:
    from hub.updater import check_for_hub_update

    win_root = _make_fake_windows_install(tmp_path / "win_hub")

    routes_normal = {
        "/repos/Cloudiny/ps5-recomp-windows/releases/latest": (
            200,
            _release_payload(tag="v0.2.1", body="Core update available."),
            "application/json",
        )
    }
    with _TestHTTPServer(routes_normal) as srv:
        info = check_for_hub_update(
            current_version="0.2.0",
            platform="win32",
            hub_install_root=win_root,
            api_base=srv.base_url,
        )

    assert info is not None
    assert info.update_kind == "windows_core_zip"
    assert info.asset_name == "PS5RecompHub-v0.2.1-windows-core-update.zip"
    assert info.sha256_url is not None and info.sha256_url.endswith("-core-update.zip.sha256")

    routes_reinstall = {
        "/repos/Cloudiny/ps5-recomp-windows/releases/latest": (
            200,
            _release_payload(
                tag="v0.3.0",
                body="Python runtime upgraded [requires-full-reinstall].",
            ),
            "application/json",
        )
    }
    with _TestHTTPServer(routes_reinstall) as srv:
        info_reinstall = check_for_hub_update(
            current_version="0.2.0",
            platform="win32",
            hub_install_root=win_root,
            api_base=srv.base_url,
        )

    assert info_reinstall is not None
    assert info_reinstall.update_kind == "manual_release"


def test_check_for_hub_update_returns_none_when_not_newer() -> None:
    from hub.updater import check_for_hub_update

    routes = {
        "/repos/Cloudiny/ps5-recomp-windows/releases/latest": (
            200,
            _release_payload(tag="v0.2.0"),
            "application/json",
        )
    }
    with _TestHTTPServer(routes) as srv:
        assert (
            check_for_hub_update(
                current_version="0.2.0",
                platform="win32",
                api_base=srv.base_url,
            )
            is None
        )


def test_download_verified_asset_success_and_sha_mismatch(tmp_path: Path) -> None:
    from hub.updater import download_verified_asset

    payload = b"verified-binary-payload-123456"
    good_sha = hashlib.sha256(payload).hexdigest()
    bad_sha = "0" * 64

    routes = {
        "/asset.bin": (200, payload, "application/octet-stream"),
        "/asset.bin.sha256": (200, f"{good_sha}  asset.bin\n".encode("ascii"), "text/plain"),
        "/asset.bin.badsha": (200, f"{bad_sha}  asset.bin\n".encode("ascii"), "text/plain"),
    }

    with _TestHTTPServer(routes) as srv:
        dest_ok = tmp_path / "good" / "asset.bin"
        out = download_verified_asset(
            f"{srv.base_url}/asset.bin",
            f"{srv.base_url}/asset.bin.sha256",
            dest_ok,
        )
        assert out == dest_ok
        assert dest_ok.read_bytes() == payload
        assert not (dest_ok.parent / "asset.bin.part").exists()

        dest_bad = tmp_path / "bad" / "asset.bin"
        with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
            download_verified_asset(
                f"{srv.base_url}/asset.bin",
                f"{srv.base_url}/asset.bin.badsha",
                dest_bad,
            )
        assert not dest_bad.exists()
        assert not (dest_bad.parent / "asset.bin.part").exists()


def test_apply_linux_appimage_update_stages_chmods_and_replaces(tmp_path: Path) -> None:
    from hub.updater import apply_linux_appimage_update

    target_dir = tmp_path / "bin"
    target_dir.mkdir()
    target = target_dir / "PS5RecompHub.AppImage"
    target.write_bytes(b"old-binary")
    os.chmod(target, 0o644)

    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir()
    downloaded = dl_dir / "PS5RecompHub-v0.2.1-linux-x64.AppImage"
    downloaded.write_bytes(b"new-binary-elf")

    result = apply_linux_appimage_update(downloaded, target)
    assert result == target
    assert target.read_bytes() == b"new-binary-elf"
    mode = stat.S_IMODE(target.stat().st_mode)
    assert mode == 0o755
    # Ensure no leftover staging files in target directory
    assert [p.name for p in target_dir.iterdir()] == ["PS5RecompHub.AppImage"]


def _make_fake_windows_install(root: Path) -> Path:
    project = root / "project"
    (project / "hub").mkdir(parents=True)
    (project / "hub" / "__init__.py").write_text('__version__ = "0.2.0"\n', encoding="utf-8")
    (project / "hub" / "stale_old_module.py").write_text("# stale\n", encoding="utf-8")
    (project / "assets").mkdir()
    (project / "assets" / "hub-icon.png").write_bytes(b"old-icon")
    (project / "wsl-rootfs.tar").write_bytes(b"BIG-ROOTFS")
    (project / "ps5-kit-v1.tar.zst").write_bytes(b"BIG-SDK")
    (root / "runtime").mkdir()
    (root / "runtime" / "pythonw.exe").write_bytes(b"PYEXE")
    (root / "out").mkdir()
    (root / "out" / "save.txt").write_text("keep-me", encoding="utf-8")
    (root / "PS5RecompHub.exe").write_bytes(b"LAUNCHER")
    return root


def test_apply_windows_core_update_rejects_unsafe_and_incompatible_zips(tmp_path: Path) -> None:
    from hub.updater import apply_windows_core_update

    install = _make_fake_windows_install(tmp_path / "install")
    valid_manifest = json.dumps({"version": "0.2.1", "min_runtime_abi": 2}).encode("utf-8")

    # 1. Path traversal
    traversal_zip = _write_core_zip(
        tmp_path / "traversal.zip",
        {"manifest.json": valid_manifest, "../escape.txt": b"pwn"},
    )
    with pytest.raises(ValueError):
        apply_windows_core_update(traversal_zip, install)

    # 2. Absolute path
    abs_zip = _write_core_zip(
        tmp_path / "abs.zip",
        {"manifest.json": valid_manifest, "/etc/passwd": b"pwn"},
    )
    with pytest.raises(ValueError):
        apply_windows_core_update(abs_zip, install)

    # 3. Symlink entry
    sym_zip = _write_core_zip(
        tmp_path / "sym.zip",
        {"manifest.json": valid_manifest, "hub/__init__.py": b"ok"},
        symlinks=[("hub/evil_link", "/etc/passwd")],
    )
    with pytest.raises(ValueError):
        apply_windows_core_update(sym_zip, install)

    # 4. Disallowed member outside allowlist
    disallowed_zip = _write_core_zip(
        tmp_path / "disallowed.zip",
        {"manifest.json": valid_manifest, "runtime/pythonw.exe": b"trojan"},
    )
    with pytest.raises(ValueError):
        apply_windows_core_update(disallowed_zip, install)

    # 5. Incompatible min_runtime_abi > RUNTIME_ABI_VERSION
    abi_zip = _write_core_zip(
        tmp_path / "bad_abi.zip",
        {
            "manifest.json": json.dumps({"version": "0.9.0", "min_runtime_abi": 99}).encode("utf-8"),
            "hub/__init__.py": b'__version__ = "0.9.0"\n',
        },
    )
    with pytest.raises(ValueError):
        apply_windows_core_update(abi_zip, install)

    # Original install must remain completely untouched
    assert (install / "project" / "hub" / "__init__.py").read_text(encoding="utf-8") == '__version__ = "0.2.0"\n'
    assert (install / "project" / "hub" / "stale_old_module.py").is_file()
    assert (install / "runtime" / "pythonw.exe").read_bytes() == b"PYEXE"


def test_apply_windows_core_update_swaps_hub_and_assets_preserving_runtime(tmp_path: Path) -> None:
    from hub.updater import apply_windows_core_update

    install = _make_fake_windows_install(tmp_path / "install")
    good_zip = _write_core_zip(
        tmp_path / "core-update.zip",
        {
            "manifest.json": json.dumps({"version": "0.2.1", "min_runtime_abi": 2}).encode("utf-8"),
            "hub/__init__.py": b'__version__ = "0.2.1"\n',
            "hub/new_mod.py": b"NEW = True\n",
            "assets/hub-icon.png": b"new-icon",
            "README.md": b"updated readme\n",
        },
    )

    manifest = apply_windows_core_update(good_zip, install)
    assert manifest["version"] == "0.2.1"
    assert (install / "project" / "hub" / "__init__.py").read_bytes() == b'__version__ = "0.2.1"\n'
    assert (install / "project" / "hub" / "new_mod.py").is_file()
    assert not (install / "project" / "hub" / "stale_old_module.py").exists()
    assert (install / "project" / "assets" / "hub-icon.png").read_bytes() == b"new-icon"
    assert (install / "project" / "README.md").read_bytes() == b"updated readme\n"

    # Preserved large/runtime/output artifacts
    assert (install / "project" / "wsl-rootfs.tar").read_bytes() == b"BIG-ROOTFS"
    assert (install / "project" / "ps5-kit-v1.tar.zst").read_bytes() == b"BIG-SDK"
    assert (install / "runtime" / "pythonw.exe").read_bytes() == b"PYEXE"
    assert (install / "out" / "save.txt").read_text(encoding="utf-8") == "keep-me"


def test_relaunch_hub_linux_clears_appimage_env_and_windows_spawns_exe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hub.updater import relaunch_hub

    appimg = tmp_path / "PS5RecompHub.AppImage"
    appimg.write_bytes(b"appimage")
    monkeypatch.setenv("APPIMAGE", str(appimg))
    monkeypatch.setenv("APPDIR", "/tmp/.mount_old")
    monkeypatch.setenv("ARGV0", "PS5RecompHub.AppImage")
    monkeypatch.setenv("OWD", "/tmp")
    monkeypatch.setenv("PYTHONPATH", "/tmp/.mount_old/usr/share/ps5-recomp-hub")
    monkeypatch.setenv("KEEP_CUSTOM_VAR", "1")

    spawned: list[tuple[list[str], dict[str, str]]] = []
    exited: list[int] = []

    relaunch_hub(
        platform="linux",
        spawn_fn=lambda cmd, env: spawned.append((list(cmd), dict(env))),
        exit_fn=lambda code: exited.append(code),
    )

    assert len(spawned) == 1
    cmd, child_env = spawned[0]
    assert cmd == [str(appimg)]
    for var in ("APPIMAGE", "APPDIR", "ARGV0", "OWD", "PYTHONPATH"):
        assert var not in child_env
    assert child_env.get("KEEP_CUSTOM_VAR") == "1"
    assert exited == [0]

    # Windows relaunch resolves PS5RecompHub.exe
    win_root = tmp_path / "win_hub"
    win_root.mkdir()
    win_exe = win_root / "PS5RecompHub.exe"
    win_exe.write_bytes(b"MZ")

    win_spawned: list[tuple[list[str], dict[str, str]]] = []
    win_exited: list[int] = []
    relaunch_hub(
        platform="win32",
        hub_install_root=win_root,
        spawn_fn=lambda cmd, env: win_spawned.append((list(cmd), dict(env))),
        exit_fn=lambda code: win_exited.append(code),
    )
    assert len(win_spawned) == 1
    assert win_spawned[0][0] == [str(win_exe)]
    assert win_exited == [0]


def test_make_windows_hub_core_only_cli_emits_valid_zip_and_sha256(tmp_path: Path) -> None:
    out_zip = tmp_path / "PS5RecompHub-core.zip"
    res = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "make_windows_hub.py"),
            "--core-only",
            "--out",
            str(out_zip),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert out_zip.is_file(), res.stdout + res.stderr
    sha_file = Path(f"{out_zip}.sha256")
    assert sha_file.is_file()

    expected_sha = sha_file.read_text(encoding="ascii").split()[0].lower()
    actual_sha = hashlib.sha256(out_zip.read_bytes()).hexdigest()
    assert actual_sha == expected_sha

    with zipfile.ZipFile(out_zip, "r") as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "hub/__init__.py" in names
        assert "assets/hub-icon.png" in names
        assert not any("wsl-rootfs.tar" in n for n in names)
        assert not any("ps5-kit-v1.tar.zst" in n for n in names)
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["version"] == hub.__version__
        assert manifest["min_runtime_abi"] == hub.RUNTIME_ABI_VERSION


def test_apply_windows_core_update_transactional_rollback_on_mid_swap_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hub.updater as updater
    from hub.updater import apply_windows_core_update

    install = _make_fake_windows_install(tmp_path / "install")
    (install / "project" / "README.md").write_text("old readme\n", encoding="utf-8")
    good_zip = _write_core_zip(
        tmp_path / "core-update.zip",
        {
            "manifest.json": json.dumps({"version": "0.2.1", "min_runtime_abi": 2}).encode("utf-8"),
            "hub/__init__.py": b'__version__ = "0.2.1"\n',
            "assets/hub-icon.png": b"new-icon",
            "README.md": b"new readme\n",
        },
    )

    real_replace = os.replace
    target_hub = install / "project" / "hub"

    def fail_on_hub_install(src: Path | str, dst: Path | str) -> None:
        if Path(dst) == target_hub and "staging" in str(src):
            raise OSError("simulated mid-swap disk failure")
        real_replace(src, dst)

    monkeypatch.setattr(updater.os, "replace", fail_on_hub_install)
    with pytest.raises(OSError, match="simulated mid-swap disk failure"):
        apply_windows_core_update(good_zip, install)

    # Both assets/ and hub/ and README.md must be completely restored intact
    assert (install / "project" / "assets" / "hub-icon.png").read_bytes() == b"old-icon"
    assert (install / "project" / "hub" / "__init__.py").read_text(encoding="utf-8") == '__version__ = "0.2.0"\n'
    assert (install / "project" / "hub" / "stale_old_module.py").is_file()
    assert (install / "project" / "README.md").read_text(encoding="utf-8") == "old readme\n"
    leftover = [p.name for p in (install / "project").iterdir() if ".old." in p.name or "staging" in p.name]
    assert leftover == []

    # Transient PermissionError on replace should succeed after brief retry
    attempts = {"count": 0}

    def transient_perm_error(src: Path | str, dst: Path | str) -> None:
        if Path(dst) == target_hub and "staging" in str(src) and attempts["count"] == 0:
            attempts["count"] += 1
            raise PermissionError("simulated AV scanner lock")
        real_replace(src, dst)

    monkeypatch.setattr(updater.os, "replace", transient_perm_error)
    manifest = apply_windows_core_update(good_zip, install)
    assert manifest["version"] == "0.2.1"
    assert attempts["count"] == 1
    assert (install / "project" / "hub" / "__init__.py").read_bytes() == b'__version__ = "0.2.1"\n'
    assert (install / "project" / "assets" / "hub-icon.png").read_bytes() == b"new-icon"


def test_apply_windows_core_update_rejects_backslash_drive_nul_colon_fifo_bool_and_missing_manifest(
    tmp_path: Path,
) -> None:
    from hub.updater import apply_windows_core_update

    install = _make_fake_windows_install(tmp_path / "install")
    valid_manifest = json.dumps({"version": "0.2.1", "min_runtime_abi": 2}).encode("utf-8")

    bad_entries_list: list[dict[str, bytes]] = [
        {"manifest.json": valid_manifest, "..\\escape.txt": b"pwn"},
        {"manifest.json": valid_manifest, "C:evil.txt": b"pwn"},
        {"manifest.json": valid_manifest, "hub/stream:ads.py": b"pwn"},
        {
            "manifest.json": json.dumps({"version": "0.2.1", "min_runtime_abi": True}).encode("utf-8"),
            "hub/__init__.py": b"ok",
        },
        {"hub/__init__.py": b"no manifest"},
    ]
    for idx, entries in enumerate(bad_entries_list):
        zpath = _write_core_zip(tmp_path / f"bad_{idx}.zip", entries)
        with pytest.raises(ValueError):
            apply_windows_core_update(zpath, install)

    # NUL byte in ZIP filename (tested directly against _validate_core_zip_member since
    # Python's ZipFile reader strips at NUL on read)
    from hub.updater import _validate_core_zip_member

    nul_info = zipfile.ZipInfo("hub/bad.py")
    nul_info.filename = "hub/bad\x00.py"
    with pytest.raises(ValueError):
        _validate_core_zip_member(nul_info)

    # Non-regular Unix mode (FIFO)
    fifo_zip = tmp_path / "fifo.zip"
    with zipfile.ZipFile(fifo_zip, "w") as zf:
        zf.writestr("manifest.json", valid_manifest)
        info = zipfile.ZipInfo("hub/pipe")
        info.create_system = 3
        info.external_attr = (stat.S_IFIFO | 0o644) << 16
        zf.writestr(info, b"")
    with pytest.raises(ValueError):
        apply_windows_core_update(fifo_zip, install)


def test_url_scheme_rejection_and_non_ascii_sha256(tmp_path: Path) -> None:
    from hub.updater import check_for_hub_update, download_verified_asset

    with pytest.raises(ValueError):
        check_for_hub_update(api_base="file:///etc")

    dest = tmp_path / "out.bin"
    with pytest.raises(ValueError):
        download_verified_asset("file:///etc/passwd", "http://127.0.0.1/a.sha256", dest)
    with pytest.raises(ValueError):
        download_verified_asset("http://127.0.0.1/a", "file:///etc/passwd", dest)

    routes = {
        "/asset.bin": (200, b"payload", "application/octet-stream"),
        "/asset.bin.sha256": (200, b"\xff\xfe" + b"a" * 64, "text/plain"),
    }
    with _TestHTTPServer(routes) as srv:
        with pytest.raises(RuntimeError, match="ASCII"):
            download_verified_asset(
                f"{srv.base_url}/asset.bin",
                f"{srv.base_url}/asset.bin.sha256",
                dest,
            )


def test_check_for_hub_update_malformed_release_json(tmp_path: Path) -> None:
    from hub.updater import check_for_hub_update

    win_root = _make_fake_windows_install(tmp_path / "win_hub")

    # 1. size: null on valid asset
    routes_null_size = {
        "/repos/Cloudiny/ps5-recomp-windows/releases/latest": (
            200,
            _release_payload(
                tag="v0.2.1",
                assets=[
                    {
                        "name": "PS5RecompHub-v0.2.1-windows-core-update.zip",
                        "browser_download_url": "https://example.invalid/core.zip",
                        "size": None,
                    },
                    {
                        "name": "PS5RecompHub-v0.2.1-windows-core-update.zip.sha256",
                        "browser_download_url": "https://example.invalid/core.zip.sha256",
                        "size": None,
                    },
                ],
            ),
            "application/json",
        )
    }
    with _TestHTTPServer(routes_null_size) as srv:
        info = check_for_hub_update(
            current_version="0.2.0",
            platform="win32",
            hub_install_root=win_root,
            api_base=srv.base_url,
        )
    assert info is not None
    assert info.update_kind == "windows_core_zip"
    assert info.size == 0

    # 2. Missing browser_download_url falls back to manual_release
    routes_no_url = {
        "/repos/Cloudiny/ps5-recomp-windows/releases/latest": (
            200,
            _release_payload(
                tag="v0.2.1",
                assets=[
                    {"name": "PS5RecompHub-v0.2.1-windows-core-update.zip", "size": 100},
                    {
                        "name": "PS5RecompHub-v0.2.1-windows-core-update.zip.sha256",
                        "browser_download_url": "https://example.invalid/core.zip.sha256",
                    },
                ],
            ),
            "application/json",
        )
    }
    with _TestHTTPServer(routes_no_url) as srv:
        info_no_url = check_for_hub_update(
            current_version="0.2.0",
            platform="win32",
            hub_install_root=win_root,
            api_base=srv.base_url,
        )
    assert info_no_url is not None
    assert info_no_url.update_kind == "manual_release"

    # 3. Non-dict JSON payload raises ValueError
    routes_non_dict = {
        "/repos/Cloudiny/ps5-recomp-windows/releases/latest": (
            200,
            b"[]",
            "application/json",
        )
    }
    with _TestHTTPServer(routes_non_dict) as srv:
        with pytest.raises(ValueError):
            check_for_hub_update(current_version="0.2.0", platform="win32", api_base=srv.base_url)


def test_check_for_hub_update_linux_non_writable_appimage_falls_back_to_manual(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hub.updater import check_for_hub_update

    appimg = tmp_path / "PS5RecompHub.AppImage"
    appimg.write_bytes(b"ro-appimage")
    os.chmod(appimg, 0o444)
    monkeypatch.setenv("APPIMAGE", str(appimg))
    try:
        routes = {
            "/repos/Cloudiny/ps5-recomp-windows/releases/latest": (
                200,
                _release_payload(tag="v0.2.1"),
                "application/json",
            )
        }
        with _TestHTTPServer(routes) as srv:
            info = check_for_hub_update(
                current_version="0.2.0",
                platform="linux",
                api_base=srv.base_url,
            )
        assert info is not None
        assert info.update_kind == "manual_release"
    finally:
        os.chmod(appimg, 0o644)


def test_relaunch_hub_clears_hub_root_and_resolves_exe_from_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hub.updater import relaunch_hub

    monkeypatch.setenv("PS5_RECOMP_HUB_ROOT", "/stale/hub/root")
    appimg = tmp_path / "PS5RecompHub.AppImage"
    appimg.write_bytes(b"appimage")
    monkeypatch.setenv("APPIMAGE", str(appimg))

    linux_spawned: list[tuple[list[str], dict[str, str]]] = []
    relaunch_hub(
        platform="linux",
        spawn_fn=lambda cmd, env: linux_spawned.append((list(cmd), dict(env))),
        exit_fn=lambda code: None,
    )
    assert "PS5_RECOMP_HUB_ROOT" not in linux_spawned[0][1]

    win_root = tmp_path / "win_hub"
    (win_root / "project").mkdir(parents=True)
    win_exe = win_root / "PS5RecompHub.exe"
    win_exe.write_bytes(b"MZ")

    win_spawned: list[tuple[list[str], dict[str, str]]] = []
    win_exited: list[int] = []
    relaunch_hub(
        platform="win32",
        hub_install_root=win_root / "project",
        spawn_fn=lambda cmd, env: win_spawned.append((list(cmd), dict(env))),
        exit_fn=lambda code: win_exited.append(code),
    )
    assert win_spawned[0][0] == [str(win_exe)]
    assert "PS5_RECOMP_HUB_ROOT" not in win_spawned[0][1]
    assert win_exited == [0]


def test_check_for_hub_update_windows_readonly_or_missing_exe_falls_back_to_manual(
    tmp_path: Path,
) -> None:
    from hub.updater import check_for_hub_update

    routes = {
        "/repos/Cloudiny/ps5-recomp-windows/releases/latest": (
            200,
            _release_payload(tag="v0.2.1", body="Core update."),
            "application/json",
        )
    }

    # 1. Missing PS5RecompHub.exe -> manual_release
    no_exe_root = tmp_path / "no_exe"
    (no_exe_root / "project").mkdir(parents=True)
    with _TestHTTPServer(routes) as srv:
        info_no_exe = check_for_hub_update(
            current_version="0.2.0",
            platform="win32",
            hub_install_root=no_exe_root,
            api_base=srv.base_url,
        )
    assert info_no_exe is not None
    assert info_no_exe.update_kind == "manual_release"

    # 2. Present exe but read-only project dir -> manual_release
    ro_root = _make_fake_windows_install(tmp_path / "ro_hub")
    proj_dir = ro_root / "project"
    os.chmod(proj_dir, 0o555)
    try:
        with _TestHTTPServer(routes) as srv:
            info_ro = check_for_hub_update(
                current_version="0.2.0",
                platform="win32",
                hub_install_root=ro_root,
                api_base=srv.base_url,
            )
        assert info_ro is not None
        assert info_ro.update_kind == "manual_release"
    finally:
        os.chmod(proj_dir, 0o755)


def test_check_for_hub_update_rejects_unsafe_asset_names(tmp_path: Path) -> None:
    from hub.updater import _find_asset_pair, check_for_hub_update

    win_root = _make_fake_windows_install(tmp_path / "win_hub")
    unsafe_names = [
        "../evil-windows-core-update.zip",
        "sub/evil-windows-core-update.zip",
        "sub\\evil-windows-core-update.zip",
        "C:evil-windows-core-update.zip",
        "bad\x00-windows-core-update.zip",
        "..\\evil-windows-core-update.zip",
    ]
    for bad in unsafe_names:
        assets = [
            {
                "name": bad,
                "browser_download_url": "https://example.invalid/evil.zip",
                "size": 100,
            },
            {
                "name": f"{bad}.sha256",
                "browser_download_url": "https://example.invalid/evil.zip.sha256",
                "size": 64,
            },
        ]
        assert _find_asset_pair(assets, "-core-update.zip") is None

        routes = {
            "/repos/Cloudiny/ps5-recomp-windows/releases/latest": (
                200,
                _release_payload(tag="v0.2.1", assets=assets),
                "application/json",
            )
        }
        with _TestHTTPServer(routes) as srv:
            info = check_for_hub_update(
                current_version="0.2.0",
                platform="win32",
                hub_install_root=win_root,
                api_base=srv.base_url,
            )
        assert info is not None
        assert info.update_kind == "manual_release"
        assert info.asset_name is None


def test_check_for_hub_update_invalid_release_url_falls_back_to_github_tag(tmp_path: Path) -> None:
    from hub.updater import check_for_hub_update

    win_root = _make_fake_windows_install(tmp_path / "win_hub")
    for bad_url in ("javascript:alert(1)", "file:///etc/passwd", "ftp://example.invalid/x", ""):
        payload = json.dumps(
            {
                "tag_name": "v0.2.1",
                "html_url": bad_url,
                "body": "Core update.",
                "assets": [],
            }
        ).encode("utf-8")
        routes = {
            "/repos/Cloudiny/ps5-recomp-windows/releases/latest": (
                200,
                payload,
                "application/json",
            )
        }
        with _TestHTTPServer(routes) as srv:
            info = check_for_hub_update(
                current_version="0.2.0",
                platform="win32",
                hub_install_root=win_root,
                api_base=srv.base_url,
            )
        assert info is not None
        assert info.release_url == "https://github.com/Cloudiny/ps5-recomp-windows/releases/tag/v0.2.1"


def test_replace_with_retry_uses_six_attempts_with_progressive_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hub.updater as updater

    src = tmp_path / "src.txt"
    dst = tmp_path / "dst.txt"
    src.write_text("new", encoding="utf-8")
    dst.write_text("old", encoding="utf-8")

    sleeps: list[float] = []
    calls = {"count": 0}
    real_replace = os.replace

    def flaky_replace(a: Path | str, b: Path | str) -> None:
        calls["count"] += 1
        if calls["count"] < 6:
            raise PermissionError("locked")
        real_replace(a, b)

    monkeypatch.setattr(updater.os, "replace", flaky_replace)
    monkeypatch.setattr(updater.time, "sleep", lambda s: sleeps.append(round(s, 4)))

    updater._replace_with_retry(src, dst)
    assert calls["count"] == 6
    assert sleeps == [0.05, 0.1, 0.15, 0.2, 0.25]
    assert dst.read_text(encoding="utf-8") == "new"


def test_v0_2_x_install_upgrades_cleanly_to_v0_3_0_core_update_zip(tmp_path: Path) -> None:
    from hub.updater import apply_windows_core_update
    from scripts.make_windows_hub import build_core_update_zip

    core_zip = build_core_update_zip(tmp_path / "PS5RecompHub-v0.3.7-windows-core-update.zip")
    assert core_zip.is_file()

    expected_new_modules = {
        "hub/artwork.py",
        "hub/ps5_ftp.py",
        "hub/engine_runner.py",
        "hub/mods.py",
        "hub/console_ui.py",
        "hub/game_workspace.py",
    }

    with zipfile.ZipFile(core_zip, "r") as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        manifest_in_zip = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest_in_zip["version"] == "0.3.7"
        assert manifest_in_zip["min_runtime_abi"] == 2
        assert expected_new_modules.issubset(names)
        assert not any("wsl-rootfs.tar" in n for n in names)
        assert not any("ps5-kit-v1.tar.zst" in n for n in names)

    install = _make_fake_windows_install(tmp_path / "v021_win")
    (install / "project" / "hub" / "__init__.py").write_text('__version__ = "0.2.1"\n', encoding="utf-8")
    (install / "project" / "hub" / "__pycache__").mkdir(parents=True, exist_ok=True)
    (install / "project" / "hub" / "__pycache__" / "stale.pyc").write_bytes(b"OLD")
    (install / "project" / ".hub.old.99999").mkdir(parents=True, exist_ok=True)
    (install / "project" / ".core-update-staging-99999").mkdir(parents=True, exist_ok=True)

    applied_manifest = apply_windows_core_update(core_zip, install)
    assert applied_manifest["version"] == "0.3.7"
    assert applied_manifest["min_runtime_abi"] == 2

    upgraded_hub = install / "project" / "hub"
    assert '0.3.7' in (upgraded_hub / "__init__.py").read_text(encoding="utf-8")
    assert not (upgraded_hub / "stale_old_module.py").exists()
    assert not (upgraded_hub / "__pycache__").exists()
    assert not (install / "project" / ".hub.old.99999").exists()
    assert not (install / "project" / ".core-update-staging-99999").exists()
    assert (install / "README.md").is_file()
    for mod in expected_new_modules:
        assert (install / "project" / mod).is_file(), f"Missing upgraded module {mod}"

    # Runtime, rootfs, SDK, and user output preserved untouched
    assert (install / "project" / "wsl-rootfs.tar").read_bytes() == b"BIG-ROOTFS"
    assert (install / "project" / "ps5-kit-v1.tar.zst").read_bytes() == b"BIG-SDK"
    assert (install / "runtime" / "pythonw.exe").read_bytes() == b"PYEXE"
    assert (install / "out" / "save.txt").read_text(encoding="utf-8") == "keep-me"
