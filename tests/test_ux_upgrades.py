# ps5-recomp-windows — Unit tests for local UX upgrades (diagnostics, i18n, save backups, ETA, update badges).
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_bug_report_includes_sanitized_diagnostics_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    from hub.bug_report import create_bug_report_bundle
    from hub.catalog import PortEntry
    from hub.ps5_ftp import PS5ConnectionConfig

    port = PortEntry(
        id="hwai",
        title_id="PPSA99202",
        name="Hyrule Warriors",
        series="Zelda",
        repo="Cloudiny/hwai-ps5-recomp",
        status="playable",
        resolution="1080p",
        fps="60",
        accent="#38bdf8",
        accent2="#f5c542",
    )
    res = create_bug_report_bundle(
        port,
        PS5ConnectionConfig(host="", port=2121, storage_root="/data"),
        data_slug="hwai-ps5",
        port_version="v0.3.3",
        out_dir=tmp_path / "out",
    )
    assert "v0.3.3" in res.issue_body
    assert "CPU / RAM / Disk:" in res.issue_body
    with zipfile.ZipFile(res.zip_path, "r") as zf:
        assert "diagnostics.json" in zf.namelist()
        diag = json.loads(zf.read("diagnostics.json").decode("utf-8"))
        assert diag["port_engine_version"] == "v0.3.3"
        assert "hub_version" in diag
        assert "cpu_cores" in diag
        assert "ram" in diag
        assert "disk_free" in diag


def test_diagnostics_doctor_dump_and_eta(tmp_path: Path) -> None:
    from hub.diagnostics import (
        EtaTracker,
        format_eta,
        run_environment_doctor,
        suggest_build_workers,
        validate_dump_dir,
    )

    assert suggest_build_workers(2.0, 8) == 1
    assert suggest_build_workers(4.0, 8) == 4
    assert suggest_build_workers(16.0, 6) == 6
    assert suggest_build_workers(None, 4) == 2

    assert validate_dump_dir(None).status == "warn"
    assert validate_dump_dir(tmp_path / "missing").status == "fail"

    valid_dump = tmp_path / "dump"
    (valid_dump / "exefs").mkdir(parents=True)
    (valid_dump / "romfs").mkdir(parents=True)
    assert validate_dump_dir(valid_dump).status == "ok"

    nup_file = tmp_path / "game.nup"
    nup_file.write_bytes(b"NUP")
    assert validate_dump_dir(nup_file).status == "ok"

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    assert validate_dump_dir(empty_dir).status == "warn"

    report = run_environment_doctor(dump_dir=valid_dump, out_dir=tmp_path)
    assert report.suggested_workers >= 1
    md = report.to_markdown()
    assert "Environment Doctor" in md
    assert "Game Dump" in md

    assert format_eta(None) == "--"
    assert format_eta(45.2) == "45s"
    assert format_eta(192) == "3m 12s"
    assert format_eta(3900) == "1h 05m"

    tracker = EtaTracker(total=100.0)
    tracker._start = 10.0
    txt = tracker.format_progress(50.0, unit="MiB", now=20.0)
    assert "50.0/100.0 MiB (50%)" in txt
    assert "5.0 MiB/s" in txt
    assert "ETA 10s" in txt


def test_i18n_persistence_and_translation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("PS5_HUB_LANG", "en")

    from hub.i18n import get_language, set_language, t

    assert get_language() == "en"
    assert t("doctor_title") == "Environment Doctor"

    set_language("es")
    assert get_language() == "es"
    assert t("doctor_title") == "Doctor del Entorno"
    assert "v0.3.3" in t("badge_update_avail", tag="v0.3.3")

    with pytest.raises(ValueError):
        set_language("fr")


def test_classify_release_update_mode() -> None:
    from hub.updater import classify_release_update_mode

    assert classify_release_update_mode("> **Fast Update Only:** use Send eboot.bin") == "fast"
    assert classify_release_update_mode(
        "- Existing loose installs: Fast Update Only (Send `eboot.bin`)\n"
        "- New installs or .ffpkg: Full Rebuild Required"
    ) == "fast"
    assert classify_release_update_mode("This release requires Full Rebuild Required for shaders.") == "full"
    assert classify_release_update_mode("General notes without marker.") == "unknown"


