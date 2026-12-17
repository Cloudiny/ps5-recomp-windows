# ps5-recomp-windows — Tests for hub/mods.py (conditional mods, safety validation, GameBanana v11).
# SPDX-License-Identifier: GPL-3.0-or-later
"""TDD test suite for conditional RomFS mod management and GameBanana v11 stdlib client."""

from __future__ import annotations

import io
import json
import stat
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hub.catalog import PortEntry, load_catalog  # noqa: E402
from hub.mods import (  # noqa: E402
    GameBananaMod,
    StagedMod,
    _extract_7z_safely,
    _validate_7z_slt_listing,
    download_and_stage_mod,
    download_gamebanana_mod,
    fetch_mod_detail,
    fetch_mods_page,
    list_staged_mods,
    port_supports_mods,
    resolve_gamebanana_game_id,
    search_gamebanana_mods,
    stage_local_mod,
    validate_mod_tree,
)


def _isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))


def test_port_supports_mods_across_all_catalog_entries_and_overrides() -> None:
    entries, is_live = load_catalog(prefer_live=False)
    assert is_live is False
    by_id = {e.id: e for e in entries}
    assert set(by_id) >= {"xc3n2", "fefw", "bayo2", "bayo3", "eow", "hwai", "orbitals", "dkb", "totk"}

    assert port_supports_mods(by_id["totk"]) is True
    assert port_supports_mods(by_id["bayo2"]) is True
    assert port_supports_mods(by_id["bayo3"]) is True
    for non_mod in ("xc3n2", "fefw", "eow", "hwai", "orbitals", "dkb"):
        assert port_supports_mods(by_id[non_mod]) is False

    # Override priority: port_config overrides PortEntry
    assert port_supports_mods(by_id["fefw"], {"supports_mods": True}) is True
    assert port_supports_mods(by_id["totk"], {"supports_mods": False}) is False
    assert port_supports_mods(by_id["fefw"], {"gamebanana_game_id": 12345}) is True

    # GameBanana IDs
    assert resolve_gamebanana_game_id(by_id["bayo2"]) == 6745
    assert resolve_gamebanana_game_id(by_id["bayo3"]) == 17404
    assert resolve_gamebanana_game_id(by_id["totk"]) == 7617
    assert resolve_gamebanana_game_id(by_id["fefw"]) == 0
    assert resolve_gamebanana_game_id(by_id["fefw"], {"gamebanana_game_id": 999}) == 999


def test_stage_local_mod_folder_and_zip_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolated_env(tmp_path, monkeypatch)

    # 1. Valid RomFS folder
    mod_dir = tmp_path / "CleanHudMod"
    (mod_dir / "romfs" / "UI").mkdir(parents=True)
    (mod_dir / "romfs" / "UI" / "hud.bfarc").write_bytes(b"ROMFS_DATA")

    staged_dir = stage_local_mod(mod_dir, "totk")
    assert isinstance(staged_dir, StagedMod)
    assert staged_dir.name == "CleanHudMod"
    assert staged_dir.file_count == 1
    assert (staged_dir.path / "romfs" / "UI" / "hud.bfarc").read_bytes() == b"ROMFS_DATA"

    # 2. Valid RomFS .zip
    mod_zip = tmp_path / "HighResTextures.zip"
    with zipfile.ZipFile(mod_zip, "w") as zf:
        zf.writestr("romfs/Pack/tex.pack", b"TEX_BYTES")
    staged_zip = stage_local_mod(mod_zip, "totk")
    assert staged_zip.name == "HighResTextures"
    assert (staged_zip.path / "romfs" / "Pack" / "tex.pack").read_bytes() == b"TEX_BYTES"

    listed = list_staged_mods("totk")
    assert {m.name for m in listed} == {"CleanHudMod", "HighResTextures"}


@pytest.mark.parametrize(
    "bad_member,attr",
    [
        ("../escape.txt", 0),
        ("/etc/passwd", 0),
        ("C:\\evil.txt", 0),
        ("romfs/sym", (stat.S_IFLNK | 0o777) << 16),
    ],
)
def test_stage_local_mod_rejects_zip_slip_and_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_member: str, attr: int
) -> None:
    _isolated_env(tmp_path, monkeypatch)
    bad_zip = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zi = zipfile.ZipInfo(bad_member)
        if attr:
            zi.external_attr = attr
        zf.writestr(zi, b"evil")

    with pytest.raises(ValueError):
        stage_local_mod(bad_zip, "totk")


@pytest.mark.parametrize(
    "bad_rel",
    [
        "exefs/main",
        "exefs/main.npdm",
        "subsdk0",
        "patch.pchtxt",
        "code.ips",
        "atmosphere/contents/0100F2C0115B6000/exefs/subsdk1",
        "dxgi.dll",
        "ReShade.ini",
        "plugin.nro",
        "overlay.nso",
        "helper.exe",
    ],
)
def test_stage_local_mod_rejects_exefs_nro_and_reshade_payloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_rel: str
) -> None:
    _isolated_env(tmp_path, monkeypatch)

    # Folder rejection
    mod_dir = tmp_path / "BadMod"
    target = mod_dir / bad_rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"incompatible")
    with pytest.raises(ValueError, match="RomFS"):
        validate_mod_tree(mod_dir)

    # ZIP rejection before extraction
    bad_zip = tmp_path / "bad_payload.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr(bad_rel, b"incompatible")
    with pytest.raises(ValueError, match="RomFS"):
        stage_local_mod(bad_zip, "totk")


