# ps5-recomp-windows — Centralized save-safe passive PS5 FTP client.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure-stdlib passive FTP client for PS5 storage probing, deployment, appmeta, saves, logs, and mods."""

from __future__ import annotations

import ftplib
import io
import json
import os
import posixpath
import re
import stat
import struct
import tempfile
import zipfile
from collections.abc import Callable
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from hub import data_home
from hub.catalog import DEFAULT_PS5_STORAGE, PortEntry, load_prefs, normalize_ps5_storage, save_prefs

DEFAULT_STORAGE_ROOT: str = DEFAULT_PS5_STORAGE
SUPPORTED_STORAGE_ROOTS: tuple[str, ...] = (
    "/data",
    "/mnt/ext1",
)
STORAGE_ROOT_LABELS: dict[str, str] = {
    "/data": "Internal SSD (/data)",
    "/mnt/ext1": "M.2 Expansion SSD (/mnt/ext1)",
}

MAX_REMOTE_LOG_BYTES = 16 * 1024 * 1024  # 16 MiB
SIZE_SKIP_MIN_BYTES = 65536  # 64 KiB
_LOG_PREVIEW_CHARS = 8192

_ALWAYS_UPLOAD_NAMES: frozenset[str] = frozenset(
    {
        "eboot.bin",
        "param.json",
        "icon0.png",
        "romfs.bin",
        "shader-cache.pack",
    }
)
_SHADER_PACK_MAGICS: tuple[bytes, ...] = (b"TKSPACK1", b"NXSPACK1", b"B2SPACK1")
_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")
_UNSAFE_SEGMENT_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def inspect_shader_pack_file(pack_path: Path) -> str | None:
    """Return an error reason if *pack_path* is an empty/corrupt shader-cache.pack, else None."""
    try:
        size = pack_path.stat().st_size
    except OSError:
        return None
    if size == 0:
        return (
            f"Built shader cache pack '{pack_path.name}' is empty (0 bytes). "
            "Deploying an empty shader cache causes a black screen on PS5."
        )
    try:
        with pack_path.open("rb") as fp:
            head = fp.read(16)
    except OSError:
        return None
    if any(head.startswith(m) for m in _SHADER_PACK_MAGICS):
        if len(head) < 16:
            return (
                f"Built shader cache pack '{pack_path.name}' has a truncated header ({len(head)} bytes)."
            )
        count = struct.unpack_from("<I", head, 8)[0]
        if count == 0:
            return (
                f"Built shader cache pack '{pack_path.name}' contains 0 translated shaders. "
                "Deploying an empty shader cache causes a black screen on PS5 — "
                "update the port engine or rebuild with shader pre-translation enabled."
            )
    return None


def validate_built_shader_packs(
    title_dir: Path | None,
    *,
    data_slug: str = "",
) -> str | None:
    """Scan *title_dir* and sibling data dirs for empty shader-cache.pack files.

    Returns an error string if an empty/broken pack is detected, or ``None`` if OK
    (or if no ``shader-cache.pack`` was produced, e.g. eboot-only builds).
    """
    if title_dir is None:
        return None
    candidates: list[Path] = [
        title_dir / "shader-cache" / "shader-cache.pack",
        title_dir / "shader_cache" / "shader-cache.pack",
    ]
    parent = title_dir.parent
    if data_slug:
        for dir_name in (data_slug, f"data_{data_slug.replace('-', '_')}"):
            candidates.append(parent / dir_name / "shader-cache" / "shader-cache.pack")
            candidates.append(parent / dir_name / "shader_cache" / "shader-cache.pack")
    candidates.append(parent / "shader-cache" / "shader-cache.pack")
    candidates.append(parent / "shader_cache" / "shader-cache.pack")

    seen: set[Path] = set()
    for cand in candidates:
        if cand in seen:
            continue
        seen.add(cand)
        if cand.is_file():
            err = inspect_shader_pack_file(cand)
            if err:
                return err
    return None


class ProtectedSavePathError(PermissionError, ValueError):
    """Raised when an operation attempts to write or delete inside protected PS5 save paths."""


@dataclass
class PS5ConnectionConfig:
    """Connection parameters for PS5 passive FTP transfers."""

    host: str = ""
    port: int = 2121
    storage_root: str = DEFAULT_STORAGE_ROOT
    timeout: float = 20.0
    username: str = "anonymous"
    password: str = ""


class PS5ConnectionStatus(list[str]):
    """Detected writable PS5 storage roots (behaves as ``list[str]`` with connection metadata)."""

    def __init__(
        self,
        roots: list[str] | tuple[str, ...] = (),
        *,
        host: str = "",
        port: int = 2121,
        connected: bool = True,
    ) -> None:
        super().__init__(roots)
        self.host = host
        self.port = port
        self.connected = connected

    @property
    def roots(self) -> list[str]:
        return list(self)

    @property
    def storage_roots(self) -> list[str]:
        return list(self)

    @property
    def writable_roots(self) -> list[str]:
        return list(self)


@dataclass(frozen=True)
class InstalledTitleStatus:
    """Detected PS5 installation state for a title ID / data slug."""

    title_id: str
    data_slug: str
    storage_root: str
    title_root: str
    data_root: str
    mode: str  # "loose" | "ffpkg" | "none"
    has_eboot: bool = False
    has_param_json: bool = False
    has_appmeta: bool = False
    has_ffpkg: bool = False
    has_saves: bool = False
    eboot_size: int | None = None
    fast_update_ready: bool = False


@dataclass
class DeploySummary:
    """Summary returned by PS5 deployment functions."""

    title_id: str
    storage_root: str
    mode: str = "loose"
    uploaded: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    dirs: list[str] = field(default_factory=list)
    bytes_uploaded: int = 0


@dataclass
class UninstallSummary:
    """Summary returned by save-safe PS5 title uninstall."""

    title_id: str
    data_slug: str
    storage_root: str
    deleted_files: int = 0
    deleted_dirs: int = 0
    removed_ffpkg: bool = False
    preserved_paths: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SaveProfileInfo:
    """Summary of one save profile directory on the PS5."""

    name: str
    storage_root: str
    remote_path: str
    file_count: int = 0
    total_bytes: int = 0
    display_name: str = ""


@dataclass(frozen=True)
class RemoteLogFile:
    """Log file downloaded (or skipped due to size cap) from PS5."""

    remote_path: str
    name: str
    size: int
    local_path: Path | None = None
    content: str = ""
    preview: str = ""
    skipped_oversized: bool = False
    warning: str = ""


PS5LogFile = RemoteLogFile


def load_ps5_config() -> PS5ConnectionConfig:
    """Load persisted PS5 FTP settings from ``prefs.json``."""
    prefs = load_prefs()
    host = str(prefs.get("ps5_ip", "") or "").strip()
    raw_port = prefs.get("ps5_port", 2121)
    try:
        port = int(raw_port) if raw_port is not None else 2121
    except (TypeError, ValueError):
        port = 2121
    if port <= 0 or port > 65535:
        port = 2121
    storage_root = normalize_ps5_storage(prefs.get("ps5_storage"))
    return PS5ConnectionConfig(host=host, port=port, storage_root=storage_root)


def save_ps5_config(cfg: PS5ConnectionConfig) -> None:
    """Persist PS5 FTP settings to ``prefs.json``."""
    save_prefs(
        ps5_ip=cfg.host.strip(),
        ps5_port=int(cfg.port),
        ps5_storage=normalize_ps5_storage(cfg.storage_root),
    )


def resolve_data_slug(port: PortEntry | Any, port_config: dict[str, Any] | None = None) -> str:
    """Resolve PS5 data directory slug in priority order: port_config -> port.data_slug -> <id>-ps5."""
    if isinstance(port_config, dict):
        raw = str(port_config.get("data_slug", "") or "").strip()
        if raw:
            return raw
    port_slug = str(getattr(port, "data_slug", "") or "").strip()
    if port_slug:
        return port_slug
    port_id = str(getattr(port, "id", "") or "").strip()
    if not port_id:
        raise ValueError("Cannot resolve data_slug without port.id")
    return f"{port_id}-ps5"


def _normalize_storage_root(storage_root: str) -> str:
    norm = "/" + storage_root.strip().strip("/")
    if norm not in SUPPORTED_STORAGE_ROOTS:
        raise ValueError(
            f"Unsupported PS5 storage root: {storage_root!r}. "
            f"Expected one of {SUPPORTED_STORAGE_ROOTS}"
        )
    return norm


def _is_protected_save_target(
    norm: str,
    *,
    title_id: str,
    data_slug: str,
    storage_roots: tuple[str, ...] | list[str],
) -> bool:
    """Return True if normalized POSIX *norm* targets any protected save or profile file."""
    parts = [p for p in norm.split("/") if p]
    if len(parts) >= 4 and parts[0] == "user" and parts[1] == "home" and parts[3].lower().startswith("savedata"):
        return True

    for root in storage_roots:
        r = "/" + root.strip().strip("/")
        if not (norm == r or norm.startswith(r + "/")):
            continue
        rel_parts = [p for p in norm[len(r) :].split("/") if p]
        if data_slug:
            data_prefix = f"{r}/{data_slug}"
            if norm == f"{data_prefix}/saves" or norm.startswith(f"{data_prefix}/saves/"):
                return True
            if norm in (f"{data_prefix}/users.txt", f"{data_prefix}/user/users.txt"):
                return True
            user_prefix = f"{data_prefix}/user/"
            if norm.startswith(user_prefix):
                tail = norm[len(user_prefix) :]
                if any(seg.lower().startswith("save") for seg in tail.split("/") if seg):
                    return True
        elif len(rel_parts) >= 2 and rel_parts[1] == "saves":
            return True

        if title_id:
            hb_saves = f"{r}/homebrew/{title_id}/saves"
            if norm == hb_saves or norm.startswith(hb_saves + "/"):
                return True
        elif len(rel_parts) >= 3 and rel_parts[0] == "homebrew" and rel_parts[2] == "saves":
            return True

    return False