def test_save_backups_roundtrip_and_zip_slip_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    from hub.save_backups import create_save_backup, list_save_backups, restore_save_backup

    src = tmp_path / "saves_src"
    (src / "slot1").mkdir(parents=True)
    (src / "slot1" / "progress.dat").write_bytes(b"SAVE123")

    entry = create_save_backup("eow", src, reason="auto-pre-update")
    assert entry.zip_path.is_file()
    assert entry.file_count == 1
    assert entry.reason == "auto-pre-update"

    listed = list_save_backups("eow")
    assert len(listed) == 1
    assert listed[0].zip_path == entry.zip_path

    dst = tmp_path / "saves_restore"
    restored = restore_save_backup(entry.zip_path, dst)
    assert restored == 1
    assert (dst / "slot1" / "progress.dat").read_bytes() == b"SAVE123"

    # Zip-slip guard test
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr("../escape.txt", b"nope")
    with pytest.raises(ValueError):
        restore_save_backup(evil, tmp_path / "safe_dst")


def test_hub_footer_doctor_and_lang_toggle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("PS5_HUB_LANG", "en")

    from PyQt6.QtWidgets import QApplication
    from hub.gui import PS5RecompHubWindow

    _app = QApplication.instance() or QApplication([])
    win = PS5RecompHubWindow(offline_preview=True)
    assert hasattr(win, "_doctor_btn")
    assert hasattr(win, "_lang_btn")
    assert win._lang_btn.text() == "EN"
    win._toggle_language()
    assert win._lang_btn.text() == "ES"
    win._toggle_language()
    assert win._lang_btn.text() == "EN"
    win.close()


def test_strip_support_from_notes_and_extract_tag() -> None:
    from hub.updater import extract_tag_from_appimage_name, strip_support_from_notes

    raw = (
        "## Changes\n"
        "- Fixed Vulkan 1.3.275 build\n"
        "- Added Fast Update\n\n"
        "### Buy Me a Coffee\n"
        "[![Buy Me a Coffee](https://img.shields.io/badge/bmc)](https://buymeacoffee.com/Cloudiny)\n"
        "Optional support line.\n\n"
        "## Checksums\n"
        "- abc123\n"
    )
    cleaned = strip_support_from_notes(raw)
    assert "Fixed Vulkan 1.3.275 build" in cleaned
    assert "Checksums" in cleaned
    assert "buymeacoffee" not in cleaned.lower()
    assert "Optional support line" not in cleaned

    assert extract_tag_from_appimage_name("PS5HwaiBuilder-v0.3.3-linux-x64.AppImage") == "v0.3.3"
    assert extract_tag_from_appimage_name("no-version.AppImage") is None


def test_build_log_history_and_estimate(tmp_path: Path) -> None:
    from hub.diagnostics import estimate_build_minutes, list_build_log_history, save_build_log_history

    lo, hi = estimate_build_minutes(16.0, 4)
    lo_f, hi_f = estimate_build_minutes(16.0, 4, pack_ffpkg=True)
    assert 3 <= lo < hi
    assert lo_f > lo and hi_f > hi

    assert save_build_log_history("eow", "   ", out_dir=tmp_path) is None
    saved = save_build_log_history("eow", "[1/7] building...\n[OK] done", out_dir=tmp_path)
    assert saved is not None and saved.is_file()
    assert saved.name.startswith("eow_") and saved.suffix == ".txt"
    hist = list_build_log_history("eow", out_dir=tmp_path)
    assert len(hist) == 1 and hist[0] == saved


def test_ps5_storage_bar_color_and_ftp_space_parser() -> None:
    from hub.ps5_ftp import _parse_ftp_space_reply, storage_bar_color

    assert storage_bar_color(55.0) == "#38bdf8"  # blue (>30%)
    assert storage_bar_color(30.0) == "#fb923c"  # orange (10-30%)
    assert storage_bar_color(10.1) == "#fb923c"  # orange (10-30%)
    assert storage_bar_color(10.0) == "#ef4444"  # red (<=10%)
    assert storage_bar_color(9.9) == "#ef4444"   # red (<=10%)

    assert _parse_ftp_space_reply("213 500000000") == (500000000, None)
    assert _parse_ftp_space_reply("200 free=100 total=400") == (100, 400)
    assert _parse_ftp_space_reply("502 Not implemented") == (None, None)


