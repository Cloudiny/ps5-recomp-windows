# ps5-recomp-windows — Real passive FTP server tests for hub/ps5_ftp.py.
# SPDX-License-Identifier: GPL-3.0-or-later
"""TDD test suite for centralized save-safe PS5 FTP client using an in-process passive FTP server."""

from __future__ import annotations

import io
import os
import posixpath
import socket
import socketserver
import stat
import sys
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hub import catalog  # noqa: E402
from hub.catalog import PortEntry
from hub.ps5_ftp import (
    MAX_REMOTE_LOG_BYTES,
    SUPPORTED_STORAGE_ROOTS,
    DeploySummary,
    InstalledTitleStatus,
    ProtectedSavePathError,
    PS5ConnectionConfig,
    PS5ConnectionStatus,
    PS5LogFile,
    RemoteLogFile,
    SaveProfileInfo,
    _ftp_download_bytes,
    _validate_remote_path,
    delete_remote_mod,
    deploy_appmeta,
    deploy_ffpkg,
    deploy_title,
    detect_installed_title,
    export_saves,
    import_saves,
    list_remote_mods,
    list_save_profiles,
    load_ps5_config,
    probe_ps5_connection,
    pull_ps5_logs,
    resolve_data_slug,
    save_ps5_config,
    upload_mod_folder,
)