def _validate_remote_path(
    path: str,
    *,
    title_id: str = "",
    data_slug: str = "",
    port_id: str = "",
    storage_roots: tuple[str, ...] | list[str] = SUPPORTED_STORAGE_ROOTS,
    write: bool = False,
    allow_save_write: bool = False,
) -> str:
    """Validate and normalize a remote PS5 POSIX path against allowlists and save protection."""
    if not isinstance(path, str) or not path:
        raise ValueError(f"Empty remote path: {path!r}")
    if "\\" in path:
        raise ValueError(f"Backslashes are not allowed in remote path: {path!r}")
    if _UNSAFE_SEGMENT_CHARS.search(path):
        raise ValueError(f"Control characters are not allowed in remote path: {path!r}")
    if _DRIVE_LETTER_RE.match(path):
        raise ValueError(f"Drive letters are not allowed in remote path: {path!r}")
    if not path.startswith("/"):
        raise ValueError(f"Remote path must be absolute: {path!r}")

    raw_segments = path.split("/")
    if any(seg in (".", "..") for seg in raw_segments):
        raise ValueError(f"Path traversal segments are not allowed: {path!r}")

    norm = posixpath.normpath(path)
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")

    if write and not allow_save_write:
        if _is_protected_save_target(
            norm,
            title_id=title_id,
            data_slug=data_slug,
            storage_roots=storage_roots,
        ):
            raise ProtectedSavePathError(
                f"Refusing write/delete targeting protected save path: {norm!r}"
            )

    allowed_prefixes: list[str] = []
    exact_allowed: set[str] = set()
    for root in storage_roots:
        r = "/" + root.strip().strip("/")
        if title_id:
            allowed_prefixes.append(f"{r}/homebrew/{title_id}")
            exact_allowed.add(f"{r}/homebrew/{title_id}.ffpkg")
        if data_slug:
            allowed_prefixes.append(f"{r}/{data_slug}")
    if title_id:
        allowed_prefixes.append(f"/user/appmeta/{title_id}")
    if port_id and not write:
        allowed_prefixes.append(f"/data/{port_id}")

    if norm in exact_allowed or any(
        norm == prefix or norm.startswith(prefix + "/") for prefix in allowed_prefixes
    ):
        if allow_save_write and data_slug:
            if not any(
                norm == f"/{r.strip('/')}/{data_slug}/saves"
                or norm.startswith(f"/{r.strip('/')}/{data_slug}/saves/")
                or norm == f"/{r.strip('/')}/{data_slug}/user/save"
                or norm.startswith(f"/{r.strip('/')}/{data_slug}/user/save/")
                or norm.startswith(f"/{r.strip('/')}/{data_slug}/user/save_")
                for r in storage_roots
            ):
                raise ValueError(f"Save write path outside saves/ directory: {norm!r}")
        return norm

    raise ValueError(f"Remote path {norm!r} is outside allowed PS5 roots")