def test_ps5_installed_version_write_and_probe_roundtrip() -> None:
    from hub.ps5_ftp import PS5ConnectionConfig, probe_ps5_installed_versions, write_ps5_installed_version

    files: dict[str, bytes] = {}
    dirs: set[str] = {"/mnt/ext1", "/mnt/ext1/homebrew"}

    class _FakeFTP:
        def connect(self, host, port, timeout=None): pass
        def login(self): pass
        def set_pasv(self, val): pass
        def cwd(self, path):
            if path not in dirs:
                import ftplib
                raise ftplib.error_perm("550 not found")
        def mkd(self, path):
            dirs.add(path)
        def storbinary(self, cmd, fp):
            path = cmd.split(" ", 1)[1]
            files[path] = fp.read()
        def retrbinary(self, cmd, cb):
            path = cmd.split(" ", 1)[1]
            if path not in files:
                import ftplib
                raise ftplib.error_perm("550 not found")
            cb(files[path])
        def size(self, path):
            return len(files[path]) if path in files else None
        def nlst(self, path=""):
            return []
        def quit(self): pass
        def close(self): pass

    cfg = PS5ConnectionConfig(host="192.0.2.10", port=2121, storage_root="/mnt/ext1")
    ok = write_ps5_installed_version(cfg, "PPSA99200", "v0.5.2", ftp_factory=_FakeFTP)
    assert ok is True
    assert "/mnt/ext1/homebrew/PPSA99200/hub_version.json" in files
    probed = probe_ps5_installed_versions(cfg, ["PPSA99200", "PPSA99999"], ftp_factory=_FakeFTP)
    assert probed == {"PPSA99200": "v0.5.2"}

    # Verify live Home card + Workspace top banner clear immediately on _on_ps5_version_deployed
    from PyQt6.QtWidgets import QApplication
    from hub.gui import PS5RecompHubWindow

    _app = QApplication.instance() or QApplication([])
    win = PS5RecompHubWindow(offline_preview=True)
    dkb = next(p for p in win._all_ports if p.title_id == "PPSA99200")
    win._port_updates[dkb.id] = {"tag": "v0.5.2", "mode": "fast", "notes": "- fix", "is_newer": "1"}
    win._ps5_installed_versions[dkb.title_id] = "installed"
    win.open_port_workspace(dkb)
    assert win._workspace._update_banner.isHidden() is False
    win._on_ps5_version_deployed(dkb.title_id, "v0.5.2")
    assert win._workspace._update_banner.isHidden() is True
    card = win._carousel.card_for_port(dkb.id)
    assert card is not None and card._ps5_version == "v0.5.2"
    win.close()