def test_gamebanana_v11_client_with_local_http_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolated_env(tmp_path, monkeypatch)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("romfs/System/test.byml", b"BYML")
    mod_zip_bytes = buf.getvalue()

    server_port_holder: dict[str, int] = {}

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            port = server_port_holder["port"]
            if self.path.startswith("/Game/7617/Subfeed"):
                payload = {
                    "_aMetadata": {"_nRecordCount": 1, "_nPerpage": 15},
                    "_aRecords": [
                        {
                            "_idRow": 500123,
                            "_sName": "PS5 DualSense Icons",
                            "_sProfileUrl": f"http://127.0.0.1:{port}/mods/500123",
                            "_aSubmitter": {"_sName": "CloudinyModder"},
                            "_aRootCategory": {"_sName": "UI"},
                            "_nDownloadCount": 4200,
                            "_nLikeCount": 310,
                            "_sText": "Clean PlayStation prompts",
                        }
                    ],
                }
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if self.path.startswith("/Mod/500123/ProfilePage"):
                payload = {
                    "_idRow": 500123,
                    "_sName": "PS5 DualSense Icons",
                    "_aSubmitter": {"_sName": "CloudinyModder"},
                    "_sText": "Clean PlayStation prompts for TOTK",
                    "_aFiles": [
                        {
                            "_idRow": 9001,
                            "_sFile": "ps5_dualsense_icons.zip",
                            "_nFilesize": len(mod_zip_bytes),
                            "_sDownloadUrl": f"http://127.0.0.1:{port}/dl/9001.zip",
                        }
                    ],
                }
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if self.path == "/dl/9001.zip":
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(len(mod_zip_bytes)))
                self.end_headers()
                self.wfile.write(mod_zip_bytes)
                return

            self.send_response(404)
            self.end_headers()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server_port_holder["port"] = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        api_base = f"http://127.0.0.1:{httpd.server_address[1]}"
        mods, total = search_gamebanana_mods(7617, page=1, search="DualSense", api_base=api_base)
        assert total == 1
        assert len(mods) == 1
        assert isinstance(mods[0], GameBananaMod)
        assert mods[0].mod_id == 500123
        assert mods[0].name == "PS5 DualSense Icons"

        # Alias fetch_mods_page works identically
        mods2, total2 = fetch_mods_page(7617, page=1, search="DualSense", api_base=api_base)
        assert mods2 == mods and total2 == total

        detail = fetch_mod_detail(500123, api_base=api_base)
        assert len(detail.files) == 1
        assert detail.files[0]["_sDownloadUrl"].endswith("/dl/9001.zip")

        staged = download_gamebanana_mod("totk", detail, api_base=api_base)
        assert isinstance(staged, StagedMod)
        assert (staged.path / "romfs" / "System" / "test.byml").read_bytes() == b"BYML"

        # Alias download_and_stage_mod works identically
        staged2 = download_and_stage_mod("totk", detail, api_base=api_base)
        assert staged2.path == staged.path

        # Strict http/https scheme validation
        bad_mod = GameBananaMod(
            mod_id=1,
            name="BadUrl",
            files=[{"_sFile": "evil.zip", "_sDownloadUrl": "file:///etc/passwd"}],
        )
        with pytest.raises(ValueError, match="http"):
            download_gamebanana_mod("totk", bad_mod)
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.parametrize(
    "slt_block,err_match",
    [
        (
            "Path = ../evil.txt\nSize = 4\nAttributes = A\nMode = -rw-r--r--\n",
            "traversal",
        ),
        (
            "Path = /etc/passwd\nSize = 4\nAttributes = A\nMode = -rw-r--r--\n",
            "Absolute",
        ),
        (
            "Path = romfs/sym\nSize = 10\nAttributes = A\nMode = lrwxrwxrwx\n",
            "Symlink",
        ),
        (
            "Path = romfs/reparse\nSize = 10\nAttributes = L\nMode = -rw-r--r--\n",
            "Symlink",
        ),
        (
            "Path = romfs/reparse2\nSize = 10\nAttributes = Reparse\nMode = -rw-r--r--\n",
            "Symlink",
        ),
        (
            "Path = exefs/main\nSize = 100\nAttributes = A\nMode = -rw-r--r--\n",
            "RomFS",
        ),
        (
            "Path = ReShade.ini\nSize = 100\nAttributes = A\nMode = -rw-r--r--\n",
            "RomFS",
        ),
        (
            "Path = dxgi.dll\nSize = 100\nAttributes = A\nMode = -rw-r--r--\n",
            "RomFS",
        ),
    ],
)
def test_validate_7z_slt_listing_rejects_traversal_symlinks_and_forbidden(
    slt_block: str, err_match: str
) -> None:
    listing = (
        "7-Zip [64] 16.02\n\n"
        "Listing archive: mod.7z\n\n"
        "--\n"
        "Path = mod.7z\n"
        "Type = 7z\n\n"
        "----------\n"
        + slt_block
    )
    with pytest.raises(ValueError, match=err_match):
        _validate_7z_slt_listing(listing, "mod.7z")