@contextmanager
def _open_ftp(
    cfg: PS5ConnectionConfig,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> Iterator[Any]:
    """Open an authenticated passive FTP connection and always close it cleanly."""
    host = (cfg.host or "").strip()
    if not host:
        raise ValueError("PS5 host IP/hostname is required")
    ftp = ftp_factory() if ftp_factory is not None else ftplib.FTP()
    ftp.connect(host, int(cfg.port), timeout=cfg.timeout)
    try:
        if cfg.username and cfg.username != "anonymous":
            ftp.login(cfg.username, cfg.password)
        elif cfg.password:
            ftp.login("anonymous", cfg.password)
        else:
            ftp.login()
        ftp.set_pasv(True)
        yield ftp
    finally:
        with suppress(*ftplib.all_errors, OSError):
            ftp.quit()
        with suppress(*ftplib.all_errors, OSError):
            ftp.close()


def _ftp_size(ftp: Any, remote_path: str) -> int | None:
    """Query remote file size; treat PS5 ``213 0`` or errors as missing (``None``)."""
    try:
        sz = ftp.size(remote_path)
        if sz is None:
            return None
        val = int(sz)
        return val if val > 0 else None
    except (*ftplib.all_errors, ValueError, OSError):
        return None


def _ftp_delete(ftp: Any, remote_path: str) -> bool:
    """Delete *remote_path*, tolerating PS5 ``226`` reply and ``550`` missing-file errors."""
    try:
        ftp.delete(remote_path)
        return True
    except ftplib.error_perm:
        return False
    except ftplib.error_reply as exc:
        if str(exc).strip().startswith("226"):
            return True
        raise


def _ftp_mkdir_p(ftp: Any, remote_dir: str) -> None:
    """Create *remote_dir* component-by-component, ignoring existing-directory errors."""
    norm = posixpath.normpath(remote_dir)
    if norm == "/":
        return
    parts = [seg for seg in norm.split("/") if seg]
    cur = ""
    for seg in parts:
        cur = f"{cur}/{seg}"
        try:
            ftp.cwd(cur)
        except ftplib.error_perm:
            try:
                ftp.mkd(cur)
            except ftplib.error_perm as mkd_exc:
                # Tolerate 550 already-exists by confirming CWD succeeds.
                try:
                    ftp.cwd(cur)
                except ftplib.error_perm:
                    raise mkd_exc


def _parse_list_lines(lines: list[str]) -> list[tuple[str, bool, int | None]]:
    entries: list[tuple[str, bool, int | None]] = []
    for line in lines:
        cols = line.split(None, 8)
        if len(cols) < 9:
            continue
        name = cols[8].strip()
        if not name or name in (".", ".."):
            continue
        is_dir = line.lstrip().startswith("d")
        size: int | None = None
        if not is_dir and cols[4].isdigit():
            size = int(cols[4])
        entries.append((name, is_dir, size))
    return entries


def _ftp_list_entries(ftp: Any, remote_dir: str) -> list[tuple[str, bool, int | None]]:
    """List directory entries as ``(name, is_dir, size_or_none)`` via CWD verification + LIST -> MLSD -> NLST.

    PS5 ``ftpsrv`` / ``etaHEN`` FTP servers have two quirks handled here:
    1. ``LIST <missing_dir>`` can ignore a missing path argument and return ``/`` unless ``CWD`` succeeds first.
    2. ``/data`` is a symlink to ``/user/data`` on PS5, so ``PWD`` after ``CWD /data/...`` returns ``/user/data/...``.
    3. ``LIST`` in the verified working directory is reliable across all PS5 FTP servers, whereas ``MLSD`` is often unsupported or buggy.
    """
    target = posixpath.normpath(remote_dir)
    try:
        ftp.cwd(target)
    except (*ftplib.all_errors, OSError):
        return []
    if hasattr(ftp, "pwd"):
        try:
            cur = posixpath.normpath(str(ftp.pwd() or ""))
            if target != "/" and cur == "/":
                return []
        except (*ftplib.all_errors, OSError):
            pass

    if hasattr(ftp, "retrlines"):
        lines: list[str] = []
        try:
            ftp.retrlines("LIST", lines.append)
            return _parse_list_lines(lines)
        except (*ftplib.all_errors, OSError):
            pass

    if hasattr(ftp, "mlsd"):
        try:
            out: list[tuple[str, bool, int | None]] = []
            for name, facts in ftp.mlsd():
                if not name or name in (".", ".."):
                    continue
                ftype = str(facts.get("type", "")).lower()
                if ftype in ("cdir", "pdir"):
                    continue
                is_dir = ftype == "dir"
                raw_sz = facts.get("size")
                sz = int(raw_sz) if (not is_dir and raw_sz is not None and str(raw_sz).isdigit()) else None
                out.append((name, is_dir, sz))
            return out
        except (*ftplib.all_errors, OSError):
            pass

    try:
        names = ftp.nlst()
    except (*ftplib.all_errors, OSError):
        return []
    fallback: list[tuple[str, bool, int | None]] = []
    for raw_name in names:
        base = posixpath.basename(raw_name.rstrip("/"))
        if not base or base in (".", ".."):
            continue
        child = f"{target.rstrip('/')}/{base}"
        is_dir = False
        try:
            ftp.cwd(child)
            is_dir = True
        except ftplib.error_perm:
            is_dir = False
        sz = None if is_dir else _ftp_size(ftp, child)
        fallback.append((base, is_dir, sz))
    return fallback


def _probe_roots_with_ftp(ftp: Any) -> list[str]:
    found: list[str] = []
    for root in SUPPORTED_STORAGE_ROOTS:
        try:
            ftp.cwd(root)
            ftp.nlst(root)
            found.append(root)
        except (*ftplib.all_errors, OSError):
            continue
    return found


def _resolve_target_storage_root(ftp: Any, cfg: PS5ConnectionConfig) -> str:
    req = (cfg.storage_root or "").strip()
    if not req or req.lower() == "auto":
        return DEFAULT_STORAGE_ROOT
    return _normalize_storage_root(req)


def _candidate_roots(cfg: PS5ConnectionConfig) -> list[str]:
    req = (cfg.storage_root or "").strip()
    if req and req.lower() != "auto":
        norm = _normalize_storage_root(req)
        return [norm, *(r for r in SUPPORTED_STORAGE_ROOTS if r != norm)]
    return list(SUPPORTED_STORAGE_ROOTS)


def storage_bar_color(free_pct: float) -> str:
    """Return UI bar color: blue (>30% free), orange (10-30% free), red (<=10% free)."""
    if free_pct <= 10.0:
        return "#ef4444"
    if free_pct <= 30.0:
        return "#fb923c"
    return "#38bdf8"


def _parse_ftp_space_reply(reply: str) -> tuple[int | None, int | None]:
    """Parse common FTP free-space replies (AVBL / SITE FREE / SITE STATVFS / df-like)."""
    import re as _re

    txt = (reply or "").strip()
    if not txt:
        return None, None
    # RFC / ftpsrv AVBL: "213 123456789"
    m_avbl = _re.match(r"^\d{3}\s+(\d+)$", txt)
    if m_avbl:
        return int(m_avbl.group(1)), None
    # Key-value replies like "free=1234 total=5678"
    m_free = _re.search(r"free\s*[:=]\s*(\d+)", txt, _re.I)
    m_tot = _re.search(r"total\s*[:=]\s*(\d+)", txt, _re.I)
    if m_free:
        return int(m_free.group(1)), (int(m_tot.group(1)) if m_tot else None)
    return None, None


def probe_ps5_free_space(
    cfg: PS5ConnectionConfig,
    *,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> tuple[int | None, int | None]:
    """Best-effort read-only free/total bytes probe on the target PS5 storage root."""
    root = _normalize_storage_root(cfg.storage_root)
    with _open_ftp(cfg, ftp_factory) as ftp:
        for cmd in (f"AVBL {root}", f"SITE FREE {root}", f"SITE STATVFS {root}"):
            try:
                reply = str(ftp.sendcmd(cmd) or "")
            except Exception:
                continue
            free_b, total_b = _parse_ftp_space_reply(reply)
            if free_b is not None:
                return free_b, total_b
    return None, None


def write_ps5_installed_version(
    cfg: PS5ConnectionConfig,
    title_id: str,
    version_tag: str,
    *,
    install_mode: str = "",
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> bool:
    """Record deployed port version (and optional install mode) in ``/<root>/homebrew/<TITLE_ID>/hub_version.json``."""
    tag = (version_tag or "").strip()
    if not tag or not cfg.host.strip():
        return False
    import io as _io
    from datetime import datetime, timezone

    data: dict[str, Any] = {
        "title_id": title_id,
        "version": tag,
        "deployed_utc": datetime.now(timezone.utc).isoformat(),
    }
    clean_mode = (install_mode or "").strip().lower()
    if clean_mode in ("loose", "ffpkg"):
        data["install_mode"] = clean_mode
    payload = json.dumps(data, indent=2).encode("utf-8")
    try:
        with _open_ftp(cfg, ftp_factory) as ftp:
            root = _resolve_target_storage_root(ftp, cfg)
            title_dir = f"{root}/homebrew/{title_id}"
            _ftp_mkdir_p(ftp, title_dir)
            ftp.storbinary(f"STOR {title_dir}/hub_version.json", _io.BytesIO(payload))
        return True
    except Exception:
        return False


def probe_ps5_installed_titles(
    cfg: PS5ConnectionConfig,
    title_ids: list[str],
    *,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> dict[str, dict[str, str]]:
    """Return ``{title_id: {'version': ..., 'mode': 'loose'|'ffpkg'|'both'|'', 'storage_root': ...}}``.

    Reads ``hub_version.json`` when present and detects actual installation format
    (``eboot.bin`` loose folder vs ``<TITLE_ID>.ffpkg`` single-file package) in the same FTP pass.
    """
    if not cfg.host.strip() or not title_ids:
        return {}
    found: dict[str, dict[str, str]] = {}
    with _open_ftp(cfg, ftp_factory) as ftp:
        roots = _probe_roots_with_ftp(ftp) or _candidate_roots(cfg)
        for tid in title_ids:
            if not tid:
                continue
            for root in roots:
                ver = ""
                meta_mode = ""
                ver_path = f"{root}/homebrew/{tid}/hub_version.json"
                buf = bytearray()
                try:
                    ftp.retrbinary(f"RETR {ver_path}", buf.extend)
                    meta = json.loads(buf.decode("utf-8", errors="ignore"))
                    ver = str(meta.get("version") or "").strip()
                    raw_mode = str(meta.get("install_mode") or meta.get("mode") or "").strip().lower()
                    if raw_mode in ("loose", "ffpkg", "both"):
                        meta_mode = raw_mode
                except Exception:
                    pass
                has_eboot = _ftp_size(ftp, f"{root}/homebrew/{tid}/eboot.bin") is not None
                has_ffpkg = _ftp_size(ftp, f"{root}/homebrew/{tid}.ffpkg") is not None
                if has_eboot and has_ffpkg:
                    mode = "both"
                elif has_eboot:
                    mode = "loose"
                elif has_ffpkg:
                    mode = "ffpkg"
                else:
                    mode = meta_mode
                if ver or has_eboot or has_ffpkg:
                    found[tid] = {
                        "version": ver or "installed",
                        "mode": mode,
                        "storage_root": root,
                    }
                    break
    return found


def probe_ps5_installed_versions(
    cfg: PS5ConnectionConfig,
    title_ids: list[str],
    *,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> dict[str, str]:
    """Return ``{title_id: version_or_installed}`` for ports present on the connected PS5."""
    titles = probe_ps5_installed_titles(cfg, title_ids, ftp_factory=ftp_factory)
    return {tid: info["version"] for tid, info in titles.items()}


def probe_ps5_connection(
    cfg: PS5ConnectionConfig,
    *,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> PS5ConnectionStatus:
    """Connect over passive FTP, probe storage roots in priority order, and return detected roots."""
    with _open_ftp(cfg, ftp_factory) as ftp:
        roots = _probe_roots_with_ftp(ftp)
    return PS5ConnectionStatus(roots, host=cfg.host.strip(), port=int(cfg.port), connected=True)


def detect_installed_title(
    cfg: PS5ConnectionConfig,
    title_id: str,
    data_slug: str,
    *,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> InstalledTitleStatus | None:
    """Detect loose or ``.ffpkg`` installation state, appmeta presence, and saves on PS5."""
    with _open_ftp(cfg, ftp_factory) as ftp:
        appmeta_param = _ftp_size(ftp, f"/user/appmeta/{title_id}/param.json")
        appmeta_icon = _ftp_size(ftp, f"/user/appmeta/{title_id}/icon0.png")
        has_appmeta = (appmeta_param is not None) or (appmeta_icon is not None)

        for root in _candidate_roots(cfg):
            title_root = f"{root}/homebrew/{title_id}"
            data_root = f"{root}/{data_slug}"
            eboot_size = _ftp_size(ftp, f"{title_root}/eboot.bin")
            param_size = _ftp_size(ftp, f"{title_root}/sce_sys/param.json")
            ffpkg_size = _ftp_size(ftp, f"{root}/homebrew/{title_id}.ffpkg")

            has_saves = False
            try:
                ftp.cwd(f"{data_root}/saves")
                has_saves = True
            except ftplib.error_perm:
                has_saves = False

            has_eboot = eboot_size is not None
            has_param_json = param_size is not None
            has_ffpkg = ffpkg_size is not None
            if not (has_eboot or has_param_json or has_ffpkg or has_saves):
                continue

            if has_eboot or has_param_json:
                mode = "loose"
            elif has_ffpkg:
                mode = "ffpkg"
            else:
                mode = "none"

            return InstalledTitleStatus(
                title_id=title_id,
                data_slug=data_slug,
                storage_root=root,
                title_root=title_root,
                data_root=data_root,
                mode=mode,
                has_eboot=has_eboot,
                has_param_json=has_param_json,
                has_appmeta=has_appmeta,
                has_ffpkg=has_ffpkg,
                has_saves=has_saves,
                eboot_size=eboot_size,
                fast_update_ready=has_eboot,
            )
    return None


def _is_always_upload(rel_posix: str) -> bool:
    name = posixpath.basename(rel_posix)
    if name in _ALWAYS_UPLOAD_NAMES:
        return True
    if name.startswith(("pic0.", "pic1.")):
        return True
    if name.lower().endswith(".ini"):
        return True
    return False


def _is_fast_update_file(rel_posix: str) -> bool:
    name = posixpath.basename(rel_posix)
    if rel_posix == "eboot.bin" or name == "libc.prx" or name == "ent_table.bin":
        return True
    if rel_posix.startswith("sce_sys/"):
        return True
    if name.lower().endswith(".ini"):
        return True
    return False


def _upload_file(
    ftp: Any,
    local_path: Path,
    remote_path: str,
    *,
    progress_cb: Callable[[str], None] | None = None,
    blocksize: int = 512 * 1024,
) -> int:
    size = local_path.stat().st_size
    sent = 0

    def _on_chunk(chunk: bytes) -> None:
        nonlocal sent
        sent += len(chunk)
        if progress_cb is not None and size > 0:
            pct = min(100, int((sent * 100) / size))
            progress_cb(f"upload {posixpath.basename(remote_path)} ({pct}%)")

    _ftp_mkdir_p(ftp, posixpath.dirname(remote_path))
    with local_path.open("rb") as fp:
        ftp.storbinary(f"STOR {remote_path}", fp, blocksize=blocksize, callback=_on_chunk)
    return size


def _sync_artwork_targets(
    ftp: Any,
    *,
    title_id: str,
    artwork_dir: Path,
    target_dirs: list[str],
    data_slug: str = "",
    storage_roots: tuple[str, ...] | list[str] = SUPPORTED_STORAGE_ROOTS,
    progress_cb: Callable[[str], None] | None = None,
) -> tuple[list[str], list[str]]:
    """Upload artwork files and delete stale mutually-exclusive PNG/DDS files in *target_dirs*."""
    has_dds = (artwork_dir / "pic0.dds").is_file() or (artwork_dir / "pic1.dds").is_file()
    if has_dds:
        upload_names = ("icon0.png", "pic0.dds", "pic1.dds")
        stale_names = ("pic0.png", "pic1.png")
    else:
        upload_names = ("icon0.png", "pic0.png", "pic1.png")
        stale_names = ("pic0.dds", "pic1.dds")

    uploaded: list[str] = []
    deleted: list[str] = []

    for remote_dir in target_dirs:
        safe_dir = _validate_remote_path(
            remote_dir,
            title_id=title_id,
            data_slug=data_slug,
            storage_roots=storage_roots,
            write=True,
        )
        _ftp_mkdir_p(ftp, safe_dir)
        for stale in stale_names:
            stale_remote = _validate_remote_path(
                f"{safe_dir}/{stale}",
                title_id=title_id,
                data_slug=data_slug,
                storage_roots=storage_roots,
                write=True,
            )
            if _ftp_delete(ftp, stale_remote):
                deleted.append(stale_remote)

        for fname in upload_names:
            src = artwork_dir / fname
            if not src.is_file():
                continue
            dst = _validate_remote_path(
                f"{safe_dir}/{fname}",
                title_id=title_id,
                data_slug=data_slug,
                storage_roots=storage_roots,
                write=True,
            )
            _upload_file(ftp, src, dst, progress_cb=progress_cb)
            uploaded.append(dst)

    return uploaded, deleted


def _is_data_root_rel(rel: str) -> bool:
    """Return True if *rel* belongs under ``<storage>/<data_slug>/`` rather than ``homebrew/<TITLE_ID>/``."""
    parts = [p for p in rel.split("/") if p]
    if not parts:
        return False
    top = parts[0].lower()
    if top in ("game", "shader_cache", "shader-cache") or top.startswith(("romfs-patches-", "aoc-")):
        return True
    if len(parts) == 1 and top.endswith(".ini"):
        return True
    return False


def deploy_title(
    cfg: PS5ConnectionConfig,
    title_id: str,
    data_slug: str,
    title_dir: Path,
    *,
    fast_update: bool = False,
    include_appmeta: bool = True,
    progress_cb: Callable[[str], None] | None = None,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> DeploySummary:
    """Deploy a built PS5 title directory over passive FTP with ``sce_sys/param.json`` uploaded LAST.

    Routes ``game/``, ``shader_cache/``, ``shader-cache/``, and ``*.ini`` to
    ``<storage>/<data_slug>/`` (matching PS5 port builders' hardware layout), writes
    ``<port_slug>_data_root.txt`` inside ``<storage>/homebrew/<TITLE_ID>/``, and skips
    internal ``.work*`` scratch folders.
    """
    local_root = Path(title_dir)
    if not local_root.is_dir():
        raise FileNotFoundError(f"Title directory does not exist: {local_root}")

    all_files = sorted(
        p
        for p in local_root.rglob("*")
        if p.is_file()
        and not any(seg.startswith((".work", "_work")) for seg in p.relative_to(local_root).parts)
    )
    if not all_files:
        raise ValueError(f"No files found in title directory: {local_root}")

    with _open_ftp(cfg, ftp_factory) as ftp:
        storage_root = _resolve_target_storage_root(ftp, cfg)
        title_root = f"{storage_root}/homebrew/{title_id}"
        slug = data_slug.strip()
        data_root = f"{storage_root}/{slug}" if slug else ""

        # Pre-validate every local path before uploading anything so ProtectedSavePathError fails fast.
        planned: list[tuple[Path, str, str]] = []
        param_item: tuple[Path, str, str] | None = None
        for local_file in all_files:
            rel = local_file.relative_to(local_root).as_posix()
            if data_root and _is_data_root_rel(rel):
                remote_path = _validate_remote_path(
                    f"{data_root}/{rel}",
                    title_id=title_id,
                    data_slug=slug,
                    write=True,
                )
                planned.append((local_file, rel, remote_path))
                # Mirror tiny top-level .ini into homebrew/<TITLE_ID>/ too for compatibility.
                if "/" not in rel and rel.lower().endswith(".ini"):
                    mirror = _validate_remote_path(
                        f"{title_root}/{rel}",
                        title_id=title_id,
                        data_slug=slug,
                        write=True,
                    )
                    planned.append((local_file, rel, mirror))
            else:
                remote_path = _validate_remote_path(
                    f"{title_root}/{rel}",
                    title_id=title_id,
                    data_slug=slug,
                    write=True,
                )
                if rel == "sce_sys/param.json":
                    param_item = (local_file, rel, remote_path)
                else:
                    planned.append((local_file, rel, remote_path))

        # Family C / modern headless ports write game data, shader-cache & *.ini into a sibling
        # ``data_<data_slug_underscored>/`` directory beside ``<TITLE_ID>/``.
        sibling_has_shaders = False
        if data_root:
            sibling_data_dir = local_root.parent / f"data_{slug.replace('-', '_')}"
            if sibling_data_dir.is_dir():
                for sf in sorted(sibling_data_dir.rglob("*")):
                    if not sf.is_file():
                        continue
                    rel_parts = sf.relative_to(sibling_data_dir).parts
                    if any(seg.startswith((".work", "_work")) for seg in rel_parts):
                        continue
                    if rel_parts and rel_parts[0].lower().startswith("save"):
                        continue
                    rel = sf.relative_to(sibling_data_dir).as_posix()
                    if "shader" in rel.lower() or rel.lower().endswith(".pack"):
                        sibling_has_shaders = True
                    remote_path = _validate_remote_path(
                        f"{data_root}/{rel}",
                        title_id=title_id,
                        data_slug=slug,
                        write=True,
                    )
                    planned.append((sf, rel, remote_path))

            # Legacy ports (e.g. orbitals v0.2.8, dkb) may write ``shader_cache/`` or
            # ``shader-cache/`` as a sibling directory beside ``<TITLE_ID>/``.
            if not sibling_has_shaders and not any(
                rel.startswith(("shader_cache/", "shader-cache/")) for _, rel, _ in planned
            ):
                for sc_name in ("shader_cache", "shader-cache"):
                    sibling_sc = local_root.parent / sc_name
                    if not sibling_sc.is_dir():
                        continue
                    for sf in sorted(sibling_sc.rglob("*")):
                        if not sf.is_file():
                            continue
                        rel = f"{sc_name}/{sf.relative_to(sibling_sc).as_posix()}"
                        remote_path = _validate_remote_path(
                            f"{data_root}/{rel}",
                            title_id=title_id,
                            data_slug=slug,
                            write=True,
                        )
                        planned.append((sf, rel, remote_path))

        if not fast_update:
            for local_file, _rel, _remote in planned:
                if local_file.name == "shader-cache.pack":
                    pack_err = inspect_shader_pack_file(local_file)
                    if pack_err:
                        raise RuntimeError(pack_err)

        summary = DeploySummary(
            title_id=title_id,
            storage_root=storage_root,
            mode="fast_update" if fast_update else "loose",
        )

        # Ensure standard writable data dirs exist (never overwrites existing saves/).
        if data_root:
            for sub in ("logs", "mods", "saves"):
                _ftp_mkdir_p(ftp, f"{data_root}/{sub}")
            port_slug = slug[:-4] if slug.endswith("-ps5") else slug
            marker_remote = _validate_remote_path(
                f"{title_root}/{port_slug}_data_root.txt",
                title_id=title_id,
                data_slug=slug,
                write=True,
            )
            _ftp_mkdir_p(ftp, title_root)
            marker_bytes = (data_root + "\n").encode("utf-8")
            ftp.storbinary(f"STOR {marker_remote}", io.BytesIO(marker_bytes))
            summary.uploaded.append(marker_remote)
            summary.bytes_uploaded += len(marker_bytes)

        sce_sys_dir = local_root / "sce_sys"
        has_dds = (sce_sys_dir / "pic0.dds").is_file() or (sce_sys_dir / "pic1.dds").is_file()
        if sce_sys_dir.is_dir():
            stale_names = ("pic0.png", "pic1.png") if has_dds else ("pic0.dds", "pic1.dds")
            for stale in stale_names:
                stale_remote = _validate_remote_path(
                    f"{title_root}/sce_sys/{stale}",
                    title_id=title_id,
                    data_slug=data_slug,
                    write=True,
                )
                if _ftp_delete(ftp, stale_remote):
                    summary.deleted.append(stale_remote)

        for local_file, rel, remote_path in planned:
            if has_dds and rel in ("sce_sys/pic0.png", "sce_sys/pic1.png"):
                summary.skipped.append(remote_path)
                continue

            if fast_update and not _is_fast_update_file(rel):
                summary.skipped.append(remote_path)
                continue

            local_size = local_file.stat().st_size
            if (
                not fast_update
                and local_size > SIZE_SKIP_MIN_BYTES
                and not _is_always_upload(rel)
            ):
                remote_size = _ftp_size(ftp, remote_path)
                if remote_size is not None and remote_size == local_size:
                    summary.skipped.append(remote_path)
                    if progress_cb is not None:
                        progress_cb(f"skip unchanged {rel}")
                    continue

            if progress_cb is not None:
                progress_cb(f"upload {rel}")
            if (
                data_root
                and storage_root != "/data"
                and "/" not in rel
                and rel.lower().endswith(".ini")
            ):
                try:
                    raw_text = local_file.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    raw_text = ""
                old_prefix = f"/data/{slug}"
                if raw_text and old_prefix in raw_text:
                    patched_bytes = raw_text.replace(old_prefix, data_root).encode("utf-8")
                    _ftp_mkdir_p(ftp, posixpath.dirname(remote_path))
                    ftp.storbinary(f"STOR {remote_path}", io.BytesIO(patched_bytes))
                    summary.bytes_uploaded += len(patched_bytes)
                    summary.uploaded.append(remote_path)
                    continue
            summary.bytes_uploaded += _upload_file(
                ftp, local_file, remote_path, progress_cb=progress_cb
            )
            summary.uploaded.append(remote_path)

        if include_appmeta and sce_sys_dir.is_dir():
            appmeta_uploaded, appmeta_deleted = _sync_artwork_targets(
                ftp,
                title_id=title_id,
                artwork_dir=sce_sys_dir,
                target_dirs=[f"/user/appmeta/{title_id}"],
                data_slug=data_slug,
                progress_cb=progress_cb,
            )
            summary.uploaded.extend(appmeta_uploaded)
            summary.deleted.extend(appmeta_deleted)

        # Upload sce_sys/param.json strictly LAST so ShellUI only activates a complete bundle.
        if param_item is not None:
            param_local, param_rel, param_remote = param_item
            if progress_cb is not None:
                progress_cb(f"upload {param_rel} (final activation)")
            summary.bytes_uploaded += _upload_file(
                ftp, param_local, param_remote, progress_cb=progress_cb
            )
            summary.uploaded.append(param_remote)

    return summary


def deploy_ffpkg(
    cfg: PS5ConnectionConfig,
    title_id: str,
    ffpkg_path: Path,
    *,
    progress_cb: Callable[[str], None] | None = None,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> DeploySummary:
    """Upload a ``.ffpkg`` package to ``<storage>/homebrew/<TITLE_ID>.ffpkg``."""
    local_ffpkg = Path(ffpkg_path)
    if not local_ffpkg.is_file():
        raise FileNotFoundError(f"Missing .ffpkg file: {local_ffpkg}")

    with _open_ftp(cfg, ftp_factory) as ftp:
        storage_root = _resolve_target_storage_root(ftp, cfg)
        remote_path = _validate_remote_path(
            f"{storage_root}/homebrew/{title_id}.ffpkg",
            title_id=title_id,
            write=True,
        )
        _ftp_delete(ftp, remote_path)
        if progress_cb is not None:
            progress_cb(f"upload {title_id}.ffpkg")
        size = _upload_file(
            ftp, local_ffpkg, remote_path, progress_cb=progress_cb, blocksize=1024 * 1024
        )
        return DeploySummary(
            title_id=title_id,
            storage_root=storage_root,
            mode="ffpkg",
            uploaded=[remote_path],
            bytes_uploaded=size,
        )


def deploy_appmeta(
    cfg: PS5ConnectionConfig,
    title_id: str,
    artwork_dir: Path,
    *,
    storage_root: str | None = None,
    progress_cb: Callable[[str], None] | None = None,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> list[str]:
    """Mirror artwork to BOTH ``<storage>/homebrew/<TITLE_ID>/sce_sys`` and ``/user/appmeta/<TITLE_ID>``."""
    art_root = Path(artwork_dir)
    if not art_root.is_dir():
        raise FileNotFoundError(f"Artwork directory does not exist: {art_root}")

    with _open_ftp(cfg, ftp_factory) as ftp:
        resolved_storage = (
            _normalize_storage_root(storage_root)
            if storage_root
            else _resolve_target_storage_root(ftp, cfg)
        )
        targets = [
            f"{resolved_storage}/homebrew/{title_id}/sce_sys",
            f"/user/appmeta/{title_id}",
        ]
        uploaded, _ = _sync_artwork_targets(
            ftp,
            title_id=title_id,
            artwork_dir=art_root,
            target_dirs=targets,
            progress_cb=progress_cb,
        )
    return uploaded


def _walk_ftp_files(ftp: Any, remote_dir: str, rel_prefix: str = "") -> list[tuple[str, str, int]]:
    """Recursively collect ``(remote_path, rel_posix, size)`` under *remote_dir*."""
    collected: list[tuple[str, str, int]] = []
    for name, is_dir, sz in _ftp_list_entries(ftp, remote_dir):
        child_remote = f"{remote_dir.rstrip('/')}/{name}"
        child_rel = f"{rel_prefix}/{name}" if rel_prefix else name
        if is_dir:
            collected.extend(_walk_ftp_files(ftp, child_remote, child_rel))
        else:
            file_sz = sz if sz is not None else (_ftp_size(ftp, child_remote) or 0)
            collected.append((child_remote, child_rel, file_sz))
    return collected


_PS5_UID_HEX_RE = re.compile(r"^[0-9a-fA-F]{8}$")
_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_SWITCH_TID_RE = re.compile(r"^0100[0-9a-fA-F]{12}$")

_NXRT_FIXED_ACCOUNT_IDS: dict[str, str] = {
    "fefw": "0100000000000000706d635257464546",
    "fefw-ps5": "0100000000000000706d635257464546",
    "xc3n2": "0100000000000000635232534e334358",
    "xc3n2-ps5": "0100000000000000635232534e334358",
}


def _probe_ps5_usernames_with_ftp(ftp: Any) -> dict[str, str]:
    """Read-only lookup of PS5 user display names from ``/user/home/<uid>/username.dat``.

    Maps ``user_<8-hex-lower>`` -> display name (e.g. ``{"user_16aa6797": "Saul"}``).
    Never writes anything and never reads ``savedata*``.
    """
    names: dict[str, str] = {}
    entries = _ftp_list_entries(ftp, "/user/home")
    for uid, is_dir, _ in entries:
        if not is_dir or not _PS5_UID_HEX_RE.match(uid):
            continue
        try:
            raw = _ftp_download_bytes(ftp, f"/user/home/{uid}/username.dat", max_bytes=256)
        except Exception:
            continue
        clean = raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
        if clean:
            names[f"user_{uid.lower()}"] = clean
    return names


def probe_ps5_usernames(
    cfg: PS5ConnectionConfig,
    *,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> dict[str, str]:
    """Return read-only map of PS5 user profile folders (``user_<uid>``) to display names."""
    try:
        with _open_ftp(cfg, ftp_factory) as ftp:
            return _probe_ps5_usernames_with_ftp(ftp)
    except Exception:
        return {}


def list_save_profiles(
    cfg: PS5ConnectionConfig,
    data_slug: str,
    *,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> list[SaveProfileInfo]:
    """Enumerate save profiles under ``<storage>/<data_slug>/saves/`` (and ``user/save*``) with PS5 usernames."""
    profiles: list[SaveProfileInfo] = []
    with _open_ftp(cfg, ftp_factory) as ftp:
        usernames = _probe_ps5_usernames_with_ftp(ftp)
        for root in _candidate_roots(cfg):
            saves_root = f"{root}/{data_slug}/saves"
            entries = _ftp_list_entries(ftp, saves_root)
            if entries:
                loose_count = 0
                loose_bytes = 0
                for name, is_dir, sz in entries:
                    if is_dir:
                        prof_remote = f"{saves_root}/{name}"
                        files = _walk_ftp_files(ftp, prof_remote)
                        profiles.append(
                            SaveProfileInfo(
                                name=name,
                                storage_root=root,
                                remote_path=prof_remote,
                                file_count=len(files),
                                total_bytes=sum(item[2] for item in files),
                                display_name=usernames.get(name.lower(), ""),
                            )
                        )
                    else:
                        loose_count += 1
                        loose_bytes += sz if sz is not None else (_ftp_size(ftp, f"{saves_root}/{name}") or 0)
                if loose_count > 0:
                    profiles.append(
                        SaveProfileInfo(
                            name="(root)",
                            storage_root=root,
                            remote_path=saves_root,
                            file_count=loose_count,
                            total_bytes=loose_bytes,
                        )
                    )

            # Also detect Bayonetta 3-style saves stored under <storage>/<data_slug>/user/save*
            user_root = f"{root}/{data_slug}/user"
            for name, is_dir, _ in _ftp_list_entries(ftp, user_root):
                if is_dir and name.lower().startswith("save"):
                    prof_remote = f"{user_root}/{name}"
                    files = _walk_ftp_files(ftp, prof_remote)
                    profiles.append(
                        SaveProfileInfo(
                            name=f"user/{name}",
                            storage_root=root,
                            remote_path=prof_remote,
                            file_count=len(files),
                            total_bytes=sum(item[2] for item in files),
                        )
                    )
    return sorted(profiles, key=lambda p: (p.storage_root, p.name.lower()))


def _collect_export_save_files(
    ftp: Any,
    data_slug: str,
    roots: list[str],
    profile: str | None,
) -> tuple[str | None, list[tuple[str, str, int]]]:
    for root in roots:
        saves_base = f"{root}/{data_slug}/saves"
        target = f"{saves_base}/{profile}" if profile else saves_base
        files = _walk_ftp_files(ftp, target, rel_prefix=(profile or ""))
        if files:
            return root, files

    if profile is None:
        for root in roots:
            user_dir = f"{root}/{data_slug}/user"
            fallback_files: list[tuple[str, str, int]] = []
            for name, is_dir, sz in _ftp_list_entries(ftp, user_dir):
                if name.lower().startswith("save") or name == "users.txt":
                    child_remote = f"{user_dir}/{name}"
                    if is_dir:
                        fallback_files.extend(_walk_ftp_files(ftp, child_remote, rel_prefix=f"user/{name}"))
                    else:
                        file_sz = sz if sz is not None else (_ftp_size(ftp, child_remote) or 0)
                        fallback_files.append((child_remote, f"user/{name}", file_sz))
            if fallback_files:
                return root, fallback_files

    return None, []


class _DownloadLimitExceeded(Exception):
    """Internal sentinel raised when a streamed FTP download exceeds max_bytes."""


def _ftp_download_bytes(
    ftp: Any,
    remote_path: str,
    *,
    max_bytes: int | None = None,
) -> bytes:
    buf = io.BytesIO()
    total = 0

    def _on_chunk(chunk: bytes) -> None:
        nonlocal total
        total += len(chunk)
        if max_bytes is not None and total > max_bytes:
            raise _DownloadLimitExceeded(
                f"Remote file {remote_path} exceeds {max_bytes} byte limit"
            )
        buf.write(chunk)

    try:
        ftp.retrbinary(f"RETR {remote_path}", _on_chunk)
    except _DownloadLimitExceeded as exc:
        raise ValueError(str(exc)) from exc
    return buf.getvalue()


def export_saves(
    cfg: PS5ConnectionConfig,
    data_slug: str,
    dest_path: Path,
    *,
    profile: str | None = None,
    progress_cb: Callable[[str], None] | None = None,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> dict[str, Any]:
    """Download remote PS5 saves into an atomic ``.zip`` archive or directory."""
    if profile is not None:
        _sanitize_single_segment(profile, label="save profile")

    dest = Path(dest_path)
    with _open_ftp(cfg, ftp_factory) as ftp:
        used_root, files = _collect_export_save_files(ftp, data_slug, _candidate_roots(cfg), profile)
        downloaded: list[tuple[str, bytes]] = []
        total_bytes = 0
        for remote_file, rel_posix, _ in files:
            _validate_remote_path(remote_file, data_slug=data_slug, write=False)
            if progress_cb is not None:
                progress_cb(f"export {rel_posix}")
            payload = _ftp_download_bytes(ftp, remote_file)
            downloaded.append((rel_posix, payload))
            total_bytes += len(payload)

    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.suffix.lower() == ".zip":
        fd, raw_tmp = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
        os.close(fd)
        tmp_zip = Path(raw_tmp)
        try:
            with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for rel_posix, payload in downloaded:
                    zf.writestr(rel_posix, payload)
            os.replace(tmp_zip, dest)
        except BaseException:
            tmp_zip.unlink(missing_ok=True)
            raise
    else:
        dest.mkdir(parents=True, exist_ok=True)
        for rel_posix, payload in downloaded:
            out_file = dest / rel_posix
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_bytes(payload)

    return {
        "dest": str(dest),
        "file_count": len(downloaded),
        "total_bytes": total_bytes,
        "storage_root": used_root,
        "files": [rel for rel, _ in downloaded],
    }


def _sanitize_single_segment(value: str, *, label: str = "name") -> str:
    clean = (value or "").strip()
    if (
        not clean
        or clean in (".", "..")
        or "/" in clean
        or "\\" in clean
        or _UNSAFE_SEGMENT_CHARS.search(clean)
    ):
        raise ValueError(f"Unsafe or empty {label}: {value!r}")
    return clean


def _validate_archive_member_name(name: str) -> str:
    if not name or name.startswith(("/", "\\")) or "\\" in name:
        raise ValueError(f"Unsafe save archive entry path: {name!r}")
    if _DRIVE_LETTER_RE.match(name) or _UNSAFE_SEGMENT_CHARS.search(name):
        raise ValueError(f"Unsafe save archive entry path: {name!r}")
    parts = [p for p in name.rstrip("/").split("/") if p != ""]
    if not parts or any(seg in (".", "..") for seg in parts):
        raise ValueError(f"Path traversal in save archive entry: {name!r}")
    return "/".join(parts)


def _read_import_payloads(src_path: Path) -> list[tuple[str, bytes]]:
    src = Path(src_path)
    if src.is_file() and src.suffix.lower() == ".zip":
        entries: list[tuple[str, bytes]] = []
        with zipfile.ZipFile(src, "r") as zf:
            for info in zf.infolist():
                mode = (info.external_attr >> 16) & 0o170000
                if stat.S_ISLNK(mode):
                    raise ValueError(f"Symlink entries are forbidden in save archive: {info.filename!r}")
                if info.is_dir():
                    if info.filename and info.filename != "/":
                        _validate_archive_member_name(info.filename)
                    continue
                rel = _validate_archive_member_name(info.filename)
                entries.append((rel, zf.read(info.filename)))
        if not entries:
            raise ValueError(f"No save files found in archive: {src}")
        return entries

    if src.is_dir():
        root_resolved = src.resolve()
        entries = []
        for path in sorted(src.rglob("*")):
            if path.is_symlink():
                raise ValueError(f"Symlinks are forbidden in save import: {path}")
            if not path.is_file():
                continue
            resolved = path.resolve()
            if not resolved.is_relative_to(root_resolved):
                raise ValueError(f"Path escapes import root: {path}")
            rel = _validate_archive_member_name(path.relative_to(src).as_posix())
            entries.append((rel, path.read_bytes()))
        if not entries:
            raise ValueError(f"No save files found in directory: {src}")
        return entries

    raise FileNotFoundError(f"Save import source does not exist: {src}")


def import_saves(
    cfg: PS5ConnectionConfig,
    data_slug: str,
    src_path: Path,
    *,
    profile: str = "default",
    backup_dir: Path | None = None,
    progress_cb: Callable[[str], None] | None = None,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> dict[str, Any]:
    """Validate save payloads, perform mandatory pre-import backup, and upload to PS5 saves."""
    safe_profile = _sanitize_single_segment(profile, label="save profile")
    payloads = _read_import_payloads(Path(src_path))

    resolved_backup_dir = (
        Path(backup_dir)
        if backup_dir is not None
        else (data_home() / "save_backups" / data_slug)
    )
    resolved_backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_zip = resolved_backup_dir / f"{data_slug}_pre_import_{ts}.zip"

    backup_res = export_saves(
        cfg,
        data_slug,
        backup_zip,
        profile=None,
        progress_cb=progress_cb,
        ftp_factory=ftp_factory,
    )
    if backup_res["file_count"] > 0 and not backup_zip.is_file():
        raise RuntimeError("Mandatory pre-import save backup failed; aborting import")

    uploaded: list[str] = []
    with _open_ftp(cfg, ftp_factory) as ftp:
        storage_root = backup_res.get("storage_root") or _resolve_target_storage_root(ftp, cfg)
        for rel_posix, data in payloads:
            remote_path = _validate_remote_path(
                f"{storage_root}/{data_slug}/saves/{safe_profile}/{rel_posix}",
                data_slug=data_slug,
                write=True,
                allow_save_write=True,
            )
            _ftp_mkdir_p(ftp, posixpath.dirname(remote_path))
            if progress_cb is not None:
                progress_cb(f"import {safe_profile}/{rel_posix}")
            ftp.storbinary(f"STOR {remote_path}", io.BytesIO(data))
            uploaded.append(remote_path)

    return {
        "backup_path": str(backup_zip) if backup_zip.is_file() else None,
        "backup_file_count": backup_res["file_count"],
        "uploaded": uploaded,
        "file_count": len(uploaded),
        "storage_root": storage_root,
    }


def resolve_emulator_save_layout(data_slug: str, port_id: str = "") -> str:
    """Return the PS5 save layout family for a port so raw Switch emulator saves land in the right folder."""
    key = (port_id or "").strip().lower()
    slug = (data_slug or "").strip().lower()
    if key in ("totk", "dkb", "hwai") or slug in ("totk-ps5", "dkb-ps5", "hwai-ps5"):
        return "a64_uid_hex"
    if key == "eow" or slug == "eow-ps5":
        return "eow_save0"
    if key == "fefw" or slug == "fefw-ps5":
        return "nxrt_account_root"
    if key == "xc3n2" or slug == "xc3n2-ps5":
        return "nxrt_account_user"
    if key == "orbitals" or slug == "orbitals-ps5":
        return "ue5_user"
    if key == "bayo2" or slug == "bayo2-ps5":
        return "flat_saves_save"
    if key == "bayo3" or slug == "bayo3-ps5":
        return "flat_user_save"
    return "profile_root"


def _strip_single_wrapper(
    payloads: list[tuple[str, bytes]],
    predicate: Callable[[str], bool],
) -> list[tuple[str, bytes]]:
    """Strip a single common leading folder segment if every payload shares it and *predicate* matches."""
    if not payloads:
        return payloads
    first_segs = {rel.split("/", 1)[0] for rel, _ in payloads}
    if len(first_segs) != 1:
        return payloads
    top = next(iter(first_segs))
    if not all("/" in rel for rel, _ in payloads):
        return payloads
    if not predicate(top):
        return payloads
    return [(rel.split("/", 1)[1], data) for rel, data in payloads]


def normalize_emulator_save_payloads(
    payloads: list[tuple[str, bytes]],
    layout: str,
) -> list[tuple[str, bytes]]:
    """Strip redundant Switch emulator / backup wrapper directories so save files sit at the target root."""
    cur = list(payloads)
    # Strip standard Switch emulator prefixes (e.g. nand/user/save/000.../0100.../ or JKSV folder wrappers)
    for _ in range(6):
        prev = cur
        cur = _strip_single_wrapper(
            cur,
            lambda seg: (
                seg.lower() in ("nand", "bis", "save", "saves", "account", "user")
                or seg.lower().startswith("user_")
                or bool(_SWITCH_TID_RE.match(seg))
                or bool(_HEX32_RE.match(seg))
                or (len(seg) == 16 and all(c in "0123456789abcdefABCDEF" for c in seg))
                or (layout == "eow_save0" and seg.lower() == "save_0")
            ),
        )
        if cur is prev or cur == prev:
            break
    return cur


def _resolve_remote_emulator_target_with_ftp(
    ftp: Any,
    cfg: PS5ConnectionConfig,
    data_slug: str,
    *,
    port_id: str = "",
    profile: str = "default",
) -> dict[str, Any]:
    """Resolve the exact PS5 remote destination folder for importing Switch emulator saves."""
    layout = resolve_emulator_save_layout(data_slug, port_id)
    usernames = _probe_ps5_usernames_with_ftp(ftp)
    raw_prof = (profile or "").strip()
    if raw_prof.lower().startswith("user/"):
        safe_prof = "default"
    else:
        safe_prof = _sanitize_single_segment(raw_prof or "default", label="save profile")

    # Locate the storage root that actually holds this port's data/saves (fallback to configured root)
    storage_root = ""
    for cand in _candidate_roots(cfg):
        if (
            _ftp_list_entries(ftp, f"{cand}/{data_slug}/saves")
            or _ftp_list_entries(ftp, f"{cand}/{data_slug}/user")
            or _ftp_list_entries(ftp, f"{cand}/{data_slug}")
        ):
            storage_root = cand
            break
    if not storage_root:
        storage_root = _resolve_target_storage_root(ftp, cfg)

    display_name = usernames.get(safe_prof.lower(), "")
    needs_first_launch = False
    target_dir = f"{storage_root}/{data_slug}/saves/{safe_prof}"

    if layout == "a64_uid_hex":
        prof_dir = f"{storage_root}/{data_slug}/saves/{safe_prof}"
        save_parent = f"{prof_dir}/save"
        uid_hex = ""
        # 1) Prefer exact active account.uid (16 bytes, little-endian uint64 pair -> reversed bytes hex)
        try:
            raw_uid = _ftp_download_bytes(ftp, f"{prof_dir}/account.uid", max_bytes=32)
            if len(raw_uid) == 16:
                uid_hex = raw_uid[::-1].hex()
        except Exception:
            uid_hex = ""
        # 2) Otherwise probe existing 32-hex directory inside saves/<profile>/save/
        if not uid_hex:
            for name, is_dir, _ in _ftp_list_entries(ftp, save_parent):
                if is_dir and _HEX32_RE.match(name):
                    uid_hex = name
                    break
        if uid_hex:
            target_dir = f"{save_parent}/{uid_hex}"
        else:
            needs_first_launch = True
            target_dir = save_parent
    elif layout == "eow_save0":
        target_dir = f"{storage_root}/{data_slug}/saves/{safe_prof}/save_0"
    elif layout == "nxrt_account_root":
        acc_parent = f"{storage_root}/{data_slug}/saves/account"
        acc_id = ""
        for name, is_dir, _ in _ftp_list_entries(ftp, acc_parent):
            if is_dir and _HEX32_RE.match(name):
                acc_id = name
                break
        if not acc_id:
            acc_id = _NXRT_FIXED_ACCOUNT_IDS.get(port_id.lower()) or _NXRT_FIXED_ACCOUNT_IDS.get(data_slug.lower(), "")
        target_dir = f"{acc_parent}/{acc_id}" if acc_id else acc_parent
    elif layout == "nxrt_account_user":
        acc_parent = f"{storage_root}/{data_slug}/saves/{safe_prof}/account"
        acc_id = ""
        for name, is_dir, _ in _ftp_list_entries(ftp, acc_parent):
            if is_dir and _HEX32_RE.match(name):
                acc_id = name
                break
        if not acc_id:
            acc_id = _NXRT_FIXED_ACCOUNT_IDS.get(port_id.lower()) or _NXRT_FIXED_ACCOUNT_IDS.get(data_slug.lower(), "")
        target_dir = f"{acc_parent}/{acc_id}" if acc_id else acc_parent
    elif layout == "ue5_user":
        target_dir = f"{storage_root}/{data_slug}/saves/{safe_prof}/user"
    elif layout == "flat_saves_save":
        target_dir = f"{storage_root}/{data_slug}/saves/save"
    elif layout == "flat_user_save":
        target_dir = f"{storage_root}/{data_slug}/user/save"

    existing = _walk_ftp_files(ftp, target_dir) if not needs_first_launch else []
    return {
        "storage_root": storage_root,
        "target_dir": target_dir,
        "existing_files": len(existing),
        "existing_bytes": sum(item[2] for item in existing),
        "profile": safe_prof,
        "display_name": display_name,
        "layout": layout,
        "needs_first_launch": needs_first_launch,
    }


def inspect_emulator_save_target(
    cfg: PS5ConnectionConfig,
    data_slug: str,
    *,
    port_id: str = "",
    profile: str = "default",
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> dict[str, Any]:
    """Read-only probe of the exact PS5 save target directory and existing file count before import."""
    with _open_ftp(cfg, ftp_factory) as ftp:
        return _resolve_remote_emulator_target_with_ftp(
            ftp, cfg, data_slug, port_id=port_id, profile=profile
        )


def import_emulator_saves(
    cfg: PS5ConnectionConfig,
    data_slug: str,
    src_path: Path,
    *,
    port_id: str = "",
    profile: str = "default",
    backup_dir: Path | None = None,
    progress_cb: Callable[[str], None] | None = None,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> dict[str, Any]:
    """Import raw Switch emulator saves (Eden/Ryujinx/Citron/Yuzu/JKSV folder or .zip) into the exact PS5 port path."""
    raw_payloads = _read_import_payloads(Path(src_path))
    layout = resolve_emulator_save_layout(data_slug, port_id)
    payloads = normalize_emulator_save_payloads(raw_payloads, layout)

    with _open_ftp(cfg, ftp_factory) as ftp:
        target_info = _resolve_remote_emulator_target_with_ftp(
            ftp, cfg, data_slug, port_id=port_id, profile=profile
        )

    if target_info["needs_first_launch"]:
        raise RuntimeError(
            "Launch the game at least once on your PS5 under this user profile so it initializes "
            "its save slot (account.uid), then re-run Import Emulator Save."
        )

    resolved_backup_dir = (
        Path(backup_dir)
        if backup_dir is not None
        else (data_home() / "save_backups" / data_slug)
    )
    resolved_backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_zip = resolved_backup_dir / f"{data_slug}_pre_import_{ts}.zip"

    backup_res = export_saves(
        cfg,
        data_slug,
        backup_zip,
        profile=None,
        progress_cb=progress_cb,
        ftp_factory=ftp_factory,
    )
    if backup_res["file_count"] > 0 and not backup_zip.is_file():
        raise RuntimeError("Mandatory pre-import save backup failed; aborting import")

    target_dir = str(target_info["target_dir"]).rstrip("/")
    uploaded: list[str] = []
    with _open_ftp(cfg, ftp_factory) as ftp:
        for rel_posix, data in payloads:
            remote_path = _validate_remote_path(
                f"{target_dir}/{rel_posix}",
                data_slug=data_slug,
                write=True,
                allow_save_write=True,
            )
            _ftp_mkdir_p(ftp, posixpath.dirname(remote_path))
            if progress_cb is not None:
                progress_cb(f"import {rel_posix} -> {target_dir}")
            ftp.storbinary(f"STOR {remote_path}", io.BytesIO(data))
            uploaded.append(remote_path)

    return {
        "backup_path": str(backup_zip) if backup_zip.is_file() else None,
        "backup_file_count": backup_res["file_count"],
        "uploaded": uploaded,
        "file_count": len(uploaded),
        "storage_root": target_info["storage_root"],
        "target_dir": target_dir,
        "profile": target_info["profile"],
        "display_name": target_info["display_name"],
        "overwritten_existing": target_info["existing_files"] > 0,
    }


def pull_ps5_logs(
    cfg: PS5ConnectionConfig,
    title_id: str,
    data_slug: str,
    port_id: str,
    dest_dir: Path,
    *,
    progress_cb: Callable[[str], None] | None = None,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> list[RemoteLogFile]:
    """Scan PS5 log/data/homebrew locations for ``.log``/``.txt`` files within a 16 MiB cap."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    run_dir = Path(dest_dir) / f"ps5_logs_{ts}"
    run_dir.mkdir(parents=True, exist_ok=True)

    results: list[RemoteLogFile] = []
    seen_paths: set[str] = set()
    total_downloaded = 0

    with ExitStack() as stack:
        ftp = stack.enter_context(_open_ftp(cfg, ftp_factory))
        detected = _probe_roots_with_ftp(ftp)
        roots = detected if detected else _candidate_roots(cfg)

        scan_specs: list[tuple[str, bool]] = []
        for root in roots:
            scan_specs.append((f"{root}/{data_slug}/logs", True))
            scan_specs.append((f"{root}/{data_slug}", False))
            scan_specs.append((f"{root}/homebrew/{title_id}", False))
        if port_id:
            scan_specs.append((f"/data/{port_id}", False))

        candidates: list[tuple[str, str, int]] = []
        for scan_dir, recursive in scan_specs:
            if recursive:
                entries = _walk_ftp_files(ftp, scan_dir)
                for remote_file, rel_name, sz in entries:
                    candidates.append((remote_file, rel_name, sz))
            else:
                for name, is_dir, sz in _ftp_list_entries(ftp, scan_dir):
                    if is_dir:
                        continue
                    remote_file = f"{scan_dir}/{name}"
                    file_sz = sz if sz is not None else (_ftp_size(ftp, remote_file) or 0)
                    candidates.append((remote_file, name, file_sz))

        for remote_file, rel_name, sz in candidates:
            if remote_file in seen_paths:
                continue
            if not remote_file.lower().endswith((".log", ".txt")):
                continue
            seen_paths.add(remote_file)

            _validate_remote_path(
                remote_file,
                title_id=title_id,
                data_slug=data_slug,
                port_id=port_id,
                write=False,
            )

            file_name = posixpath.basename(remote_file)
            remaining = MAX_REMOTE_LOG_BYTES - total_downloaded
            if sz > MAX_REMOTE_LOG_BYTES or sz > remaining:
                results.append(
                    RemoteLogFile(
                        remote_path=remote_file,
                        name=file_name,
                        size=sz,
                        local_path=None,
                        content="",
                        preview="",
                        skipped_oversized=True,
                        warning=(
                            f"Skipped oversized log ({sz} bytes exceeds "
                            f"{MAX_REMOTE_LOG_BYTES} byte 16 MiB cap)"
                        ),
                    )
                )
                continue

            if progress_cb is not None:
                progress_cb(f"pull {remote_file}")
            try:
                raw = _ftp_download_bytes(ftp, remote_file, max_bytes=remaining)
            except ValueError:
                results.append(
                    RemoteLogFile(
                        remote_path=remote_file,
                        name=file_name,
                        size=sz,
                        local_path=None,
                        content="",
                        preview="",
                        skipped_oversized=True,
                        warning=(
                            f"Skipped oversized log (stream exceeds "
                            f"{MAX_REMOTE_LOG_BYTES} byte 16 MiB cap)"
                        ),
                    )
                )
                # Re-establish clean FTP control channel after aborting mid-RETR
                stack.close()
                ftp = stack.enter_context(_open_ftp(cfg, ftp_factory))
                continue

            total_downloaded += len(raw)
            text = raw.decode("utf-8", errors="replace")

            safe_local_rel = remote_file.lstrip("/")
            local_file = run_dir / safe_local_rel
            local_file.parent.mkdir(parents=True, exist_ok=True)
            local_file.write_bytes(raw)

            results.append(
                RemoteLogFile(
                    remote_path=remote_file,
                    name=file_name,
                    size=len(raw),
                    local_path=local_file,
                    content=text,
                    preview=text[:_LOG_PREVIEW_CHARS],
                    skipped_oversized=False,
                    warning="",
                )
            )

    return sorted(results, key=lambda item: item.remote_path)


def list_remote_mods(
    cfg: PS5ConnectionConfig,
    data_slug: str,
    *,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> list[dict[str, Any]]:
    """List installed mod entries strictly inside ``<storage>/<data_slug>/mods/``."""
    results: list[dict[str, Any]] = []
    with _open_ftp(cfg, ftp_factory) as ftp:
        storage_root = _resolve_target_storage_root(ftp, cfg)
        mods_root = _validate_remote_path(
            f"{storage_root}/{data_slug}/mods",
            data_slug=data_slug,
            write=True,
        )
        for name, is_dir, sz in _ftp_list_entries(ftp, mods_root):
            remote_path = _validate_remote_path(
                f"{mods_root}/{name}",
                data_slug=data_slug,
                write=True,
            )
            results.append(
                {
                    "name": name,
                    "remote_path": remote_path,
                    "is_dir": is_dir,
                    "size": sz,
                }
            )
    return sorted(results, key=lambda item: item["name"].lower())


def upload_mod_folder(
    cfg: PS5ConnectionConfig,
    data_slug: str,
    local_mod_dir: Path,
    mod_name: str | None = None,
    *,
    progress_cb: Callable[[str], None] | None = None,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> list[str]:
    """Upload a staged mod directory strictly under ``<storage>/<data_slug>/mods/<mod_name>/``."""
    src_root = Path(local_mod_dir)
    if not src_root.is_dir():
        raise FileNotFoundError(f"Mod folder does not exist: {src_root}")
    safe_name = _sanitize_single_segment(mod_name if mod_name is not None else src_root.name, label="mod name")

    files = sorted(p for p in src_root.rglob("*") if p.is_file())
    if not files:
        raise ValueError(f"No mod files found inside {src_root}")

    uploaded: list[str] = []
    with _open_ftp(cfg, ftp_factory) as ftp:
        storage_root = _resolve_target_storage_root(ftp, cfg)
        mod_root = _validate_remote_path(
            f"{storage_root}/{data_slug}/mods/{safe_name}",
            data_slug=data_slug,
            write=True,
        )
        for local_file in files:
            rel = local_file.relative_to(src_root).as_posix()
            remote_file = _validate_remote_path(
                f"{mod_root}/{rel}",
                data_slug=data_slug,
                write=True,
            )
            if progress_cb is not None:
                progress_cb(f"upload mod {safe_name}/{rel}")
            _upload_file(ftp, local_file, remote_file, progress_cb=progress_cb)
            uploaded.append(remote_file)
    return uploaded


def _delete_ftp_tree(ftp: Any, target_dir: str, *, data_slug: str, mod_prefix: str) -> int:
    safe_dir = _validate_remote_path(target_dir, data_slug=data_slug, write=True)
    if safe_dir != mod_prefix and not safe_dir.startswith(mod_prefix + "/"):
        raise ValueError(f"Refusing FTP delete outside mod directory {mod_prefix!r}: {safe_dir!r}")

    removed = 0
    for name, is_dir, _ in _ftp_list_entries(ftp, safe_dir):
        if "/" in name or "\\" in name or name in (".", ".."):
            continue
        child = _validate_remote_path(f"{safe_dir}/{name}", data_slug=data_slug, write=True)
        if is_dir:
            removed += _delete_ftp_tree(ftp, child, data_slug=data_slug, mod_prefix=mod_prefix)
            with suppress(ftplib.error_perm):
                ftp.rmd(child)
                removed += 1
        else:
            if _ftp_delete(ftp, child):
                removed += 1
    return removed


def delete_remote_mod(
    cfg: PS5ConnectionConfig,
    data_slug: str,
    mod_name: str,
    *,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> int:
    """Recursively delete ``<storage>/<data_slug>/mods/<mod_name>`` without touching saves."""
    safe_name = _sanitize_single_segment(mod_name, label="mod name")
    with _open_ftp(cfg, ftp_factory) as ftp:
        storage_root = _resolve_target_storage_root(ftp, cfg)
        mod_root = _validate_remote_path(
            f"{storage_root}/{data_slug}/mods/{safe_name}",
            data_slug=data_slug,
            write=True,
        )
        removed = _delete_ftp_tree(ftp, mod_root, data_slug=data_slug, mod_prefix=mod_root)
        with suppress(ftplib.error_perm):
            ftp.rmd(mod_root)
            removed += 1
    return removed


def _ftp_rmd(ftp: Any, remote_dir: str) -> bool:
    """Remove an empty directory, tolerating PS5 ``226`` reply and ``550`` errors."""
    try:
        ftp.rmd(remote_dir)
        return True
    except ftplib.error_perm:
        return False
    except ftplib.error_reply as exc:
        if str(exc).strip().startswith("226"):
            return True
        raise


def uninstall_title(
    cfg: PS5ConnectionConfig,
    title_id: str,
    data_slug: str,
    *,
    progress_cb: Callable[[str], None] | None = None,
    ftp_factory: Callable[[], ftplib.FTP] | None = None,
) -> UninstallSummary:
    """Remove a port's loose files, ``.ffpkg``, and data cache from PS5 while preserving saves.

    Never touches ``saves/``, any entry starting with ``save``, or ``/user/home/*/savedata*``.
    """
    tid = title_id.strip().upper()
    slug = data_slug.strip()
    if not tid:
        raise ValueError("title_id is required")

    with _open_ftp(cfg, ftp_factory) as ftp:
        storage_root = _resolve_target_storage_root(ftp, cfg)
        summary = UninstallSummary(title_id=tid, data_slug=slug, storage_root=storage_root)

        def _rm_tree_save_safe(path: str, *, remove_root: bool) -> bool:
            if _is_protected_save_target(path, storage_roots=SUPPORTED_STORAGE_ROOTS, title_id=tid, data_slug=slug):
                summary.preserved_paths.append(path)
                return False
            entries = _ftp_list_entries(ftp, path)
            kept_any = False
            for name, is_dir, _size in entries:
                if "/" in name or "\\" in name or name in (".", ".."):
                    continue
                child = f"{path.rstrip('/')}/{name}"
                if name.lower().startswith("save") or _is_protected_save_target(
                    child, storage_roots=SUPPORTED_STORAGE_ROOTS, title_id=tid, data_slug=slug
                ):
                    summary.preserved_paths.append(child)
                    kept_any = True
                    continue
                safe_child = _validate_remote_path(child, title_id=tid, data_slug=slug, write=True)
                if is_dir:
                    if not _rm_tree_save_safe(safe_child, remove_root=True):
                        kept_any = True
                else:
                    if progress_cb is not None:
                        progress_cb(f"delete {safe_child}")
                    if _ftp_delete(ftp, safe_child):
                        summary.deleted_files += 1
            if remove_root and not kept_any:
                if _ftp_rmd(ftp, path):
                    summary.deleted_dirs += 1
                return True
            return not kept_any

        # 1. Remove loose homebrew title directory
        title_root = _validate_remote_path(f"{storage_root}/homebrew/{tid}", title_id=tid, data_slug=slug, write=True)
        if progress_cb is not None:
            progress_cb(f"Removing {title_root}...")
        _rm_tree_save_safe(title_root, remove_root=True)

        # 2. Remove .ffpkg package if present
        ffpkg_path = _validate_remote_path(
            f"{storage_root}/homebrew/{tid}.ffpkg", title_id=tid, data_slug=slug, write=True
        )
        if _ftp_delete(ftp, ffpkg_path):
            summary.deleted_files += 1
            summary.removed_ffpkg = True
            if progress_cb is not None:
                progress_cb(f"Removed {ffpkg_path}")

        # 3. Clean non-save files/dirs in <storage>/<data_slug>/ (always keeping saves/)
        if slug:
            data_root = _validate_remote_path(f"{storage_root}/{slug}", title_id=tid, data_slug=slug, write=True)
            if progress_cb is not None:
                progress_cb(f"Cleaning {data_root} (preserving saves/)...")
            _rm_tree_save_safe(data_root, remove_root=False)

    return summary