def test_workspace_update_banner_visibility(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    from PyQt6.QtWidgets import QApplication
    from hub.game_workspace import GameWorkspaceWidget

    _app = QApplication.instance() or QApplication([])
    ws = GameWorkspaceWidget()
    assert ws._update_banner.isHidden() is True
    ws.set_port_update_info({"tag": "v0.3.3", "mode": "fast", "notes": "- Fix", "is_newer": "1"})
    assert ws._update_banner.isHidden() is False
    assert "v0.3.3" in ws._update_banner_lbl.text()
    assert "Fast Update" in ws._update_banner_lbl.text()
    ws.set_port_update_info({"tag": "v0.3.3", "mode": "full", "notes": "- Full", "is_newer": "1"})
    assert "Full Rebuild" in ws._update_banner_lbl.text()
    ws.set_port_update_info(None)
    assert ws._update_banner.isHidden() is True
    ws.close()


def test_ps5_usernames_and_smart_emulator_save_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify PS5 username.dat resolution, per-port emulator save routing, wrapper stripping, and overwrite detection."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    import ftplib
    import posixpath
    from hub.ps5_ftp import (
        PS5ConnectionConfig,
        import_emulator_saves,
        inspect_emulator_save_target,
        list_save_profiles,
        normalize_emulator_save_payloads,
        probe_ps5_usernames,
    )

    # 1) Wrapper normalization keeps real game slots intact while stripping emulator prefixes
    norm = normalize_emulator_save_payloads(
        [
            ("nand/user/save/0000000000000000/0100F2C0115B6000/slot_00/progress.sav", b"A"),
            ("nand/user/save/0000000000000000/0100F2C0115B6000/slot_01/progress.sav", b"B"),
        ],
        "a64_uid_hex",
    )
    assert [rel for rel, _ in norm] == ["slot_00/progress.sav", "slot_01/progress.sav"]

    eow_norm = normalize_emulator_save_payloads(
        [("save_0/save.meta", b"M"), ("save_0/slot00/file01/game.sav", b"G")],
        "eow_save0",
    )
    assert [rel for rel, _ in eow_norm] == ["save.meta", "slot00/file01/game.sav"]

    # 2) Fake PS5 FTP filesystem with /user/home/<uid>/username.dat + TOTK account.uid + Bayo3 user/save
    uid_raw = bytes.fromhex("162c9b3041105f730839ed7f999cc649")  # reversed -> 49c69c997fed3908735f1041309b2c16
    expected_hex = "49c69c997fed3908735f1041309b2c16"
    files: dict[str, bytes] = {
        "/user/home/11223344/username.dat": b"PlayerOne\x00\x00\x00",
        "/user/home/11223345/username.dat": b"PlayerTwo\x00\x00",
        "/mnt/ext1/totk-ps5/saves/user_11223344/account.uid": uid_raw,
        f"/mnt/ext1/totk-ps5/saves/user_11223344/save/{expected_hex}/slot_00/progress.sav": b"OLD_SAVE",
        "/mnt/ext1/bayo3-ps5/user/save/GameData.dat": b"OLD_B3",
    }
    dirs: set[str] = {
        "/",
        "/user",
        "/user/home",
        "/user/home/11223344",
        "/user/home/11223345",
        "/mnt/ext1",
        "/mnt/ext1/totk-ps5",
        "/mnt/ext1/totk-ps5/saves",
        "/mnt/ext1/totk-ps5/saves/user_11223344",
        "/mnt/ext1/totk-ps5/saves/user_11223344/save",
        f"/mnt/ext1/totk-ps5/saves/user_11223344/save/{expected_hex}",
        f"/mnt/ext1/totk-ps5/saves/user_11223344/save/{expected_hex}/slot_00",
        "/mnt/ext1/bayo3-ps5",
        "/mnt/ext1/bayo3-ps5/user",
        "/mnt/ext1/bayo3-ps5/user/save",
    }

    class _MemFTP:
        def __init__(self):
            self._cwd = "/"
        def connect(self, host, port, timeout=None): pass
        def login(self, *a): pass
        def set_pasv(self, val): pass
        def cwd(self, path):
            norm_p = posixpath.normpath(path)
            if norm_p not in dirs:
                raise ftplib.error_perm(f"550 {norm_p}")
            self._cwd = norm_p
        def mkd(self, path):
            dirs.add(posixpath.normpath(path))
        def mlsd(self, path=""):
            base = posixpath.normpath(path or self._cwd)
            if base not in dirs:
                raise ftplib.error_perm(f"550 {base}")
            out = []
            seen = set()
            prefix = "/" if base == "/" else base + "/"
            for d in sorted(dirs):
                if d.startswith(prefix):
                    rest = d[len(prefix):]
                    if rest and "/" not in rest and rest not in seen:
                        seen.add(rest)
                        out.append((rest, {"type": "dir"}))
            for f, payload in sorted(files.items()):
                if f.startswith(prefix):
                    rest = f[len(prefix):]
                    if rest and "/" not in rest and rest not in seen:
                        seen.add(rest)
                        out.append((rest, {"type": "file", "size": str(len(payload))}))
            return iter(out)
        def retrbinary(self, cmd, cb):
            path = posixpath.normpath(cmd.split(" ", 1)[1])
            if path not in files:
                raise ftplib.error_perm(f"550 {path}")
            cb(files[path])
        def storbinary(self, cmd, fp):
            path = posixpath.normpath(cmd.split(" ", 1)[1])
            files[path] = fp.read()
            cur = posixpath.dirname(path)
            while cur and cur not in dirs:
                dirs.add(cur)
                cur = posixpath.dirname(cur)
        def size(self, path):
            p = posixpath.normpath(path)
            return len(files[p]) if p in files else None
        def quit(self): pass
        def close(self): pass

    cfg = PS5ConnectionConfig(host="192.0.2.10", port=2121, storage_root="/mnt/ext1")
    users = probe_ps5_usernames(cfg, ftp_factory=_MemFTP)
    assert users == {"user_11223344": "PlayerOne", "user_11223345": "PlayerTwo"}

    # TOTK profiles resolve real PS5 display name
    totk_profs = list_save_profiles(cfg, "totk-ps5", ftp_factory=_MemFTP)
    assert any(p.name == "user_11223344" and p.display_name == "PlayerOne" for p in totk_profs)

    # Inspect TOTK target resolves exact reversed account.uid folder + existing file count
    info = inspect_emulator_save_target(
        cfg, "totk-ps5", port_id="totk", profile="user_11223344", ftp_factory=_MemFTP
    )
    assert info["display_name"] == "PlayerOne"
    assert info["target_dir"] == f"/mnt/ext1/totk-ps5/saves/user_11223344/save/{expected_hex}"
    assert info["existing_files"] == 1
    assert info["needs_first_launch"] is False

    # Inspect TOTK on a profile that has never launched the game flags needs_first_launch=True
    info_new = inspect_emulator_save_target(
        cfg, "totk-ps5", port_id="totk", profile="user_11223345", ftp_factory=_MemFTP
    )
    assert info_new["display_name"] == "PlayerTwo"
    assert info_new["needs_first_launch"] is True

    # Import an Eden/Ryujinx folder into TOTK -> lands directly inside save/<expected_hex>/ with backup!
    emu_dir = tmp_path / "eden_totk" / "0100F2C0115B6000" / "slot_00"
    emu_dir.mkdir(parents=True)
    (emu_dir / "progress.sav").write_bytes(b"NEW_EDEN_SAVE")
    res = import_emulator_saves(
        cfg,
        "totk-ps5",
        tmp_path / "eden_totk",
        port_id="totk",
        profile="user_11223344",
        backup_dir=tmp_path / "backups",
        ftp_factory=_MemFTP,
    )
    assert res["overwritten_existing"] is True
    assert res["backup_path"] is not None and Path(res["backup_path"]).is_file()
    assert files[f"/mnt/ext1/totk-ps5/saves/user_11223344/save/{expected_hex}/slot_00/progress.sav"] == b"NEW_EDEN_SAVE"

    # Bayo 3 saves under /mnt/ext1/bayo3-ps5/user/save/ are discovered AND importable cleanly
    b3_profs = list_save_profiles(cfg, "bayo3-ps5", ftp_factory=_MemFTP)
    assert any(p.name == "user/save" and p.file_count == 1 for p in b3_profs)
    b3_src = tmp_path / "ryujinx_b3"
    b3_src.mkdir()
    (b3_src / "GameData.dat").write_bytes(b"NEW_B3_SAVE")
    b3_res = import_emulator_saves(
        cfg,
        "bayo3-ps5",
        b3_src,
        port_id="bayo3",
        profile="user/save",
        backup_dir=tmp_path / "backups_b3",
        ftp_factory=_MemFTP,
    )
    assert b3_res["target_dir"] == "/mnt/ext1/bayo3-ps5/user/save"
    assert b3_res["overwritten_existing"] is True
    assert files["/mnt/ext1/bayo3-ps5/user/save/GameData.dat"] == b"NEW_B3_SAVE"


def test_detect_local_emulator_saves_eden_and_ryujinx(tmp_path: Path) -> None:
    """Verify automatic read-only detection of Eden/Yuzu-family and Ryujinx ExtraData0 save folders."""
    from hub.save_backups import detect_local_emulator_saves

    # Eden (Yuzu-family): <base>/nand/user/save/0000000000000000/<uid>/<TITLE_ID>/
    eden_root = tmp_path / "eden"
    eden_totk = eden_root / "nand" / "user" / "save" / "0000000000000000" / "ABCDEF0123456789ABCDEF0123456789" / "0100F2C0115B6000" / "slot_00"
    eden_totk.mkdir(parents=True)
    (eden_totk / "progress.sav").write_bytes(b"EDEN_TOTK_DATA")

    # Ryujinx-family: <base>/bis/user/save/<slot>/ExtraData0 (little-endian 8-byte Title ID) + <slot>/0/
    ryu_root = tmp_path / "Ryujinx"
    ryu_slot = ryu_root / "bis" / "user" / "save" / "0000000000000001"
    (ryu_slot / "0").mkdir(parents=True)
    (ryu_slot / "ExtraData0").write_bytes(int("0100F2C0115B6000", 16).to_bytes(8, "little") + b"\x00" * 24)
    (ryu_slot / "0" / "progress.sav").write_bytes(b"RYU_TOTK_DATA")

    # Unrelated Bayo 3 slot in Ryujinx (must NOT match TOTK, MUST match bayo3)
    ryu_b3 = ryu_root / "bis" / "user" / "save" / "0000000000000002"
    (ryu_b3 / "0").mkdir(parents=True)
    (ryu_b3 / "ExtraData0").write_bytes(int("01004A4010FEA000", 16).to_bytes(8, "little") + b"\x00" * 24)
    (ryu_b3 / "0" / "GameData.dat").write_bytes(b"RYU_B3_DATA")

    roots = [("Eden", "yuzu", eden_root), ("Ryujinx", "ryujinx", ryu_root)]
    totk_found = detect_local_emulator_saves("totk", extra_roots=roots)
    assert {item.emulator for item in totk_found} == {"Eden", "Ryujinx"}
    assert all(item.title_id == "0100F2C0115B6000" and item.file_count == 1 for item in totk_found)

    b3_found = detect_local_emulator_saves("bayo3", extra_roots=roots)
    assert len(b3_found) == 1
    assert b3_found[0].emulator == "Ryujinx"
    assert b3_found[0].title_id == "01004A4010FEA000"
    assert b3_found[0].path.name == "0"


def test_fast_update_pulsing_cta_conditions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fast Update button pulses only when installed on PS5 (loose), mode=fast, and eboot or dump is available."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    from PyQt6.QtWidgets import QApplication
    from hub.catalog import load_catalog
    from hub.game_workspace import GameWorkspaceWidget

    _app = QApplication.instance() or QApplication([])
    dkb = next(p for p in load_catalog(prefer_live=False)[0] if p.id == "dkb")
    ws = GameWorkspaceWidget(offline_preview=True)
    ws.set_port(dkb)
    ws.show()
    try:
        # 1) Fast update available, NOT installed on PS5 -> Build PS5 should be recommended
        ws.set_ps5_installed_version(None)
        ws.set_port_update_info({"tag": "v0.5.3", "mode": "fast", "is_newer": "1", "notes": "- fix"})
        assert ws._recommended_cta_target() == "build"

        # 2) Installed on PS5, mode=fast, NO dump & NO local eboot -> waits until user selects dump
        ws.set_ps5_installed_version("v0.5.2")
        assert ws._recommended_cta_target() is None

        # 3) Dump selected -> Fast Update pulses immediately!
        dump_dir = tmp_path / "dump"
        dump_dir.mkdir()
        ws._dump_edit.setText(str(dump_dir))
        assert ws._recommended_cta_target() == "fast_update"
        assert "⚡" in ws._fast_update_btn.text()
        assert ws._cta_pulse_timer.isActive() is True

        # 4) Existing PS5 .ffpkg install switches recommendation to Build PS5 (ffpkg can't fast-update loose eboot)
        ws.set_ps5_installed_version("v0.5.2", install_mode="ffpkg")
        assert ws._recommended_cta_target() == "build"
        ws.set_ps5_installed_version("v0.5.2", install_mode="loose")
        assert ws._recommended_cta_target() == "fast_update"

        # 5) Full rebuild required -> Build PS5 pulses
        ws.set_port_update_info({"tag": "v0.6.0", "mode": "full", "is_newer": "1", "notes": "- shaders"})
        assert ws._recommended_cta_target() == "build"

        # 6) Up to date -> timer stops and normal styles restore
        ws.set_port_update_info(None)
        assert ws._recommended_cta_target() is None
        assert ws._cta_pulse_timer.isActive() is False
        assert "⚡" not in ws._fast_update_btn.text()
    finally:
        ws.shutdown_workers()
        ws.close()


def test_main_missing_pyqt6_prints_distro_hints(monkeypatch, capsys) -> None:
    """Launching `python -m hub` without PyQt6 exits cleanly with distro install hints."""
    import builtins
    import sys

    import hub.__main__ as hub_main

    monkeypatch.delitem(sys.modules, "hub.gui", raising=False)
    real_import = builtins.__import__

    def _fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "hub.gui":
            raise ModuleNotFoundError("No module named 'PyQt6'", name="PyQt6")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _fake_import)
    rc = hub_main.main(["hub"])
    captured = capsys.readouterr()
    assert rc == 1
    assert "PyQt6" in captured.err
    assert "pacman -S --needed python python-pyqt6 python-pillow" in captured.err
    assert "apt install -y python3 python3-pyqt6 python3-pil" in captured.err
    assert "dnf install -y python3 python3-pyqt6 python3-pillow" in captured.err