def test_clean_html_categories_and_romfs_compatibility_filter() -> None:
    from hub.mods import (
        GB_CATEGORIES,
        GameBananaMod,
        clean_html_text,
        is_ps5_romfs_compatible,
        match_mod_category,
    )

    assert clean_html_text("<p>Hello<br/>World</p><ul><li>Item 1</li></ul>&amp;") == "Hello\nWorld\n• Item 1\n&"
    assert [k for k, _ in GB_CATEGORIES] == ["all", "gameplay", "skins", "ui", "audio", "other"]

    armor = GameBananaMod(mod_id=1, name="Ronza's Armor", category="Playable Characters", likes=7)
    ui_mod = GameBananaMod(mod_id=2, name="Steam Controller Icons", category="UI", likes=3)
    audio_mod = GameBananaMod(mod_id=3, name="Audio Remaster", category="Sounds", likes=4)
    gameplay_mod = GameBananaMod(mod_id=4, name="Challenge Mode", category="Gameplay", likes=186)
    other_mod = GameBananaMod(mod_id=5, name="Misc Tweaks", category="Misc", likes=2)
    reshade_mod = GameBananaMod(mod_id=6, name="Ultra ReShade Preset", category="ReShade", likes=10)
    exefs_mod = GameBananaMod(mod_id=7, name="TOTK Optimizer 60fps", category="Gameplay", likes=99)

    assert match_mod_category(armor, "skins") is True
    assert match_mod_category(ui_mod, "ui") is True
    assert match_mod_category(audio_mod, "audio") is True
    assert match_mod_category(gameplay_mod, "gameplay") is True
    assert match_mod_category(other_mod, "other") is True

    assert is_ps5_romfs_compatible(armor)[0] is True
    assert is_ps5_romfs_compatible(reshade_mod)[0] is False
    assert is_ps5_romfs_compatible(exefs_mod)[0] is False


def test_extract_7z_safely_runs_slt_precheck_before_extract_on_linux_and_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hub.mods as mods_mod

    arc = tmp_path / "good.7z"
    arc.write_bytes(b"7z-fake")
    stage = tmp_path / "stage"
    stage.mkdir()

    # 1. Linux: rejected 7z l -slt NEVER calls 7z x
    calls: list[list[str]] = []

    def fake_run_bad(cmd: list[str], **_kwargs: Any) -> Any:
        calls.append(cmd)
        if "l" in cmd and "-slt" in cmd:
            class _Proc:
                returncode = 0
                stdout = (
                    b"----------\n"
                    b"Path = ../escape.txt\nSize = 5\nAttributes = A\nMode = -rw-r--r--\n"
                )
                stderr = b""
            return _Proc()
        raise AssertionError(f"7z x must not be called when -slt fails: {cmd}")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(mods_mod.shutil, "which", lambda name: "/usr/bin/7z" if name == "7z" else None)
    monkeypatch.setattr(mods_mod.subprocess, "run", fake_run_bad)

    with pytest.raises(ValueError, match="traversal"):
        _extract_7z_safely(arc, stage)
    assert len(calls) == 1 and "-slt" in calls[0]

    # 2. Windows: passes --cd /, decodes UTF-16LE/UTF-8 with decode_wsl, resolves 7za/7zz, validates then extracts
    win_calls: list[list[str]] = []

    def fake_run_win(cmd: list[str], **_kwargs: Any) -> Any:
        win_calls.append(cmd)
        class _Proc:
            returncode = 0
            stderr = b""
            stdout = b""
        p = _Proc()
        cmd_str = " ".join(cmd)
        if "command -v" in cmd_str:
            p.stdout = "/usr/bin/7za\n".encode("utf-16-le")
        elif "wslpath" in cmd_str:
            p.stdout = "/mnt/c/temp/item\n".encode("utf-8")
        elif "-slt" in cmd:
            p.stdout = (
                "----------\n"
                "Path = romfs/UI/hud.bfarc\nSize = 12\nAttributes = A\nMode = -rw-r--r--\n"
            ).encode("utf-8")
        elif "x" in cmd:
            (stage / "romfs" / "UI").mkdir(parents=True, exist_ok=True)
            (stage / "romfs" / "UI" / "hud.bfarc").write_bytes(b"OK")
        return p

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(mods_mod, "ensure_wsl_7zip", lambda: True)
    monkeypatch.setattr(mods_mod.subprocess, "run", fake_run_win)

    _extract_7z_safely(arc, stage)
    assert (stage / "romfs" / "UI" / "hud.bfarc").read_bytes() == b"OK"
    assert all("--cd" in c and "/" in c for c in win_calls)
    assert any("/usr/bin/7za" in c and "-slt" in c for c in win_calls)
    assert any("/usr/bin/7za" in c and "x" in c for c in win_calls)