class _VirtualFS:
    """Thread-safe in-memory POSIX filesystem backing the local test FTP server."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.dirs: set[str] = {"/"}
        self.files: dict[str, bytes] = {}
        # Optional simulated file sizes for oversized tests without allocating huge buffers.
        self.virtual_sizes: dict[str, int] = {}

    def mkdir_p(self, path: str) -> None:
        norm = posixpath.normpath(path)
        if not norm.startswith("/"):
            raise ValueError(norm)
        with self.lock:
            cur = ""
            for seg in norm.strip("/").split("/"):
                if not seg:
                    continue
                cur = f"{cur}/{seg}"
                self.dirs.add(cur)

    def write_file(self, path: str, data: bytes, *, virtual_size: int | None = None) -> None:
        norm = posixpath.normpath(path)
        parent = posixpath.dirname(norm)
        self.mkdir_p(parent)
        with self.lock:
            self.files[norm] = data
            if virtual_size is not None:
                self.virtual_sizes[norm] = virtual_size
            else:
                self.virtual_sizes.pop(norm, None)

    def read_file(self, path: str) -> bytes | None:
        norm = posixpath.normpath(path)
        with self.lock:
            return self.files.get(norm)

    def file_size(self, path: str) -> int | None:
        norm = posixpath.normpath(path)
        with self.lock:
            if norm in self.virtual_sizes:
                return self.virtual_sizes[norm]
            data = self.files.get(norm)
            return len(data) if data is not None else None

    def is_dir(self, path: str) -> bool:
        norm = posixpath.normpath(path)
        with self.lock:
            return norm in self.dirs

    def exists(self, path: str) -> bool:
        norm = posixpath.normpath(path)
        with self.lock:
            return norm in self.dirs or norm in self.files

    def delete_file(self, path: str) -> bool:
        norm = posixpath.normpath(path)
        with self.lock:
            if norm in self.files:
                del self.files[norm]
                self.virtual_sizes.pop(norm, None)
                return True
            return False

    def remove_dir(self, path: str) -> bool:
        norm = posixpath.normpath(path)
        with self.lock:
            if norm not in self.dirs or norm == "/":
                return False
            prefix = norm + "/"
            if any(d.startswith(prefix) for d in self.dirs) or any(
                f.startswith(prefix) for f in self.files
            ):
                return False
            self.dirs.remove(norm)
            return True

    def rename(self, src: str, dst: str) -> bool:
        s = posixpath.normpath(src)
        d = posixpath.normpath(dst)
        with self.lock:
            if s in self.files:
                self.files[d] = self.files.pop(s)
                if s in self.virtual_sizes:
                    self.virtual_sizes[d] = self.virtual_sizes.pop(s)
                return True
            return False

    def list_dir(self, path: str) -> list[tuple[str, bool, int]] | None:
        norm = posixpath.normpath(path)
        with self.lock:
            if norm not in self.dirs:
                return None
            prefix = "/" if norm == "/" else norm + "/"
            seen: dict[str, tuple[bool, int]] = {}
            for d in self.dirs:
                if d == norm or not d.startswith(prefix):
                    continue
                rest = d[len(prefix) :]
                child = rest.split("/", 1)[0]
                if child:
                    seen.setdefault(child, (True, 0))
            for f, data in self.files.items():
                if not f.startswith(prefix):
                    continue
                rest = f[len(prefix) :]
                if "/" in rest:
                    child = rest.split("/", 1)[0]
                    seen.setdefault(child, (True, 0))
                else:
                    sz = self.virtual_sizes.get(f, len(data))
                    seen[rest] = (False, sz)
            return [(name, is_dir, sz) for name, (is_dir, sz) in sorted(seen.items())]


class _FTPRequestHandler(socketserver.StreamRequestHandler):
    """Minimal pure-stdlib RFC 959 passive FTP handler with PS5 quirk emulation."""

    def handle(self) -> None:
        srv: _LocalTestFTPServer = self.server  # type: ignore[assignment]
        cwd = "/"
        pasv_sock: socket.socket | None = None
        rename_from: str | None = None

        def send_line(msg: str) -> None:
            self.wfile.write((msg + "\r\n").encode("utf-8"))
            self.wfile.flush()

        def resolve(arg: str) -> str:
            raw = arg.strip()
            if not raw:
                return cwd
            if raw.startswith("/"):
                return posixpath.normpath(raw)
            return posixpath.normpath(posixpath.join(cwd, raw))

        def close_pasv() -> None:
            nonlocal pasv_sock
            if pasv_sock is not None:
                try:
                    pasv_sock.close()
                except OSError:
                    pass
                pasv_sock = None

        send_line("220 PS5TestFTP ready")
        try:
            while True:
                raw_line = self.rfile.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line:
                    continue
                parts = line.split(" ", 1)
                cmd = parts[0].upper()
                arg = parts[1] if len(parts) > 1 else ""
                srv.record_command(cmd, arg)

                if cmd == "USER":
                    send_line("331 User OK, need password")
                elif cmd == "PASS":
                    send_line("230 Login successful")
                elif cmd == "SYST":
                    send_line("215 UNIX Type: L8")
                elif cmd == "FEAT":
                    send_line("211-Features:")
                    send_line(" SIZE")
                    send_line(" PASV")
                    send_line("211 End")
                elif cmd == "OPTS":
                    send_line("200 OK")
                elif cmd == "TYPE":
                    send_line(f"200 Type set to {arg}")
                elif cmd == "NOOP":
                    send_line("200 NOOP ok")
                elif cmd == "PWD":
                    send_line(f'257 "{cwd}" is current directory')
                elif cmd == "CWD":
                    target = resolve(arg)
                    if srv.vfs.is_dir(target):
                        cwd = target
                        send_line(f'250 Directory changed to "{cwd}"')
                    else:
                        send_line("550 Directory not found")
                elif cmd == "MKD":
                    target = resolve(arg)
                    if srv.vfs.is_dir(target):
                        send_line("550 Directory already exists")
                    else:
                        parent = posixpath.dirname(target)
                        if not srv.vfs.is_dir(parent):
                            send_line("550 Parent directory missing")
                        else:
                            srv.vfs.mkdir_p(target)
                            send_line(f'257 "{target}" created')
                elif cmd == "RMD":
                    target = resolve(arg)
                    if srv.vfs.remove_dir(target):
                        send_line("250 Directory removed")
                    else:
                        send_line("550 Cannot remove directory")
                elif cmd == "SIZE":
                    target = resolve(arg)
                    sz = srv.vfs.file_size(target)
                    if sz is None:
                        if srv.size_zero_for_missing:
                            send_line("213 0")
                        else:
                            send_line("550 File not found")
                    else:
                        send_line(f"213 {sz}")
                elif cmd == "DELE":
                    target = resolve(arg)
                    existed = srv.vfs.delete_file(target)
                    if existed:
                        srv.record_dele(target)
                        if srv.dele_returns_226:
                            send_line("226 File deleted")
                        else:
                            send_line("250 File deleted")
                    else:
                        send_line("550 File not found")
                elif cmd == "RNFR":
                    rename_from = resolve(arg)
                    if srv.vfs.exists(rename_from):
                        send_line("350 Ready for RNTO")
                    else:
                        rename_from = None
                        send_line("550 Source not found")
                elif cmd == "RNTO":
                    dst = resolve(arg)
                    if rename_from and srv.vfs.rename(rename_from, dst):
                        rename_from = None
                        send_line("250 Rename successful")
                    else:
                        rename_from = None
                        send_line("550 Rename failed")
                elif cmd == "PASV":
                    close_pasv()
                    pasv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    pasv_sock.bind(("127.0.0.1", 0))
                    pasv_sock.listen(1)
                    pasv_sock.settimeout(5.0)
                    port = pasv_sock.getsockname()[1]
                    p1, p2 = port >> 8, port & 0xFF
                    send_line(f"227 Entering Passive Mode (127,0,0,1,{p1},{p2})")
                elif cmd in ("LIST", "NLST"):
                    target = resolve(arg) if arg.strip() else cwd
                    entries = srv.vfs.list_dir(target)
                    if entries is None:
                        close_pasv()
                        send_line("550 Not a directory")
                        continue
                    if pasv_sock is None:
                        send_line("425 Use PASV first")
                        continue
                    conn, _ = pasv_sock.accept()
                    close_pasv()
                    try:
                        send_line("150 Opening ASCII mode data connection")
                        if cmd == "LIST":
                            payload_lines = [
                                (
                                    f"{'d' if is_dir else '-'}rwxr-xr-x 1 0 0 {sz} "
                                    f"Dec 16 09:00 {name}"
                                )
                                for name, is_dir, sz in entries
                            ]
                        else:
                            payload_lines = [name for name, _, _ in entries]
                        body = ("\r\n".join(payload_lines) + ("\r\n" if payload_lines else "")).encode("utf-8")
                        conn.sendall(body)
                    finally:
                        conn.close()
                    send_line("226 Transfer complete")
                elif cmd == "RETR":
                    target = resolve(arg)
                    data = srv.vfs.read_file(target)
                    if data is None:
                        close_pasv()
                        send_line("550 File not found")
                        continue
                    if pasv_sock is None:
                        send_line("425 Use PASV first")
                        continue
                    conn, _ = pasv_sock.accept()
                    close_pasv()
                    try:
                        send_line("150 Opening BINARY mode data connection")
                        conn.sendall(data)
                    except OSError:
                        pass
                    finally:
                        conn.close()
                    send_line("226 Transfer complete")
                elif cmd == "STOR":
                    target = resolve(arg)
                    parent = posixpath.dirname(target)
                    if not srv.vfs.is_dir(parent):
                        close_pasv()
                        send_line("550 Parent directory missing")
                        continue
                    if pasv_sock is None:
                        send_line("425 Use PASV first")
                        continue
                    conn, _ = pasv_sock.accept()
                    close_pasv()
                    buf = io.BytesIO()
                    try:
                        send_line("150 Opening BINARY mode data connection")
                        while True:
                            chunk = conn.recv(65536)
                            if not chunk:
                                break
                            buf.write(chunk)
                    finally:
                        conn.close()
                    srv.vfs.write_file(target, buf.getvalue())
                    srv.record_stor(target)
                    send_line("226 Transfer complete")
                elif cmd == "SITE":
                    send_line("200 SITE OK")
                elif cmd == "QUIT":
                    send_line("221 Goodbye")
                    break
                else:
                    send_line(f"502 Command {cmd} not implemented")
        finally:
            close_pasv()


class _LocalTestFTPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        *,
        size_zero_for_missing: bool = False,
        dele_returns_226: bool = False,
    ) -> None:
        self.vfs = _VirtualFS()
        self.size_zero_for_missing = size_zero_for_missing
        self.dele_returns_226 = dele_returns_226
        self._rec_lock = threading.Lock()
        self.commands: list[tuple[str, str]] = []
        self.stor_paths: list[str] = []
        self.dele_paths: list[str] = []
        super().__init__(("127.0.0.1", 0), _FTPRequestHandler)
        self._thread = threading.Thread(
            target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )

    @property
    def host(self) -> str:
        return "127.0.0.1"

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    def config(self, storage_root: str = "/data") -> PS5ConnectionConfig:
        return PS5ConnectionConfig(host=self.host, port=self.port, storage_root=storage_root, timeout=5.0)

    def record_command(self, cmd: str, arg: str) -> None:
        with self._rec_lock:
            self.commands.append((cmd, arg))

    def record_stor(self, path: str) -> None:
        with self._rec_lock:
            self.stor_paths.append(path)

    def record_dele(self, path: str) -> None:
        with self._rec_lock:
            self.dele_paths.append(path)

    def __enter__(self) -> _LocalTestFTPServer:
        self._thread.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.shutdown()
        self.server_close()
        self._thread.join(timeout=3.0)


def _isolate_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))


def _make_sample_title_dir(root: Path) -> Path:
    title_dir = root / "PPSA99206-vulkan"
    (title_dir / "sce_module").mkdir(parents=True, exist_ok=True)
    (title_dir / "sce_sys").mkdir(parents=True, exist_ok=True)
    (title_dir / "assets").mkdir(parents=True, exist_ok=True)
    (title_dir / "game" / "romfs").mkdir(parents=True, exist_ok=True)
    (title_dir / "shader-cache").mkdir(parents=True, exist_ok=True)

    (title_dir / "eboot.bin").write_bytes(b"ELF_EBOOT_NEW" * 100)
    (title_dir / "sce_module" / "libc.prx").write_bytes(b"LIBC_PRX_DATA")
    (title_dir / "fefw.ini").write_text("[paths]\ndata=/data/fefw-ps5\n", encoding="utf-8")
    (title_dir / "sce_sys" / "icon0.png").write_bytes(b"PNG_ICON0")
    (title_dir / "sce_sys" / "pic0.png").write_bytes(b"PNG_PIC0")
    (title_dir / "sce_sys" / "pic1.png").write_bytes(b"PNG_PIC1")
    (title_dir / "sce_sys" / "param.json").write_text('{"titleId":"PPSA99206"}\n', encoding="utf-8")
    (title_dir / "game" / "romfs" / "romfs.bin").write_bytes(b"R" * 70_000)
    (title_dir / "shader-cache" / "shader-cache.pack").write_bytes(b"S" * 70_000)
    (title_dir / "assets" / "unchanged.bin").write_bytes(b"U" * 70_000)
    (title_dir / "assets" / "zero_missing.bin").write_bytes(b"Z" * 70_000)
    (title_dir / "assets" / "small.bin").write_bytes(b"small_v2")
    return title_dir


def test_config_roundtrip_and_resolve_data_slug(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_env(tmp_path, monkeypatch)

    default_cfg = load_ps5_config()
    assert default_cfg.host == ""
    assert default_cfg.port == 2121
    assert default_cfg.storage_root == "/data"

    save_ps5_config(PS5ConnectionConfig(host="192.168.1.77", port=2122, storage_root="/mnt/ext1"))
    loaded = load_ps5_config()
    assert loaded.host == "192.168.1.77"
    assert loaded.port == 2122
    assert loaded.storage_root == "/mnt/ext1"
    # Legacy "auto" or USB storage root must normalize safely to Internal SSD (/data)
    catalog.save_prefs(ps5_storage="/mnt/usb0")
    assert load_ps5_config().storage_root == "/data"
    catalog.save_prefs(ps5_storage="auto")
    assert load_ps5_config().storage_root == "/data"
    assert list(catalog.prefs_path().parent.glob("*.tmp")) == []

    port = PortEntry.from_dict(
        {
            "id": "fefw",
            "title_id": "PPSA99206",
            "name": "FEFW",
            "series": "FE",
            "status": "playable",
        }
    )
    assert resolve_data_slug(port) == "fefw-ps5"
    assert resolve_data_slug(port, {"data_slug": "custom-fefw"}) == "custom-fefw"


def test_probe_ps5_connection_uses_pasv_and_priority_order() -> None:
    assert SUPPORTED_STORAGE_ROOTS == ("/data", "/mnt/ext1")

    with _LocalTestFTPServer() as srv:
        srv.vfs.mkdir_p("/data")
        srv.vfs.mkdir_p("/mnt/ext1")
        srv.vfs.mkdir_p("/mnt/usb0")  # USB must never be probed or exposed

        status = probe_ps5_connection(srv.config())
        assert isinstance(status, list)
        assert isinstance(status, PS5ConnectionStatus)
        assert list(status) == ["/data", "/mnt/ext1"]
        assert status.connected is True

        cmds = [c for c, _ in srv.commands]
        assert "PASV" in cmds
        cwd_targets = [arg for cmd, arg in srv.commands if cmd == "CWD" and arg in SUPPORTED_STORAGE_ROOTS]
        assert cwd_targets == ["/data", "/mnt/ext1"]
        assert not any(arg == "/mnt/usb0" for _, arg in srv.commands)


def test_detect_installed_title_loose_ffpkg_and_none() -> None:
    with _LocalTestFTPServer() as srv:
        srv.vfs.mkdir_p("/mnt/ext1")
        srv.vfs.mkdir_p("/data")
        assert detect_installed_title(srv.config(), "PPSA99206", "fefw-ps5") is None

        # Loose installation + appmeta + saves
        srv.vfs.write_file("/mnt/ext1/homebrew/PPSA99206/eboot.bin", b"EBOOT_BYTES")
        srv.vfs.write_file("/mnt/ext1/homebrew/PPSA99206/sce_sys/param.json", b"{}")
        srv.vfs.write_file("/user/appmeta/PPSA99206/param.json", b"{}")
        srv.vfs.write_file("/mnt/ext1/fefw-ps5/saves/default/slot0.sav", b"SAVE")

        loose = detect_installed_title(srv.config(), "PPSA99206", "fefw-ps5")
        assert isinstance(loose, InstalledTitleStatus)
        assert loose.mode == "loose"
        assert loose.storage_root == "/mnt/ext1"
        assert loose.has_eboot is True
        assert loose.has_param_json is True
        assert loose.has_appmeta is True
        assert loose.has_ffpkg is False
        assert loose.has_saves is True
        assert loose.eboot_size == len(b"EBOOT_BYTES")
        assert loose.fast_update_ready is True

    with _LocalTestFTPServer() as srv:
        srv.vfs.mkdir_p("/data")
        srv.vfs.write_file("/data/homebrew/PPSA99201.ffpkg", b"FFPKG_IMAGE")
        ffpkg = detect_installed_title(srv.config(), "PPSA99201", "orbitals-ps5")
        assert ffpkg is not None
        assert ffpkg.mode == "ffpkg"
        assert ffpkg.storage_root == "/data"
        assert ffpkg.has_ffpkg is True
        assert ffpkg.has_eboot is False
        assert ffpkg.fast_update_ready is False


def test_deploy_title_full_param_json_last_and_size_quirks(tmp_path: Path) -> None:
    title_dir = _make_sample_title_dir(tmp_path)

    with _LocalTestFTPServer(size_zero_for_missing=True) as srv:
        srv.vfs.mkdir_p("/mnt/ext1")
        # Pre-populate unchanged large file (same size -> must skip), small file (must upload),
        # romfs.bin (same size -> must still upload because always-upload), and a precious save!
        srv.vfs.write_file("/mnt/ext1/homebrew/PPSA99206/assets/unchanged.bin", b"U" * 70_000)
        srv.vfs.write_file("/mnt/ext1/homebrew/PPSA99206/assets/small.bin", b"small_v1")
        srv.vfs.write_file("/mnt/ext1/fefw-ps5/game/romfs/romfs.bin", b"R" * 70_000)
        srv.vfs.write_file("/mnt/ext1/fefw-ps5/saves/default/slot0.sav", b"DO_NOT_TOUCH")

        events: list[str] = []
        summary = deploy_title(
            srv.config(storage_root="/mnt/ext1"),
            "PPSA99206",
            "fefw-ps5",
            title_dir,
            fast_update=False,
            include_appmeta=True,
            progress_cb=events.append,
        )
        assert isinstance(summary, DeploySummary)
        assert "PASV" in [c for c, _ in srv.commands]

        # param.json MUST be the very last STOR command in the entire transfer
        assert srv.stor_paths[-1] == "/mnt/ext1/homebrew/PPSA99206/sce_sys/param.json"

        # Verify skip vs always-upload vs SIZE=0 missing quirk
        assert "/mnt/ext1/homebrew/PPSA99206/assets/unchanged.bin" in summary.skipped
        assert "/mnt/ext1/homebrew/PPSA99206/assets/unchanged.bin" not in srv.stor_paths
        assert "/mnt/ext1/homebrew/PPSA99206/assets/small.bin" in summary.uploaded
        assert "/mnt/ext1/homebrew/PPSA99206/assets/zero_missing.bin" in summary.uploaded
        assert "/mnt/ext1/fefw-ps5/game/romfs/romfs.bin" in summary.uploaded
        assert "/mnt/ext1/fefw-ps5/shader-cache/shader-cache.pack" in summary.uploaded
        assert "/mnt/ext1/fefw-ps5/fefw.ini" in summary.uploaded
        assert "/mnt/ext1/homebrew/PPSA99206/fefw_data_root.txt" in summary.uploaded
        assert srv.vfs.read_file("/mnt/ext1/homebrew/PPSA99206/fefw_data_root.txt") == b"/mnt/ext1/fefw-ps5\n"

        # Verify appmeta mirrored before param.json
        assert "/user/appmeta/PPSA99206/icon0.png" in srv.stor_paths
        assert "/user/appmeta/PPSA99206/pic0.png" in srv.stor_paths
        assert "/user/appmeta/PPSA99206/pic1.png" in srv.stor_paths
        assert srv.stor_paths.index("/user/appmeta/PPSA99206/icon0.png") < srv.stor_paths.index(
            "/mnt/ext1/homebrew/PPSA99206/sce_sys/param.json"
        )

        # Saves untouched
        assert srv.vfs.read_file("/mnt/ext1/fefw-ps5/saves/default/slot0.sav") == b"DO_NOT_TOUCH"
        assert len(events) > 0


def test_deploy_title_fast_update_uploads_only_runtime_and_keeps_saves(tmp_path: Path) -> None:
    title_dir = _make_sample_title_dir(tmp_path)

    with _LocalTestFTPServer() as srv:
        srv.vfs.mkdir_p("/mnt/ext1")
        srv.vfs.write_file("/mnt/ext1/fefw-ps5/saves/default/slot0.sav", b"KEEP_ME")

        summary = deploy_title(
            srv.config(storage_root="/mnt/ext1"),
            "PPSA99206",
            "fefw-ps5",
            title_dir,
            fast_update=True,
            include_appmeta=True,
        )
        assert summary.mode == "fast_update"
        assert srv.stor_paths[-1] == "/mnt/ext1/homebrew/PPSA99206/sce_sys/param.json"
        assert "/mnt/ext1/homebrew/PPSA99206/eboot.bin" in summary.uploaded
        assert "/mnt/ext1/homebrew/PPSA99206/sce_module/libc.prx" in summary.uploaded
        assert "/mnt/ext1/homebrew/PPSA99206/fefw.ini" in summary.uploaded
        assert "/mnt/ext1/fefw-ps5/fefw.ini" in summary.uploaded
        assert "/user/appmeta/PPSA99206/icon0.png" in summary.uploaded

        # Heavy assets skipped
        assert "/mnt/ext1/fefw-ps5/game/romfs/romfs.bin" in summary.skipped
        assert "/mnt/ext1/fefw-ps5/shader-cache/shader-cache.pack" in summary.skipped
        assert "/mnt/ext1/fefw-ps5/game/romfs/romfs.bin" not in srv.stor_paths
        assert "/mnt/ext1/fefw-ps5/shader-cache/shader-cache.pack" not in srv.stor_paths

        assert srv.vfs.read_file("/mnt/ext1/fefw-ps5/saves/default/slot0.sav") == b"KEEP_ME"


def test_deploy_ffpkg_with_progress(tmp_path: Path) -> None:
    ffpkg = tmp_path / "PPSA99206.ffpkg"
    payload = b"FFPKG_HEADER" + (b"X" * 16384)
    ffpkg.write_bytes(payload)

    with _LocalTestFTPServer() as srv:
        srv.vfs.mkdir_p("/mnt/ext1")
        progress_msgs: list[str] = []
        summary = deploy_ffpkg(
            srv.config(storage_root="/mnt/ext1"),
            "PPSA99206",
            ffpkg,
            progress_cb=progress_msgs.append,
        )
        assert summary.mode == "ffpkg"
        assert summary.storage_root == "/mnt/ext1"
        assert summary.uploaded == ["/mnt/ext1/homebrew/PPSA99206.ffpkg"]
        assert srv.vfs.read_file("/mnt/ext1/homebrew/PPSA99206.ffpkg") == payload
        assert len(progress_msgs) > 0


def test_deploy_appmeta_mirrors_both_and_cleans_stale_with_226_quirk(tmp_path: Path) -> None:
    png_dir = tmp_path / "art_png"
    png_dir.mkdir()
    (png_dir / "icon0.png").write_bytes(b"PNG_ICON")
    (png_dir / "pic0.png").write_bytes(b"PNG_PIC0")
    (png_dir / "pic1.png").write_bytes(b"PNG_PIC1")

    with _LocalTestFTPServer(dele_returns_226=True) as srv:
        srv.vfs.mkdir_p("/mnt/ext1")
        # Stale DDS files in both locations
        srv.vfs.write_file("/mnt/ext1/homebrew/PPSA99206/sce_sys/pic0.dds", b"OLD_DDS0")
        srv.vfs.write_file("/mnt/ext1/homebrew/PPSA99206/sce_sys/pic1.dds", b"OLD_DDS1")
        srv.vfs.write_file("/user/appmeta/PPSA99206/pic0.dds", b"OLD_DDS0")
        srv.vfs.write_file("/user/appmeta/PPSA99206/pic1.dds", b"OLD_DDS1")

        uploaded = deploy_appmeta(srv.config(storage_root="/mnt/ext1"), "PPSA99206", png_dir)
        assert "/mnt/ext1/homebrew/PPSA99206/sce_sys/icon0.png" in uploaded
        assert "/mnt/ext1/homebrew/PPSA99206/sce_sys/pic0.png" in uploaded
        assert "/mnt/ext1/homebrew/PPSA99206/sce_sys/pic1.png" in uploaded
        assert "/user/appmeta/PPSA99206/icon0.png" in uploaded
        assert "/user/appmeta/PPSA99206/pic0.png" in uploaded
        assert "/user/appmeta/PPSA99206/pic1.png" in uploaded

        # Stale .dds deleted despite 226 reply on DELE
        assert srv.vfs.read_file("/mnt/ext1/homebrew/PPSA99206/sce_sys/pic0.dds") is None
        assert srv.vfs.read_file("/mnt/ext1/homebrew/PPSA99206/sce_sys/pic1.dds") is None
        assert srv.vfs.read_file("/user/appmeta/PPSA99206/pic0.dds") is None
        assert srv.vfs.read_file("/user/appmeta/PPSA99206/pic1.dds") is None

        # Conversely, deploying DDS deletes stale PNGs
        dds_dir = tmp_path / "art_dds"
        dds_dir.mkdir()
        (dds_dir / "icon0.png").write_bytes(b"PNG_ICON2")
        (dds_dir / "pic0.dds").write_bytes(b"DDS_PIC0")
        (dds_dir / "pic1.dds").write_bytes(b"DDS_PIC1")

        deploy_appmeta(srv.config(storage_root="/mnt/ext1"), "PPSA99206", dds_dir)
        assert srv.vfs.read_file("/mnt/ext1/homebrew/PPSA99206/sce_sys/pic0.png") is None
        assert srv.vfs.read_file("/mnt/ext1/homebrew/PPSA99206/sce_sys/pic1.png") is None
        assert srv.vfs.read_file("/user/appmeta/PPSA99206/pic0.png") is None
        assert srv.vfs.read_file("/user/appmeta/PPSA99206/pic1.png") is None
        assert srv.vfs.read_file("/user/appmeta/PPSA99206/pic0.dds") == b"DDS_PIC0"


def test_protected_save_path_error_and_path_validation(tmp_path: Path) -> None:
    protected_paths = [
        "/mnt/ext1/fefw-ps5/saves",
        "/mnt/ext1/fefw-ps5/saves/default/save.dat",
        "/data/homebrew/PPSA99206/saves",
        "/data/homebrew/PPSA99206/saves/slot0.sav",
        "/user/home/10000000/savedata/PPSA99206",
        "/mnt/ext1/fefw-ps5/user/save0",
        "/mnt/ext1/fefw-ps5/user/SaveData/slot1.bin",
        "/mnt/ext1/fefw-ps5/users.txt",
        "/mnt/ext1/fefw-ps5/user/users.txt",
    ]
    for bad_save in protected_paths:
        with pytest.raises(ProtectedSavePathError):
            _validate_remote_path(
                bad_save,
                title_id="PPSA99206",
                data_slug="fefw-ps5",
                port_id="fefw",
                write=True,
            )

    # Traversal / unsafe / out-of-allowlist paths
    for bad_syntax in [
        "",
        "relative/path",
        "/mnt/ext1/fefw-ps5/../other",
        "/mnt/ext1/fefw-ps5/./file",
        "/mnt/ext1/fefw-ps5\\bad",
        "/mnt/ext1/fefw-ps5/bad\x00file",
        "/etc/passwd",
        "/data/fefw/read_only_log_root.txt",
    ]:
        with pytest.raises(ValueError):
            _validate_remote_path(
                bad_syntax,
                title_id="PPSA99206",
                data_slug="fefw-ps5",
                port_id="fefw",
                write=True,
            )

    # Read-only log path under /data/<port_id> is permitted with write=False
    assert (
        _validate_remote_path(
            "/data/fefw/boot.log",
            title_id="PPSA99206",
            data_slug="fefw-ps5",
            port_id="fefw",
            write=False,
        )
        == "/data/fefw/boot.log"
    )

    # Even deploy_title refuses a local title_dir containing a sneaky saves/ subdir
    sneaky = tmp_path / "sneaky_title"
    (sneaky / "sce_sys").mkdir(parents=True)
    (sneaky / "saves").mkdir(parents=True)
    (sneaky / "eboot.bin").write_bytes(b"EBOOT")
    (sneaky / "sce_sys" / "param.json").write_text("{}", encoding="utf-8")
    (sneaky / "saves" / "overwrite.sav").write_bytes(b"BOOM")

    with _LocalTestFTPServer() as srv:
        srv.vfs.mkdir_p("/mnt/ext1")
        with pytest.raises(ProtectedSavePathError):
            deploy_title(srv.config(), "PPSA99206", "fefw-ps5", sneaky)


def test_list_save_profiles_and_export_saves_atomic_zip(tmp_path: Path) -> None:
    with _LocalTestFTPServer() as srv:
        srv.vfs.mkdir_p("/mnt/ext1")
        srv.vfs.write_file("/mnt/ext1/fefw-ps5/saves/default/slot0.sav", b"SAVE_000")
        srv.vfs.write_file("/mnt/ext1/fefw-ps5/saves/default/slot1.sav", b"SAVE_0011")
        srv.vfs.write_file("/mnt/ext1/fefw-ps5/saves/profile2/data.bin", b"P2")

        profiles = list_save_profiles(srv.config(), "fefw-ps5")
        assert [p.name for p in profiles] == ["default", "profile2"]
        assert profiles[0] == SaveProfileInfo(
            name="default",
            storage_root="/mnt/ext1",
            remote_path="/mnt/ext1/fefw-ps5/saves/default",
            file_count=2,
            total_bytes=17,
        )
        assert profiles[1].file_count == 1
        assert profiles[1].total_bytes == 2

        backup_zip = tmp_path / "saves_backup.zip"
        res = export_saves(srv.config(), "fefw-ps5", backup_zip)
        assert backup_zip.is_file()
        assert list(tmp_path.glob("*.tmp")) == []
        assert res["file_count"] == 3
        with zipfile.ZipFile(backup_zip, "r") as zf:
            names = set(zf.namelist())
            assert names == {"default/slot0.sav", "default/slot1.sav", "profile2/data.bin"}
            assert zf.read("default/slot0.sav") == b"SAVE_000"

    # Fallback save dir under <storage>/<data_slug>/user/save* + directory export
    with _LocalTestFTPServer() as srv:
        srv.vfs.mkdir_p("/data")
        srv.vfs.write_file("/data/fefw-ps5/user/save0/slotA.bin", b"FALLBACK_SAVE")
        out_dir = tmp_path / "dir_export"
        fb_res = export_saves(srv.config(), "fefw-ps5", out_dir)
        assert fb_res["file_count"] == 1
        assert (out_dir / "user" / "save0" / "slotA.bin").read_bytes() == b"FALLBACK_SAVE"


def test_import_saves_rejects_zip_slip_before_touching_ps5(tmp_path: Path) -> None:
    malicious_cases = [
        ("../evil.sav", 0),
        ("/abs/evil.sav", 0),
        ("C:/evil.sav", 0),
        ("sub\\evil.sav", 0),
        ("symlink_save", (stat.S_IFLNK | 0o777) << 16),
    ]

    with _LocalTestFTPServer() as srv:
        srv.vfs.mkdir_p("/mnt/ext1")
        srv.vfs.write_file("/mnt/ext1/fefw-ps5/saves/default/existing.sav", b"SAFE")

        for idx, (member_name, ext_attr) in enumerate(malicious_cases):
            bad_zip = tmp_path / f"bad_{idx}.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zi = zipfile.ZipInfo(member_name)
                if ext_attr:
                    zi.create_system = 3  # Unix
                    zi.external_attr = ext_attr
                zf.writestr(zi, b"MALICIOUS")

            cmds_before = len(srv.commands)
            with pytest.raises(ValueError):
                import_saves(
                    srv.config(),
                    "fefw-ps5",
                    bad_zip,
                    backup_dir=tmp_path / "backups",
                )
            # Zero FTP commands sent to PS5 before Zip-Slip check fails!
            assert len(srv.commands) == cmds_before
            assert srv.vfs.read_file("/mnt/ext1/fefw-ps5/saves/default/existing.sav") == b"SAFE"


def test_import_saves_creates_pre_import_backup_and_aborts_on_backup_failure(tmp_path: Path) -> None:
    good_zip = tmp_path / "import.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("slot0.sav", b"NEW_SAVE_DATA")
        zf.writestr("nested/meta.bin", b"META")

    with _LocalTestFTPServer() as srv:
        srv.vfs.mkdir_p("/mnt/ext1")
        srv.vfs.write_file("/mnt/ext1/fefw-ps5/saves/default/old.sav", b"OLD_PRECIOUS_SAVE")

        # Simulate backup failure when remote saves exist (backup_dir points to an existing regular file!)
        blocked_backup_dir = tmp_path / "not_a_dir"
        blocked_backup_dir.write_text("blocker", encoding="utf-8")
        with pytest.raises(OSError):
            import_saves(
                srv.config(),
                "fefw-ps5",
                good_zip,
                profile="default",
                backup_dir=blocked_backup_dir,
            )
        # No STOR issued; original save intact
        assert srv.stor_paths == []
        assert srv.vfs.read_file("/mnt/ext1/fefw-ps5/saves/default/old.sav") == b"OLD_PRECIOUS_SAVE"

        # Normal import with valid backup_dir
        backup_dir = tmp_path / "backups"
        result = import_saves(
            srv.config(),
            "fefw-ps5",
            good_zip,
            profile="default",
            backup_dir=backup_dir,
        )
        backup_path = Path(result["backup_path"])
        assert backup_path.is_file()
        with zipfile.ZipFile(backup_path, "r") as zf:
            assert zf.read("default/old.sav") == b"OLD_PRECIOUS_SAVE"

        assert srv.vfs.read_file("/mnt/ext1/fefw-ps5/saves/default/slot0.sav") == b"NEW_SAVE_DATA"
        assert srv.vfs.read_file("/mnt/ext1/fefw-ps5/saves/default/nested/meta.bin") == b"META"


def test_pull_ps5_logs_scans_all_roots_and_enforces_16mib_cap(tmp_path: Path) -> None:
    with _LocalTestFTPServer() as srv:
        srv.vfs.mkdir_p("/mnt/ext1")
        srv.vfs.mkdir_p("/data")
        srv.vfs.write_file("/mnt/ext1/fefw-ps5/logs/app.log", b"line1\nline2\n")
        srv.vfs.write_file("/mnt/ext1/fefw-ps5/boot.txt", b"boot ok\n")
        srv.vfs.write_file("/mnt/ext1/homebrew/PPSA99206/recomp.log", b"recomp ok\n")
        srv.vfs.write_file("/data/fefw/legacy.log", b"legacy ok\n")
        srv.vfs.write_file("/mnt/ext1/fefw-ps5/logs/ignore.bin", b"\x00\x01\x02")
        # Oversized log > 16 MiB (virtual size without allocating 16 MiB in RAM)
        srv.vfs.write_file(
            "/mnt/ext1/fefw-ps5/logs/huge.log",
            b"SHOULD_NOT_DOWNLOAD",
            virtual_size=MAX_REMOTE_LOG_BYTES + 1024,
        )

        logs = pull_ps5_logs(
            srv.config(),
            "PPSA99206",
            "fefw-ps5",
            "fefw",
            tmp_path / "logs_out",
        )
        assert RemoteLogFile is PS5LogFile
        by_path = {entry.remote_path: entry for entry in logs}
        assert logs == sorted(logs, key=lambda x: x.remote_path)

        assert "/mnt/ext1/fefw-ps5/logs/ignore.bin" not in by_path
        assert "/mnt/ext1/fefw-ps5/logs/app.log" in by_path
        assert "/mnt/ext1/fefw-ps5/boot.txt" in by_path
        assert "/mnt/ext1/homebrew/PPSA99206/recomp.log" in by_path
        assert "/data/fefw/legacy.log" in by_path

        app_log = by_path["/mnt/ext1/fefw-ps5/logs/app.log"]
        assert app_log.content == "line1\nline2\n"
        assert app_log.preview == "line1\nline2\n"
        assert app_log.local_path is not None and app_log.local_path.is_file()
        assert app_log.skipped_oversized is False

        huge_log = by_path["/mnt/ext1/fefw-ps5/logs/huge.log"]
        assert huge_log.skipped_oversized is True
        assert huge_log.size == MAX_REMOTE_LOG_BYTES + 1024
        assert "16" in huge_log.warning or "cap" in huge_log.warning.lower()


def test_remote_mods_list_upload_delete_and_save_isolation(tmp_path: Path) -> None:
    mod_dir = tmp_path / "hd_textures"
    (mod_dir / "romfs" / "tex").mkdir(parents=True)
    (mod_dir / "romfs" / "tex" / "hero.bin").write_bytes(b"TEX_DATA")
    (mod_dir / "info.txt").write_text("HD Pack", encoding="utf-8")

    with _LocalTestFTPServer(dele_returns_226=True) as srv:
        srv.vfs.mkdir_p("/mnt/ext1")
        srv.vfs.write_file("/mnt/ext1/fefw-ps5/saves/default/slot0.sav", b"SAFE_SAVE")
        m2_cfg = srv.config(storage_root="/mnt/ext1")

        uploaded = upload_mod_folder(m2_cfg, "fefw-ps5", mod_dir, "hd_textures")
        assert "/mnt/ext1/fefw-ps5/mods/hd_textures/info.txt" in uploaded
        assert "/mnt/ext1/fefw-ps5/mods/hd_textures/romfs/tex/hero.bin" in uploaded

        mods = list_remote_mods(m2_cfg, "fefw-ps5")
        assert [m["name"] for m in mods] == ["hd_textures"]
        assert mods[0]["is_dir"] is True

        removed = delete_remote_mod(m2_cfg, "fefw-ps5", "hd_textures")
        assert removed >= 2
        assert list_remote_mods(m2_cfg, "fefw-ps5") == []
        assert srv.vfs.read_file("/mnt/ext1/fefw-ps5/saves/default/slot0.sav") == b"SAFE_SAVE"

        for bad_mod in ["", ".", "..", "../saves", "a/b", "a\\b"]:
            with pytest.raises(ValueError):
                upload_mod_folder(m2_cfg, "fefw-ps5", mod_dir, bad_mod)
            with pytest.raises(ValueError):
                delete_remote_mod(m2_cfg, "fefw-ps5", bad_mod)


def test_deploy_title_cleans_stale_dds_in_title_sce_sys(tmp_path: Path) -> None:
    title_dir = _make_sample_title_dir(tmp_path)

    with _LocalTestFTPServer(dele_returns_226=True) as srv:
        srv.vfs.mkdir_p("/mnt/ext1")
        # Pre-existing stale .dds artwork in BOTH {title_root}/sce_sys and /user/appmeta
        srv.vfs.write_file("/mnt/ext1/homebrew/PPSA99206/sce_sys/pic0.dds", b"OLD_DDS0")
        srv.vfs.write_file("/mnt/ext1/homebrew/PPSA99206/sce_sys/pic1.dds", b"OLD_DDS1")
        srv.vfs.write_file("/user/appmeta/PPSA99206/pic0.dds", b"OLD_APPMETA_DDS0")

        summary = deploy_title(
            srv.config(storage_root="/mnt/ext1"),
            "PPSA99206",
            "fefw-ps5",
            title_dir,
            fast_update=False,
            include_appmeta=True,
        )
        assert srv.vfs.read_file("/mnt/ext1/homebrew/PPSA99206/sce_sys/pic0.dds") is None
        assert srv.vfs.read_file("/mnt/ext1/homebrew/PPSA99206/sce_sys/pic1.dds") is None
        assert srv.vfs.read_file("/user/appmeta/PPSA99206/pic0.dds") is None
        assert "/mnt/ext1/homebrew/PPSA99206/sce_sys/pic0.dds" in summary.deleted
        assert "/mnt/ext1/homebrew/PPSA99206/sce_sys/pic1.dds" in summary.deleted

    # Also verify DDS deployment deletes stale PNGs in {title_root}/sce_sys even when no local PNG exists
    dds_title = tmp_path / "dds_title"
    (dds_title / "sce_sys").mkdir(parents=True)
    (dds_title / "eboot.bin").write_bytes(b"ELF")
    (dds_title / "sce_sys" / "icon0.png").write_bytes(b"ICON")
    (dds_title / "sce_sys" / "pic0.dds").write_bytes(b"DDS0")
    (dds_title / "sce_sys" / "pic1.dds").write_bytes(b"DDS1")
    (dds_title / "sce_sys" / "param.json").write_text('{"titleId":"PPSA99206"}\n', encoding="utf-8")

    with _LocalTestFTPServer(dele_returns_226=True) as srv:
        srv.vfs.mkdir_p("/mnt/ext1")
        srv.vfs.write_file("/mnt/ext1/homebrew/PPSA99206/sce_sys/pic0.png", b"OLD_PNG0")
        srv.vfs.write_file("/mnt/ext1/homebrew/PPSA99206/sce_sys/pic1.png", b"OLD_PNG1")

        summary2 = deploy_title(
            srv.config(storage_root="/mnt/ext1"),
            "PPSA99206",
            "fefw-ps5",
            dds_title,
            include_appmeta=False,
        )
        assert srv.vfs.read_file("/mnt/ext1/homebrew/PPSA99206/sce_sys/pic0.png") is None
        assert srv.vfs.read_file("/mnt/ext1/homebrew/PPSA99206/sce_sys/pic1.png") is None
        assert "/mnt/ext1/homebrew/PPSA99206/sce_sys/pic0.png" in summary2.deleted
        assert "/mnt/ext1/homebrew/PPSA99206/sce_sys/pic1.png" in summary2.deleted


def test_ftp_download_bytes_and_pull_logs_enforce_max_bytes_when_size_is_zero(tmp_path: Path) -> None:
    from hub.ps5_ftp import _open_ftp

    with _LocalTestFTPServer(size_zero_for_missing=True) as srv:
        srv.vfs.mkdir_p("/mnt/ext1")
        # File reports size=0 via LIST and SIZE=213 0, yet actual RETR stream exceeds 16 MiB
        oversized_payload = b"L" * (MAX_REMOTE_LOG_BYTES + 4096)
        srv.vfs.write_file("/mnt/ext1/fefw-ps5/logs/zero_size_huge.log", oversized_payload, virtual_size=0)
        srv.vfs.write_file("/mnt/ext1/fefw-ps5/logs/ok.log", b"small ok log\n")

        # Direct _ftp_download_bytes cap test
        with _open_ftp(srv.config()) as ftp:
            with pytest.raises(ValueError, match="limit|cap|exceeds"):
                _ftp_download_bytes(ftp, "/mnt/ext1/fefw-ps5/logs/ok.log", max_bytes=4)

        logs = pull_ps5_logs(
            srv.config(),
            "PPSA99206",
            "fefw-ps5",
            "fefw",
            tmp_path / "logs_out",
        )
        by_path = {entry.remote_path: entry for entry in logs}
        assert "/mnt/ext1/fefw-ps5/logs/zero_size_huge.log" in by_path
        huge = by_path["/mnt/ext1/fefw-ps5/logs/zero_size_huge.log"]
        assert huge.skipped_oversized is True
        assert huge.local_path is None
        assert "/mnt/ext1/fefw-ps5/logs/ok.log" in by_path
        assert by_path["/mnt/ext1/fefw-ps5/logs/ok.log"].content == "small ok log\n"


def test_list_remote_mods_missing_dir_never_lists_root_on_quirky_ps5_ftp() -> None:
    """Regression test: PS5 ftpsrv returns '/' root listing on LIST <missing_dir> unless CWD is verified first."""
    import ftplib

    class _QuirkyPS5FTP:
        def __init__(self) -> None:
            self.cwd_path = "/"

        def connect(self, host: str, port: int = 21, timeout: float = 20.0) -> str:
            return "220 ftpsrv ready"

        def login(self, user: str = "anonymous", passwd: str = "") -> str:
            return "230 logged in"

        def set_pasv(self, val: bool) -> None:
            return None

        def pwd(self) -> str:
            return self.cwd_path

        def cwd(self, path: str) -> str:
            if path in ("/", "/data"):
                self.cwd_path = path
                return "250 OK"
            raise ftplib.error_perm("550 Directory not found")

        def mlsd(self, path: str = "") -> list:
            raise ftplib.error_perm("500 MLSD unsupported")

        def retrlines(self, cmd: str, cb) -> str:
            # Quirky PS5 ftpsrv: ignores missing path argument on LIST and dumps '/'!
            for name in ("adm", "app_temp0", "dev", "hdd", "mini-syscore.elf"):
                cb(f"drwxr-xr-x 2 root wheel 0 Jan 01 00:00 {name}")
            return "226 OK"

        def nlst(self, path: str = "") -> list[str]:
            return ["adm", "dev", "hdd"]

        def quit(self) -> str:
            return "221 Bye"

        def close(self) -> None:
            return None

    cfg = PS5ConnectionConfig(host="192.168.1.50", port=2121, storage_root="/data")
    mods = list_remote_mods(cfg, "totk-ps5", ftp_factory=_QuirkyPS5FTP)
    assert mods == []


def test_list_remote_mods_detects_mods_when_ps5_pwd_resolves_data_symlink_to_user_data() -> None:
    """Regression test: on PS5, /data is a symlink to /user/data so PWD returns /user/data/<slug>/mods."""
    import ftplib

    class _PS5SymlinkFTP:
        def __init__(self) -> None:
            self.cwd_path = "/"

        def connect(self, host: str, port: int = 21, timeout: float = 20.0) -> str:
            return "220 ftpsrv ready"

        def login(self, user: str = "anonymous", passwd: str = "") -> str:
            return "230 logged in"

        def set_pasv(self, val: bool) -> None:
            return None

        def pwd(self) -> str:
            return self.cwd_path

        def cwd(self, path: str) -> str:
            if path == "/data/totk-ps5/mods":
                # Real PS5 ftpsrv resolves /data -> /user/data
                self.cwd_path = "/user/data/totk-ps5/mods"
                return "250 OK"
            raise ftplib.error_perm("550 Not found")

        def mlsd(self, path: str = "") -> list:
            # Real PS5 ftpsrv bug: MLSD ignores path or fails
            raise ftplib.error_perm("502 Command not implemented")

        def retrlines(self, cmd: str, cb) -> str:
            if self.cwd_path == "/user/data/totk-ps5/mods":
                cb("drwxrwxrwx 1 0 0 0 Dec 16 09:00 maliketh_s_black_blade")
                cb("drwxrwxrwx 1 0 0 0 Dec 16 09:00 serfrost_s_defogger_native")
                return "226 Transfer complete"
            return "226 Transfer complete"

        def quit(self) -> str:
            return "221 Bye"

        def close(self) -> None:
            return None

    cfg = PS5ConnectionConfig(host="192.168.1.50", port=2121, storage_root="/data")
    mods = list_remote_mods(cfg, "totk-ps5", ftp_factory=_PS5SymlinkFTP)
    assert [m["name"] for m in mods] == ["maliketh_s_black_blade", "serfrost_s_defogger_native"]


def test_uninstall_title_removes_game_and_ffpkg_while_preserving_saves() -> None:
    import ftplib
    from hub.ps5_ftp import uninstall_title

    tree: dict[str, set[str]] = {
        "/mnt/ext1": {"homebrew", "fefw-ps5"},
        "/mnt/ext1/homebrew": {"PPSA99206", "PPSA99206.ffpkg"},
        "/mnt/ext1/homebrew/PPSA99206": {"eboot.bin", "sce_sys"},
        "/mnt/ext1/homebrew/PPSA99206/sce_sys": {"param.json"},
        "/mnt/ext1/fefw-ps5": {"game", "saves", "fefw.ini"},
        "/mnt/ext1/fefw-ps5/game": {"fefw.nup"},
        "/mnt/ext1/fefw-ps5/saves": {"slot0.sav"},
    }
    dirs = {
        "/mnt/ext1",
        "/mnt/ext1/homebrew",
        "/mnt/ext1/homebrew/PPSA99206",
        "/mnt/ext1/homebrew/PPSA99206/sce_sys",
        "/mnt/ext1/fefw-ps5",
        "/mnt/ext1/fefw-ps5/game",
        "/mnt/ext1/fefw-ps5/saves",
    }

    class _UninstallFakeFTP:
        def __init__(self) -> None:
            self.cwd_path = "/"

        def connect(self, host: str, port: int = 21, timeout: float = 20.0) -> str:
            return "220 ready"

        def login(self, user: str = "anonymous", passwd: str = "") -> str:
            return "230 ok"

        def set_pasv(self, val: bool) -> None:
            return None

        def pwd(self) -> str:
            return self.cwd_path

        def cwd(self, path: str) -> str:
            if path in dirs:
                self.cwd_path = path
                return "250 OK"
            raise ftplib.error_perm("550 Not found")

        def retrlines(self, cmd: str, cb) -> str:
            for name in sorted(tree.get(self.cwd_path, set())):
                full = f"{self.cwd_path.rstrip('/')}/{name}"
                prefix = "drwxrwxrwx" if full in dirs else "-rw-rw-rw-"
                cb(f"{prefix} 1 0 0 123 Dec 16 12:00 {name}")
            return "226 OK"

        def delete(self, path: str) -> str:
            parent, name = path.rsplit("/", 1)
            if name not in tree.get(parent, set()):
                raise ftplib.error_perm("550 Not found")
            tree[parent].remove(name)
            # Simulate real PS5 ftpsrv replying 226 instead of 250!
            raise ftplib.error_reply("226 File deleted")

        def rmd(self, path: str) -> str:
            if path not in dirs or tree.get(path):
                raise ftplib.error_perm("550 Not empty")
            dirs.remove(path)
            tree.pop(path, None)
            parent, name = path.rsplit("/", 1)
            tree.get(parent, set()).discard(name)
            return "250 OK"

        def quit(self) -> str:
            return "221 Bye"

        def close(self) -> None:
            return None

    cfg = PS5ConnectionConfig(host="10.0.0.195", port=2121, storage_root="/mnt/ext1")
    summary = uninstall_title(cfg, "PPSA99206", "fefw-ps5", ftp_factory=_UninstallFakeFTP)
    assert summary.removed_ffpkg is True
    assert summary.deleted_files == 5  # eboot.bin, param.json, PPSA99206.ffpkg, fefw.nup, fefw.ini
    assert "/mnt/ext1/homebrew/PPSA99206" not in dirs
    assert "PPSA99206.ffpkg" not in tree["/mnt/ext1/homebrew"]
    assert "/mnt/ext1/fefw-ps5/saves" in summary.preserved_paths
    assert "slot0.sav" in tree["/mnt/ext1/fefw-ps5/saves"]
    assert tree["/mnt/ext1/fefw-ps5"] == {"saves"}


def test_deploy_title_uploads_totk_sibling_data_dir_preserves_saves_and_rewrites_ini(tmp_path: Path) -> None:
    """Family C (TOTK) sibling data_totk_ps5/ is deployed to <storage>/totk-ps5/ with ini rewrite & save protection."""
    import ftplib

    title_dir = tmp_path / "PPSA99199"
    (title_dir / "sce_sys").mkdir(parents=True)
    (title_dir / "eboot.bin").write_bytes(b"ELF-TOTK")
    (title_dir / "sce_sys" / "param.json").write_text('{"titleId":"PPSA99199"}', encoding="utf-8")

    sibling = tmp_path / "data_totk_ps5"
    (sibling / "exefs").mkdir(parents=True)
    (sibling / "romfs").mkdir(parents=True)
    (sibling / "shader-cache").mkdir(parents=True)
    (sibling / "saves" / "user0").mkdir(parents=True)
    (sibling / ".work").mkdir(parents=True)
    (sibling / "exefs" / "main").write_bytes(b"MAIN")
    (sibling / "romfs" / "romfs.bin").write_bytes(b"ROMFS")
    (sibling / "shader-cache" / "shader-cache.pack").write_bytes(b"SPV")
    (sibling / "totk.ini").write_text("romfs=/data/totk-ps5/romfs/romfs.bin\n", encoding="utf-8")
    (sibling / "saves" / "user0" / "slot0.sav").write_bytes(b"SAVE")
    (sibling / ".work" / "scratch.o").write_bytes(b"TMP")

    uploaded_blobs: dict[str, bytes] = {}
    upload_order: list[str] = []

    class _TotkFakeFTP:
        def connect(self, host: str, port: int = 2121, timeout: float = 15.0) -> str:
            return "220 Ready"

        def login(self, user: str = "anonymous", passwd: str = "") -> str:
            return "230 OK"

        def set_pasv(self, val: bool) -> None:
            return None

        def voidcmd(self, cmd: str) -> str:
            return "200 OK"

        def cwd(self, path: str) -> str:
            return "250 OK"

        def mkd(self, path: str) -> str:
            return "257 OK"

        def size(self, path: str) -> int | None:
            return None

        def delete(self, path: str) -> str:
            raise ftplib.error_perm("550 Not found")

        def storbinary(self, cmd: str, fp, blocksize: int = 65536, callback=None) -> str:
            remote = cmd.split(" ", 1)[1]
            data = fp.read()
            if callback is not None:
                callback(data)
            uploaded_blobs[remote] = data
            upload_order.append(remote)
            return "226 Done"

        def quit(self) -> str:
            return "221 Bye"

        def close(self) -> None:
            return None

    cfg = PS5ConnectionConfig(host="10.0.0.195", port=2121, storage_root="/mnt/ext1")
    summary = deploy_title(cfg, "PPSA99199", "totk-ps5", title_dir, include_appmeta=False, ftp_factory=_TotkFakeFTP)

    assert "/mnt/ext1/homebrew/PPSA99199/eboot.bin" in uploaded_blobs
    assert "/mnt/ext1/totk-ps5/exefs/main" in uploaded_blobs
    assert "/mnt/ext1/totk-ps5/romfs/romfs.bin" in uploaded_blobs
    assert "/mnt/ext1/totk-ps5/shader-cache/shader-cache.pack" in uploaded_blobs
    assert "/mnt/ext1/totk-ps5/totk.ini" in uploaded_blobs
    assert b"/mnt/ext1/totk-ps5/romfs/romfs.bin" in uploaded_blobs["/mnt/ext1/totk-ps5/totk.ini"]
    # Local totk.ini must stay untouched
    assert "/data/totk-ps5/romfs/romfs.bin" in (sibling / "totk.ini").read_text(encoding="utf-8")
    # saves/ and .work/ must NEVER be uploaded
    assert not any("slot0.sav" in k or ".work" in k for k in uploaded_blobs)
    # param.json must still be uploaded strictly LAST
    assert upload_order[-1] == "/mnt/ext1/homebrew/PPSA99199/sce_sys/param.json"
    assert summary.storage_root == "/mnt/ext1"


def test_is_fast_update_file_accepts_ent_table_bin():
    from hub.ps5_ftp import _is_fast_update_file

    assert _is_fast_update_file("Orbitals_data/ent_table.bin") is True
    assert _is_fast_update_file("ent_table.bin") is True