def test_probe_ps5_installed_titles_detects_loose_ffpkg_and_both() -> None:
    """probe_ps5_installed_titles detects Loose Files, .ffpkg, and duplicate installations in one pass."""
    import ftplib

    from hub.ps5_ftp import PS5ConnectionConfig, probe_ps5_installed_titles, write_ps5_installed_version

    fs: dict[str, bytes] = {
        "/mnt/ext1/homebrew/PPSA89208/eboot.bin": b"ELF",
        "/mnt/ext1/homebrew/PPSA99205.ffpkg": b"UFS2",
        "/mnt/ext1/homebrew/PPSA99200/eboot.bin": b"ELF",
        "/mnt/ext1/homebrew/PPSA99200.ffpkg": b"UFS2",
    }

    dirs: set[str] = {"/mnt/ext1", "/mnt/ext1/homebrew", "/mnt/ext1/homebrew/PPSA89208"}

    class _FakeFTP:
        def connect(self, host, port, timeout=None) -> None:
            pass

        def login(self) -> None:
            pass

        def set_pasv(self, val) -> None:
            pass

        def cwd(self, path: str) -> str:
            if path in dirs:
                return "250 OK"
            raise ftplib.error_perm("550 Not found")

        def mkd(self, path: str) -> str:
            dirs.add(path)
            return "257 OK"

        def size(self, path: str) -> int:
            if path in fs:
                return len(fs[path])
            raise ftplib.error_perm("550 Not found")

        def storbinary(self, cmd: str, fp) -> str:
            fs[cmd.split(" ", 1)[1]] = fp.read()
            return "226 OK"

        def retrbinary(self, cmd: str, cb) -> str:
            path = cmd.split(" ", 1)[1]
            if path not in fs:
                raise ftplib.error_perm("550 Not found")
            cb(fs[path])
            return "226 OK"

        def nlst(self, _path: str = "") -> list[str]:
            return []

        def quit(self) -> None:
            pass

        def close(self) -> None:
            pass

    cfg = PS5ConnectionConfig(host="192.0.2.10", port=2121, storage_root="/mnt/ext1")
    assert write_ps5_installed_version(cfg, "PPSA89208", "v0.1.1", install_mode="loose", ftp_factory=_FakeFTP)
    probed = probe_ps5_installed_titles(cfg, ["PPSA89208", "PPSA99205", "PPSA99200", "PPSA99999"], ftp_factory=_FakeFTP)
    assert probed["PPSA89208"]["version"] == "v0.1.1"
    assert probed["PPSA89208"]["mode"] == "loose"
    assert probed["PPSA99205"]["version"] == "installed"
    assert probed["PPSA99205"]["mode"] == "ffpkg"
    assert probed["PPSA99200"]["mode"] == "both"
    assert "PPSA99999" not in probed


def test_release_soon_blocks_workspace_and_shows_wip_notice() -> None:
    """Opening a release_soon port stays on Home instead of opening GameWorkspaceWidget."""
    from PyQt6.QtWidgets import QApplication

    from hub.catalog import PortEntry
    from hub.gui import PS5RecompHubWindow

    _app = QApplication.instance() or QApplication([])
    win = PS5RecompHubWindow(offline_preview=True)
    try:
        wip_port = PortEntry(
            id="smpj",
            name="Super Mario Party Jamboree",
            title_id="PPSA89209",
            series="Mario Party",
            status="wip",
            resolution="1080p",
            fps="60 FPS (Target)",
            accent="#f97316",
            accent2="#facc15",
            repo="",
            release_soon=True,
        )
        win.open_port_workspace(wip_port)
        assert win._root_stack.currentIndex() == 0
        assert "Work in Progress" in win._status_label.text()
    finally:
        win.close()


def test_workspace_install_mode_chip_and_auto_deploy_uncheck_prompt(tmp_path: Path, monkeypatch) -> None:
    """Workspace shows Loose Files / .ffpkg, guards Fast Update on .ffpkg, and confirms Auto-Deploy disable."""
    from PyQt6.QtWidgets import QApplication

    from hub.catalog import load_catalog
    from hub.game_workspace import GameWorkspaceWidget

    _app = QApplication.instance() or QApplication([])
    xc3 = next(p for p in load_catalog(prefer_live=False)[0] if p.id == "xc3n2")
    ws = GameWorkspaceWidget(offline_preview=True)
    ws.set_port(xc3)
    ws.show()
    try:
        dump_dir = tmp_path / "dump"
        dump_dir.mkdir()
        ws._dump_edit.setText(str(dump_dir))

        # Loose Files installed with fast update -> shows Loose Files and recommends fast_update
        ws.set_ps5_installed_version("v0.1.1", install_mode="loose")
        ws.set_port_update_info({"tag": "v0.1.2", "mode": "fast", "is_newer": "1", "notes": "- perf"})
        assert "PS5: v0.1.1 (Loose Files)" in ws._version_chip_lbl.text()
        assert ws._recommended_cta_target() == "fast_update"

        # Installed as .ffpkg -> shows .ffpkg, disables Fast Update, explains Full Rebuild Required in banner
        ws.set_ps5_installed_version("v0.1.1", install_mode="ffpkg")
        assert "PS5: v0.1.1 (.ffpkg)" in ws._version_chip_lbl.text()
        assert ws._recommended_cta_target() == "build"
        assert ws._fast_update_btn.isEnabled() is False
        assert ".ffpkg" in ws._fast_update_btn.toolTip()
        assert "Fast Update does not apply" in ws._update_banner_lbl.text()
        assert "Full Rebuild Required" in ws._update_banner_lbl.text()

        # Up to date with Loose Files
        ws.set_ps5_installed_version("v0.1.2", install_mode="loose")
        ws.set_port_update_info({"tag": "v0.1.2", "mode": "fast", "is_newer": "0"})
        assert "✓ PS5 v0.1.2 · Up to date · Loose Files" in ws._version_chip_lbl.text()

        # Auto-Deploy uncheck confirmation: Keep re-checks, Disable leaves unchecked
        ws._auto_deploy_check.setChecked(True)
        monkeypatch.setattr(ws, "_confirm_disable_auto_deploy", lambda: False)
        ws._auto_deploy_check.setChecked(False)
        ws._on_auto_deploy_clicked(False)
        assert ws._auto_deploy_check.isChecked() is True

        monkeypatch.setattr(ws, "_confirm_disable_auto_deploy", lambda: True)
        ws._auto_deploy_check.setChecked(False)
        ws._on_auto_deploy_clicked(False)
        assert ws._auto_deploy_check.isChecked() is False
    finally:
        ws.shutdown_workers()
        ws.close()


def test_obsidian_cosmic_audio_assets_and_toggle(tmp_path: Path) -> None:
    """Obsidian Cosmic synth generates valid seamless stereo WAVs and Hub audio toggle persists cleanly."""
    import struct
    import wave

    from PyQt6.QtWidgets import QApplication

    from hub.ambient_audio import (
        find_custom_theme,
        synthesize_sfx_back,
        synthesize_sfx_complete,
        synthesize_sfx_open,
        synthesize_sfx_popup,
        synthesize_sfx_start,
        synthesize_sfx_step,
    )
    from hub.gui import PS5RecompHubWindow

    step_p = synthesize_sfx_step(tmp_path / "step.wav")
    open_p = synthesize_sfx_open(tmp_path / "open.wav")
    back_p = synthesize_sfx_back(tmp_path / "back.wav")
    popup_p = synthesize_sfx_popup(tmp_path / "popup.wav")
    start_p = synthesize_sfx_start(tmp_path / "start.wav")
    done_p = synthesize_sfx_complete(tmp_path / "done.wav")
    for p in (step_p, open_p, back_p, popup_p, start_p, done_p):
        with wave.open(str(p), "rb") as wf:
            assert wf.getnchannels() == 2
            assert wf.getsampwidth() == 2
            n = wf.getnframes()
            assert n > 100
            raw = wf.readframes(n)
            last = struct.unpack_from("<hh", raw, (n - 1) * 4)
            assert max(abs(last[0]), abs(last[1])) <= 32  # clean tail fade to silence

    # Custom user theme override detection
    assert find_custom_theme(tmp_path) is None
    custom = tmp_path / "custom_theme.ogg"
    custom.write_bytes(b"OggS" + b"\x00" * 2048)
    assert find_custom_theme(tmp_path) == custom

    # Semantic global button SFX classification
    from hub.ambient_audio import HubAudioController

    assert HubAudioController._classify_button_sfx("Close") == "back"
    assert HubAudioController._classify_button_sfx("Clear") == "back"
    assert HubAudioController._classify_button_sfx("Install to PS5") == "start"
    assert HubAudioController._classify_button_sfx("Extract Logs (.zip)") == "start"
    assert HubAudioController._classify_button_sfx("Extract Logs & Open GitHub Issue") == "start"
    assert HubAudioController._classify_button_sfx("Open page") == "open"
    assert HubAudioController._classify_button_sfx("Expand preview") == "open"
    assert HubAudioController._classify_button_sfx("◀") == "step"

    # UI toggle works cleanly in offscreen mode without crashing
    _app = QApplication.instance() or QApplication([])
    win = PS5RecompHubWindow(offline_preview=True)
    try:
        before = win._audio.enabled
        win._toggle_audio()
        assert win._audio.enabled is (not before)
        assert win._audio_btn.text() == ("🔊" if win._audio.enabled else "🔇")
        win._toggle_audio()
        assert win._audio.enabled is before
    finally:
        win.close()







